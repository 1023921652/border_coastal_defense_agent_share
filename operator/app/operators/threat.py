"""威胁评估算子（确定性规则）：航迹 + 意图结果 → 五因子加权评分。

五因子（顺序即 factors 输出顺序）：意图 ≤38 / 区域 ≤30 / 名单 0-15 / 运动 ≤15 / 趋势 ≤8。
不变量：sum(factors.weight) == threat_score——逐因子累加时溢出截断（极端场景
>100 时后续因子只加到 100 为止），保证 factors 永远可对账。

等级锚点（与 backend Gate 升级线 75 / 降级线 60 迟滞耦合，改须两侧同步）：
low 0-39 / medium 40-69 / high 70-84 / critical 85-100。

锚点场景：black+抵近(高conf)+当前越界+持续异常 = 38+30+15+8 = 91 critical；
white+正常过境 = 5+0+0 = 5 low。zone_relation 通道恒空（上游未启用），不消费。

铁律：纯函数、无 IO、同输入同输出。
"""

from __future__ import annotations

from app.operators.features import WindowFeatures, extract_features
from app.schemas import (
    ThreatFactor,
    ThreatRequest,
    ThreatResponse,
)

# 高危意图集合（与 backend gate._HIGH_RISK_INTENTS 镜像）
_HIGH_RISK_INTENTS = frozenset({"抵近敏感目标", "逃逸对抗", "关AIS静默", "群组协同"})
_RECON_INTENT = "侦察嫌疑"

# 意图因子分值：(conf≥0.6, conf<0.6)——意图不可信时贡献减半
_INTENT_W_HIGH = (38, 19)
_INTENT_W_RECON = (20, 10)
_INTENT_W_NORMAL = (5, 3)
_CONF_TRUST = 0.6

# 区域因子：当前仍越界 30 / 曾越界已离开 20 / CPA 告警 12（互斥，取最强证据）
_ZONE_GEO_ACTIVE, _ZONE_GEO_HISTORY, _ZONE_CPA = 30, 20, 12
# 名单因子（weight 非负约束：white=0 而非负分）
_LIST_W = {"black": 15, "unknown": 5, "white": 0}
# 运动因子（每标签 +5）
_MOTION_TAG_W = {"speed_surge": 5, "sharp_turn": 5, "track_resumed": 5}
# 趋势因子：最强异常标签覆盖占比阈值
_TREND_STRONG, TREND_STRONG_RATIO = 8, 0.5
_TREND_WEAK, TREND_WEAK_RATIO = 4, 0.3

_SCORE_MAX = 100


def _level(score: int) -> str:
    if score >= 85:
        return "critical"
    if score >= 70:
        return "high"
    if score >= 40:
        return "medium"
    return "low"


def _level_cn(level: str) -> str:
    return {"low": "低危", "medium": "中危", "high": "高危", "critical": "严重"}[level]


def _intent_weight(intent: str, confidence: float) -> tuple[int, str]:
    trusted = confidence >= _CONF_TRUST
    if intent in _HIGH_RISK_INTENTS:
        w = _INTENT_W_HIGH[0] if trusted else _INTENT_W_HIGH[1]
        return w, f"高危意图「{intent}」（置信度 {confidence:.2f}）"
    if intent == _RECON_INTENT:
        w = _INTENT_W_RECON[0] if trusted else _INTENT_W_RECON[1]
        return w, f"可疑意图「{intent}」（置信度 {confidence:.2f}）"
    w = _INTENT_W_NORMAL[0] if trusted else _INTENT_W_NORMAL[1]
    return w, f"常规意图「{intent}」（置信度 {confidence:.2f}）"


def _zone_weight(f: WindowFeatures) -> tuple[int, str]:
    if f.has("geo_violation"):
        if f.in_recent("geo_violation"):
            return _ZONE_GEO_ACTIVE, f"当前仍在越界（geo_violation 覆盖 {f.ratio('geo_violation') * 100:.0f}%）"
        return _ZONE_GEO_HISTORY, "曾越界、最近点已离开红线"
    if f.has("cpa_alarm"):
        return _ZONE_CPA, "与敏感目标 CPA 告警"
    return 0, ""


def assess_threat_sync(req: ThreatRequest) -> ThreatResponse:
    it = req.intent_result
    f = extract_features(req.track_window)

    score = 0
    factors: list[ThreatFactor] = []

    def _add(name: str, w: int, detail: str) -> None:
        nonlocal score
        w = min(w, _SCORE_MAX - score)  # 溢出截断：保 factors 加权和 == threat_score
        if w <= 0:
            return
        score += w
        factors.append(ThreatFactor(factor=name, weight=w, detail=detail))

    intent_w, intent_d = _intent_weight(it.intent, it.confidence)
    _add("意图", intent_w, intent_d)

    zone_w, zone_d = _zone_weight(f)
    if zone_w:
        _add("区域", zone_w, zone_d)

    list_w = _LIST_W.get(f.latest_flag, 0)
    if list_w:
        _add("名单", list_w, f"flag={f.latest_flag}")

    for tag, w in _MOTION_TAG_W.items():
        if f.has(tag):
            _add("运动", w, f"{tag} 覆盖 {f.ratio(tag) * 100:.0f}%")

    top_ratio = max(f.tag_ratio.values(), default=0.0)
    if top_ratio >= TREND_STRONG_RATIO:
        _add("趋势", _TREND_STRONG, f"异常持续覆盖 {top_ratio * 100:.0f}%（≥50%）")
    elif top_ratio >= TREND_WEAK_RATIO:
        _add("趋势", _TREND_WEAK, f"异常覆盖 {top_ratio * 100:.0f}%（≥30%）")

    level = _level(score)
    reason = (
        f"意图「{it.intent}」{intent_w} 分、区域证据 {zone_w} 分、"
        f"名单（{f.latest_flag}）{list_w} 分，综合威胁 {score} 分（{_level_cn(level)}）"
    )
    return ThreatResponse(
        threat_score=score,
        threat_level=level,  # type: ignore[arg-type]  # _level 只产四档字面量
        factors=factors,
        reason=reason,
    )


async def assess_threat(req: ThreatRequest) -> ThreatResponse:
    return assess_threat_sync(req)
