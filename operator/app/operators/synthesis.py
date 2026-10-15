"""态势生成算子（assess_situation）——多目标聚合 + 主攻方向圆均值聚类。

intent/threat 预计算映射缺谁补谁（内部自算，接口语义）。
"""
from __future__ import annotations

import math

from app.operators.features import extract_features, type_label
from app.operators.intent import fuse_intent
from app.operators.threat import evaluate_threat_core
from app.schemas import (
    AssessSituationInput,
    AssessSituationOutput,
    FeaturesSummary,
    IntentResult,
    Scenario,
    TargetSummaryItem,
    ThreatResult,
    TargetSchema,
)

# 威胁等级 → 全局等级映射（threat: low/moderate/high/severe → situation: low/normal/important/severe）
_GLOBAL_BY_THREAT = {
    "low": ("low", "低"),
    "moderate": ("normal", "普通"),
    "high": ("important", "重要"),
    "severe": ("severe", "严重"),
}
_GLOBAL_ORDER = {"low": 0, "normal": 1, "important": 2, "severe": 3}

# 会遇紧迫阈值（秒）：TCPA 小于该值触发橙级告警
_ENCOUNTER_TCPA_S = 600.0

# 十六方位中文
_COMPASS = [
    "正北", "北偏东", "东北", "东偏北", "正东", "东偏南", "东南", "南偏东",
    "正南", "南偏西", "西南", "西偏南", "正西", "西偏北", "西北", "北偏西",
]


def compass_text(bearing: float) -> str:
    return _COMPASS[int(((bearing % 360.0) + 11.25) // 22.5) % 16]


def _circular_mean(bearings: list[float]) -> float:
    """方位角圆均值（向量和法，0/360 环绕正确）。"""
    if not bearings:
        return 0.0
    sx = sum(math.sin(math.radians(b)) for b in bearings)
    sy = sum(math.cos(math.radians(b)) for b in bearings)
    if abs(sx) < 1e-9 and abs(sy) < 1e-9:
        return 0.0
    deg = math.degrees(math.atan2(sx, sy)) % 360.0
    if deg >= 360.0 - 1e-9:  # 负零角度取模得 360 的浮点边界 → 归 0
        return 0.0
    return deg


def _target_alerts(tid: str, name: str, feat: dict, threat: ThreatResult,
                   intent: IntentResult) -> list[str]:
    """单目标告警事件（进 target_summaries[].alerts 与全局告警复用）。"""
    out: list[str] = []
    zone = feat["zone"]
    if any(k in zone for k in ("核心", "禁区", "禁飞", "禁航")):
        out.append(f"【红】{name}({tid}) 已越入{zone}")
    if threat.threat_level == "severe":
        out.append(f"【红】{name}({tid}) 威胁等级升至「严重」(指数 {threat.threat_index:.2f})")
    elif threat.threat_level == "high":
        out.append(f"【橙】{name}({tid}) 威胁等级「重要」(指数 {threat.threat_index:.2f})")
    if 0 < feat["tcpa"] < _ENCOUNTER_TCPA_S:
        out.append(
            f"【橙】{name}({tid}) 预计 {int(feat['tcpa'])}s 后抵近 {threat.primary_asset}"
            f" 最近 {feat['cpa']:.1f}km"
        )
    if intent.ambiguous:
        out.append(f"【黄】{name}({tid}) 意图待定 (不确定度 {intent.uncertainty:.2f})")
    return out


def assess_all(
    targets: list[TargetSchema],
    scenario: Scenario,
    intent_results: dict[str, IntentResult] | None,
    threat_results: dict[str, ThreatResult] | None,
) -> tuple[list[dict], dict[str, IntentResult], dict[str, ThreatResult]]:
    """逐目标意图+威胁全算（预计算映射优先），返回逐目标汇总 dict 列表。"""
    intents = dict(intent_results or {})
    threats = dict(threat_results or {})
    rows: list[dict] = []
    for t in targets:
        threat, intent, feat = None, None, None
        if t.id in intents and t.id in threats:
            threat = threats[t.id]
            intent = intents[t.id]
            feat = extract_features(t, scenario)
        else:
            threat, intent, feat = evaluate_threat_core(t, scenario, intents.get(t.id))
        intents[t.id] = intent
        threats[t.id] = threat
        rows.append({"target": t, "intent": intent, "threat": threat, "feat": feat})
    return rows, intents, threats


async def assess_situation(req: AssessSituationInput) -> AssessSituationOutput:
    rows, _, _ = assess_all(
        req.targets, req.scenario, req.intent_results, req.threat_results
    )

    # 全局等级 = 最高威胁档
    lv_order = {"low": 0, "moderate": 1, "high": 2, "severe": 3}
    worst = max(rows, key=lambda r: lv_order[r["threat"].threat_level])["threat"].threat_level
    global_lv, global_label = _GLOBAL_BY_THREAT[worst]

    # 主攻方向：hostile（缺省含 unknown 高威胁）bearing 圆均值
    attack_rows = [
        r for r in rows
        if r["target"].iff == "hostile"
        or (r["target"].iff == "unknown" and r["threat"].threat_level in ("high", "severe"))
    ]
    bearings = [r["feat"]["bearing"] for r in attack_rows] or [r["feat"]["bearing"] for r in rows]
    main_bearing = round(_circular_mean(bearings), 1)
    dir_text = compass_text(main_bearing)
    n_hostile = sum(1 for r in rows if r["target"].iff == "hostile")
    main_text = (
        f"主攻方向{dir_text}({main_bearing:.0f}°)，"
        f"敌性目标 {len(attack_rows)} 个（其中确证 hostile {n_hostile} 个），"
        f"全局威胁「{global_label}」"
    )

    # 要地威胁映射：各要地承受的最高威胁指数（按受威胁要地=primary_asset 归组）
    asset_threats: dict[str, float] = {}
    for r in rows:
        a = r["threat"].primary_asset
        asset_threats[a] = max(asset_threats.get(a, 0.0), r["threat"].threat_index)

    # 处置优先级：威胁降序 + TCPA 升序
    ordered = sorted(rows, key=lambda r: (-r["threat"].threat_index, r["feat"]["tcpa"]))
    priority_order = [r["target"].id for r in ordered]

    # 逐目标摘要 + 全局告警
    summaries: list[TargetSummaryItem] = []
    global_alerts: list[str] = []
    for r in rows:
        t, intent, threat, feat = r["target"], r["intent"], r["threat"], r["feat"]
        alerts = _target_alerts(t.id, t.name, feat, threat, intent)
        global_alerts.extend(alerts)
        summaries.append(
            TargetSummaryItem(
                tid=t.id,
                name=t.name,
                type=t.type,
                type_label=type_label(t.type),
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
