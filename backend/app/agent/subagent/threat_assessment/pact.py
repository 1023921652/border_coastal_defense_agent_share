"""PACT 四因子评分纯函数（无 IO，便于单元测试）。

边界 fallback：
- A 因子：未知 target_type → ABILITY_DEFAULT(1.0) + WARN 日志
- C 因子：heading=None → 1.0
- T 因子：背离 → 0.5；speed=0 → 静态距离分段

所有因子输出都 clamp 到 [*_MIN, *_MAX]。
"""
from __future__ import annotations

import logging
from typing import Iterable

from app.agent.subagent.threat_assessment.thresholds import (
    ABILITY_DEFAULT,
    ABILITY_TABLE,
    ANOMALY_BONUS,
    A_MAX,
    A_MIN,
    COURSE_BANDS,
    C_MAX,
    C_MIN,
    LEVEL_THRESHOLDS,
    PROXIMITY_BANDS,
    P_MAX,
    P_MIN,
    SPEED_MOD,
    STATIC_DISTANCE_BANDS,
    T_AWAY,
    TIMELINESS_BANDS,
    T_MAX,
    T_MIN,
    ZONE_LEVEL_MOD,
)

logger = logging.getLogger(__name__)


# ============ 内部辅助 ============
def _band_lookup(bands: list[tuple[float, float]], v: float) -> float:
    """bands 按 threshold 倒序排（从大到小），返回首个 v >= threshold 的 score。

    约定 bands[-1] 的 threshold 通常为 0.0 作为兜底。
    """
    for threshold, score in bands:
        if v >= threshold:
            return score
    return bands[-1][1]


def _clamp(v: float, lo: float, hi: float) -> float:
    """限制到 [lo, hi]。"""
    return max(lo, min(hi, v))


# ============ P 因子 ============
def calc_proximity(distance_km: float, zone_level: str) -> float:
    """Proximity 接近度 [0.3, 2.0]。

    分段 + 防区级别修正。zone_level 未知时修正为 0。
    """
    base = _band_lookup(PROXIMITY_BANDS, distance_km)
    mod = ZONE_LEVEL_MOD.get(zone_level, 0.0)
    return _clamp(base + mod, P_MIN, P_MAX)


# ============ A 因子 ============
def calc_ability(domain: str, target_type: str, speed: float) -> float:
    """Ability 能力 [0.5, 2.0]。

    基础分查表 + 速度加成。未知类型 fallback 到 ABILITY_DEFAULT + WARN。
    """
    base = ABILITY_TABLE.get((domain, target_type))
    if base is None:
        logger.warning(
            "unknown target_type, fallback to default: domain=%s type=%s",
            domain, target_type,
        )
        base = ABILITY_DEFAULT
    # 速度修正
    for dom, threshold, bonus in SPEED_MOD:
        if domain == dom and speed > threshold:
            base += bonus
            break
    return _clamp(base, A_MIN, A_MAX)


# ============ C 因子 ============
def calc_course(
    heading: float | None,
    bearing_to_zone: float,
    anomalies: Iterable[str],
) -> float:
    """Course/Intent 意图 [0.5, 2.0]。

    heading=None → 1.0（fallback）
    否则按航向与"目标→防区"方位夹角分段 + 异常加成。
    """
    if heading is None:
        return 1.0
    # 夹角
    diff = abs((heading - bearing_to_zone + 540.0) % 360.0 - 180.0)
    base = _band_lookup(COURSE_BANDS, diff)
    # 异常加成
    for anomaly in anomalies:
        base += ANOMALY_BONUS.get(anomaly, 0.0)
    return _clamp(base, C_MIN, C_MAX)


# ============ T 因子 ============
def calc_timeliness(
    distance_km: float,
    speed_kmh: float,
    approaching: bool,
) -> float:
    """Timeliness 危急度 [0.5, 2.0]。

    背离 → 0.5
    speed <= 0 → 静态距离分段
    否则按 ETA 分段
    """
    if not approaching:
        return T_AWAY
    if speed_kmh <= 0:
        return _band_lookup(STATIC_DISTANCE_BANDS, distance_km)
    eta_minutes = (distance_km / speed_kmh) * 60.0
    return _band_lookup(TIMELINESS_BANDS, eta_minutes)


# ============ 等级划分 ============
def classify_level(score: float) -> str:
    """分数 → 等级。"""
    for level, threshold in LEVEL_THRESHOLDS:
        if score >= threshold:
            return level
    return "low"
