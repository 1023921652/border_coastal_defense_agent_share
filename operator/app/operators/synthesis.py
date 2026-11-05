"""态势生成算子（assess_situation）——多目标综合研判聚合。

全局定级（计数规则）→ 主攻方向（threat≥0.55 目标加权圆统计 + 方向一致性
系数；离散时 60° 扇区分簇）→ 要地威胁映射 → 处置优先级 → 四类告警文案
（红/橙/黄分级 + 空域/海域事件 + 持续监视）。
intent/threat 预计算映射缺谁补谁（回灌目标跳过内部重复计算）。
"""
from __future__ import annotations

import math

from app.operators.features import bearing_text, extract_features, heading_deg
from app.operators.intent import fuse_intent
from app.operators.threat import evaluate_threat_core
from app.schemas import (
    TYPE_INFO,
    AssessSituationInput,
    AssessSituationOutput,
    FeaturesSummary,
    IntentResult,
    Scenario,
    TargetSummaryItem,
    THREAT_THRESHOLDS,
    ThreatResult,
    TargetSchema,
)

# 方向一致性阈值：合矢量模长 ≥ 0.7 视为单一主攻方向
_COHERENCE_MIN = 0.7
# 主攻方向纳入门槛：威胁指数 ≥ high 下界
_ATTACK_INDEX_MIN = THREAT_THRESHOLDS[1]
# 扇区分簇宽度（度）
_SECTOR_WIDTH = 60.0

# 事件类告警触发的区域 kind（识别区/告警圈/领海/毗连区）
_EVENT_ZONE_KINDS = ("identification", "alert", "territorial_sea", "contiguous_zone")


def assess_all(
    targets: list[TargetSchema],
    scenario: Scenario,
    intent_results: dict[str, IntentResult] | None,
    threat_results: dict[str, ThreatResult] | None,
) -> tuple[list[dict], dict[str, IntentResult], dict[str, ThreatResult]]:
    """逐目标意图+威胁全算（预计算映射优先，回灌目标跳过重复计算）。"""
    intents = dict(intent_results or {})
    threats = dict(threat_results or {})
    rows: list[dict] = []
    for t in targets:
        if t.id in intents and t.id in threats:
            threat, intent = threats[t.id], intents[t.id]
            feat = extract_features(t, scenario)
        else:
            threat, intent, feat = evaluate_threat_core(t, scenario, intents.get(t.id))
        intents[t.id] = intent
        threats[t.id] = threat
        rows.append(
            {
                "target": t,
                "intent": intent,
                "threat": threat,
                "feat": feat,
                "bearing": heading_deg(
                    t.track[-1].x - scenario.center[0],
                    t.track[-1].y - scenario.center[1],
                ),
            }
        )
    return rows, intents, threats


# ---- 全局定级（计数规则） ----


def global_level_of(rows: list[dict]) -> tuple[str, str]:
    """最高 ≥0.75 或 ≥0.55 目标数 ≥2 → severe；≥0.55 → high；≥0.32 → moderate；low。"""
    indexes = [r["threat"].threat_index for r in rows]
    n_high = sum(1 for x in indexes if x >= THREAT_THRESHOLDS[1])
    if any(x >= THREAT_THRESHOLDS[2] for x in indexes) or n_high >= 2:
        return "severe", "严重"
    if n_high >= 1:
        return "high", "重要"
    if any(x >= THREAT_THRESHOLDS[0] for x in indexes):
        return "moderate", "一般"
    return "low", "低"


# ---- 主攻方向（加权圆统计 + 一致性系数 / 60° 扇区分簇） ----


def _circular_mean_weighted(
    bearings: list[float], weights: list[float]
) -> tuple[float, float]:
    """加权圆统计：返回 (方位角, 一致性系数=合矢量模长/权和)。"""
    sx = sum(w * math.sin(math.radians(b)) for b, w in zip(bearings, weights))
    sy = sum(w * math.cos(math.radians(b)) for b, w in zip(bearings, weights))
    total = sum(weights)
    if total <= 1e-9 or (abs(sx) < 1e-9 and abs(sy) < 1e-9):
        return 0.0, 0.0
    deg = math.degrees(math.atan2(sx, sy)) % 360.0
    if deg >= 360.0 - 1e-9:
        deg = 0.0
    return deg, math.hypot(sx, sy) / total


def main_attack_of(rows: list[dict]) -> tuple[str, float | None]:
    """主攻方向研判：threat≥0.55 目标集合的方位聚类。

    返回 (main_attack_text, main_attack_bearing|None)。"""
    attackers = [
        r for r in rows if r["threat"].threat_index >= _ATTACK_INDEX_MIN
    ]
    if not attackers:
        return "无显著威胁方向", None

    bearings = [r["bearing"] for r in attackers]
    weights = [r["threat"].threat_index for r in attackers]
    deg, coherence = _circular_mean_weighted(bearings, weights)
    if coherence >= _COHERENCE_MIN:
        text = f"{bearing_text(deg)}（方向一致性 {coherence:.2f}）"
        return text, round(deg, 4)
    return _multi_direction_text(attackers), None


