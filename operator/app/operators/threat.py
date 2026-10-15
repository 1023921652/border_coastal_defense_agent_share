"""威胁评估算子（evaluate_threat）——C1-C4 多准则加权评价。

threat_index = 0.28·C1(能力) + 0.32·C2(意图) + 0.25·C3(紧迫) + 0.15·C4(要地价值)
四级：低 <0.32 ≤ 一般 <0.55 ≤ 重要 <0.75 ≤ 严重（接口契约给定）。
"""
from __future__ import annotations

from app.operators.features import clamp01, extract_features, nearest_asset
from app.operators.intent import fuse_intent
from app.schemas import (
    EvaluateThreatInput,
    EvaluateThreatOutput,
    FeaturesSummary,
    IntentResult,
    Scenario,
    ThreatCriteria,
    ThreatResult,
    TargetSchema,
)

# C1-C4 加权（Σ=1.0）
_W_C1, _W_C2, _W_C3, _W_C4 = 0.28, 0.32, 0.25, 0.15

# 四级分界（接口契约注释给定）
_LEVELS: list[tuple[float, str, str]] = [
    (0.32, "low", "低"),
    (0.55, "moderate", "一般"),
    (0.75, "high", "重要"),
    (float("inf"), "severe", "严重"),
]

# C2 意图危险度：betp 分布加权（attack 最危、feint 次之）
_INTENT_DANGER = {"attack": 1.0, "feint": 0.7, "recon": 0.5, "benign": 0.1}

_AIR_TYPE_KEYWORDS = ("机", "弹", "air", "UAV", "uav")


def _level_of(index: float) -> tuple[str, str]:
    for bound, lv, label in _LEVELS:
        if index < bound:
            return lv, label
    return "severe", "严重"  # 不可达防御


def _c1_capability(target: TargetSchema, feat: dict) -> float:
    """能力：隐身（rcs 小）+ 高速 + 空中/突击平台 → 突防能力强。"""
    s = 0.0
    if target.rcs < 0.05:
        s += 0.4          # 强隐身
    elif target.rcs < 0.5:
        s += 0.25         # 部分隐身
    if feat["speed"] > 200.0:      # m/s 高速（导弹/战机级）
        s += 0.4
    elif feat["speed"] > 20.0:     # 快艇级
        s += 0.2
    if any(k in (target.type or "") for k in _AIR_TYPE_KEYWORDS):
        s += 0.2          # 空中平台突防优势
    return clamp01(s)


def _c2_intent(betp: dict[str, float], iff: str) -> float:
    base = sum(_INTENT_DANGER.get(k, 0.3) * v for k, v in betp.items())
    if iff == "hostile":
        base = base * 1.15 + 0.05
    elif iff == "friendly":
        base *= 0.3
    return clamp01(base)


def _c3_urgency(feat: dict) -> float:
    """紧迫：距离近 / 接近快 / CPA 小 归一加权。"""
    s = 0.0
    dists = feat["distance_to_assets"]
    d_min = min(dists.values()) if dists else 99.0
    if d_min < 5.0:
        s += 0.5
    elif d_min < 15.0:
        s += 0.35
    elif d_min < 30.0:
        s += 0.2
    if 0 < feat["tcpa"] < 300.0:
        s += 0.3
    elif feat["tcpa"] < 900.0:
        s += 0.15
    if feat["cpa"] < 3.0:
        s += 0.2
    elif feat["cpa"] < 8.0:
        s += 0.1
    return clamp01(s)


def _c4_asset_value(feat: dict, scenario: Scenario) -> tuple[float, str]:
    """要地价值：CPA 落在某要地警戒半径内 → 取该要地 importance；
    无受威胁要地 → 按最近距离衰减。返回 (分值, 首要要地名)。"""
    best_name, best_v = "", 0.0
    for name, d in feat["distance_to_assets"].items():
        a = next((x for x in scenario.assets if x.name == name), None)
        if a is None:
            continue
        # 距离落在警戒半径内 → 该要地直接受威胁；圈外按距离衰减
        if d <= a.alert_radius:
            v = a.importance
        else:
            v = a.importance * max(0.0, 1.0 - (d - a.alert_radius) / 30.0)
        if v > best_v:
            best_v, best_name = v, name
    if not best_name:  # 空想定退化
        nearest, _ = nearest_asset(feat["position"][0], feat["position"][1], scenario.assets)
        return clamp01(best_v), nearest.name
    return clamp01(best_v), best_name


def evaluate_threat_core(
    target: TargetSchema,
    scenario: Scenario,
    intent_result: IntentResult | None = None,
) -> tuple[ThreatResult, IntentResult, dict]:
    """威胁核心：返回 (ThreatResult, IntentResult, features dict)。intent
    未提供时内部自算（复用意图算子纯函数，结果一致）。"""
    if intent_result is None:
        intent_result, feat = fuse_intent(target, scenario)
    else:
        feat = extract_features(target, scenario)

    c1 = _c1_capability(target, feat)
    c2 = _c2_intent(intent_result.betp, target.iff)
    c3 = _c3_urgency(feat)
    c4, primary_asset = _c4_asset_value(feat, scenario)

    index = clamp01(_W_C1 * c1 + _W_C2 * c2 + _W_C3 * c3 + _W_C4 * c4)
    lv, label = _level_of(index)

    threat = ThreatResult(
        threat_index=round(index, 4),
        threat_level=lv,  # type: ignore[arg-type]
        level_label=label,
        criteria=ThreatCriteria(
            target_capability=round(c1, 4),
            intent_threat=round(c2, 4),
            temporal_urgency=round(c3, 4),
            asset_value=round(c4, 4),
        ),
        primary_asset=primary_asset,
    )
    return threat, intent_result, feat


async def evaluate_threat(req: EvaluateThreatInput) -> EvaluateThreatOutput:
    threat, intent, feat = evaluate_threat_core(
        req.target, req.scenario, req.intent_result
    )
    return EvaluateThreatOutput(
        tid=req.target.id,
        name=req.target.name,
        threat=threat,
        intent=intent,
        features_summary=FeaturesSummary.model_validate(feat),
    )
