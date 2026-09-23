"""威胁评估 Pydantic v2 DTO。

字段约束：
- PACT 各因子有严格值域（与 config.py 的 *_MIN/*_MAX 一致）
- final_score 必须在 [0, 100]
- domain 必须是 border/vessel/air
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Optional

from pydantic import BaseModel, Field, PlainSerializer, field_validator

from app.agent.subagent.threat_assessment.thresholds import (
    A_MAX, A_MIN, C_MAX, C_MIN, P_MAX, P_MIN, T_MAX, T_MIN,
)
from app.core.time import attach_bj_tz


# v3.0 时区统一：API 输出 datetime 必带 +08:00
BjDatetime = Annotated[
    datetime,
    PlainSerializer(
        lambda v: None if v is None else attach_bj_tz(v).isoformat(),
        return_type=Optional[str],
    ),
]


class PACTBreakdown(BaseModel):
    """PACT 四因子分解（用于审计与可解释性）。"""

    p: float = Field(..., ge=P_MIN, le=P_MAX, description="Proximity 接近度")
    a: float = Field(..., ge=A_MIN, le=A_MAX, description="Ability 能力")
    c: float = Field(..., ge=C_MIN, le=C_MAX, description="Course/Intent 意图")
    t: float = Field(..., ge=T_MIN, le=T_MAX, description="Timeliness 危急度")
    raw_score: float = Field(..., description="base_score × P × A × C × T（未截断）")
    final_score: float = Field(..., ge=0, le=100, description="min(raw_score, 100) × 置信度折扣")


class ThreatReport(BaseModel):
    """威胁评估完整报告。"""

    target_id: int = Field(..., description="defense_targets.id")
    track_id: str
    domain: str
    target_type: str
    zone_code: Optional[str] = None
    distance_km: Optional[float] = None
    eta_minutes: Optional[float] = None
    breakdown: PACTBreakdown
    threat_level: str  # low/medium/high/critical
    recommended_action: str
    confidence: float = Field(..., ge=0, le=1)
    is_low_confidence: bool
    assessed_at: BjDatetime

    @field_validator("domain")
    @classmethod
    def _check_domain(cls, v: str) -> str:
        if v not in ("border", "vessel", "air"):
            raise ValueError(f"invalid domain: {v}")
        return v

    @field_validator("threat_level")
    @classmethod
    def _check_level(cls, v: str) -> str:
        if v not in ("low", "medium", "high", "critical"):
            raise ValueError(f"invalid threat_level: {v}")
        return v