def _multi_direction_text(attackers: list[dict]) -> str:
    """离散方向：60° 扇区分簇（起点 0°），簇按加权威胁降序列举。"""
    sectors: dict[int, list[dict]] = {}
    for r in attackers:
        idx = int((r["bearing"] % 360.0) // _SECTOR_WIDTH)
        sectors.setdefault(idx, []).append(r)

    def _sector_key(item: tuple[int, list[dict]]) -> float:
        return sum(r["threat"].threat_index for r in item[1])

    parts: list[str] = []
    for _, members in sorted(sectors.items(), key=_sector_key, reverse=True):
        deg, _ = _circular_mean_weighted(
            [r["bearing"] for r in members],
            [r["threat"].threat_index for r in members],
        )
        tids = "、".join(f"[{r['target'].id}]" for r in members)
        parts.append(f"{bearing_text(deg)}{tids}")
    return "多方向威胁：" + "、".join(parts)


# ---- 告警四类文案 ----


def _target_alerts(row: dict, scenario: Scenario) -> list[str]:
    """单目标告警：分级（红/橙/黄）+ 空域/海域事件 + 持续监视。"""
    t: TargetSchema = row["target"]
    intent: IntentResult = row["intent"]
    threat: ThreatResult = row["threat"]
    feat: dict = row["feat"]
    out: list[str] = []

    # ① 分级告警（红 ≥0.75 / 橙 ≥0.55 / 黄 ≥0.32）
    idx = threat.threat_index
    if idx >= THREAT_THRESHOLDS[2]:
        tag = "红色告警"
    elif idx >= THREAT_THRESHOLDS[1]:
        tag = "橙色告警"
    elif idx >= THREAT_THRESHOLDS[0]:
        tag = "黄色告警"
    else:
        tag = ""
    if tag:
        out.append(
            f"{tag}：{t.name} 威胁指数 {idx:.2f}（{threat.level_label}），"
            f"研判意图 {intent.primary_label}"
        )

    # ② 空域/海域事件：敌/不明进入识别区/告警圈/领海/毗连区
    if t.iff in ("hostile", "unknown"):
        from app.operators.features import locate_zone_deepest

        z = locate_zone_deepest(t.track[-1].x, t.track[-1].y, scenario.zones)
        if z is not None and z.kind.value in _EVENT_ZONE_KINDS:
            domain_word = "空域" if feat["domain"] == "air" else "海域"
            iff_word = "敌方" if t.iff == "hostile" else "不明"
            out.append(f"{domain_word}事件：{t.name}（{iff_word}）位于{z.name}")

    # ③ 持续监视：敌/不明沿基线平行活动
    if t.iff in ("hostile", "unknown") and feat["border_parallel"]:
        iff_word = "敌" if t.iff == "hostile" else "不明"
        d = feat["border_dist_mean_km"]
        d_text = f"{d:.1f}km" if d is not None else "未知距离"
        out.append(f"持续监视：{iff_word}{t.name} 沿基线平行活动，距基线 {d_text}")
    return out


# ---- 算子入口 ----


async def assess_situation(req: AssessSituationInput) -> AssessSituationOutput:
    rows, _, _ = assess_all(
        req.targets, req.scenario, req.intent_results, req.threat_results
    )

    global_lv, global_label = global_level_of(rows)
    main_text, main_bearing = main_attack_of(rows)

    # 要地威胁映射：按各目标 primary_asset 口径取最大
    asset_threats: dict[str, float] = {}
    for r in rows:
        a = r["threat"].primary_asset
        asset_threats[a] = max(asset_threats.get(a, 0.0), r["threat"].threat_index)

    # 处置优先级：威胁指数降序，同分 TCPA 升序
    ordered = sorted(
        rows,
        key=lambda r: (-r["threat"].threat_index, r["feat"]["primary_asset"]["tcpa_s"]),
    )
    priority_order = [r["target"].id for r in ordered]

    summaries: list[TargetSummaryItem] = []
    global_alerts: list[str] = []
    for r in rows:
        t, intent, threat, feat = r["target"], r["intent"], r["threat"], r["feat"]
        alerts = _target_alerts(r, req.scenario)
        global_alerts.extend(alerts)
        summaries.append(
            TargetSummaryItem(
                tid=t.id,
                name=t.name or t.id,
                type=t.type.value,
                type_label=TYPE_INFO[t.type.value][1],
                iff=t.iff,
                intent=intent,
                threat=threat,
                features_summary=FeaturesSummary.model_validate(feat),
                alerts=alerts,
            )
        )

    return AssessSituationOutput(
        global_threat_level=global_lv,  # type: ignore[arg-type]
        global_level_label=global_label,
        main_attack_text=main_text,
        main_attack_bearing=main_bearing,
        asset_threats={k: round(v, 4) for k, v in asset_threats.items()},
        priority_order=priority_order,
        alerts=global_alerts,
        target_summaries=summaries,
    )
