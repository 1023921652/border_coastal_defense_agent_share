"""四算子请求/响应契约（backend ↔ operator 的 HTTP 边界 schema）。

全部 extra="forbid"：字段拼错立刻 422 暴露，不静默吞。
TrackPoint 与 backend `app/agent/tracks/schemas.py` 的推送契约保持镜像。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ============ 意图枚举（与 backend Gate「意图突变」判定共享的语义集合） ============
INTENT_VALUES = (
    "正常过境",
    "常规巡逻",
    "抵近敏感目标",
    "侦察嫌疑",
    "逃逸对抗",
    "关AIS静默",
    "群组协同",
)

ThreatLevel = Literal["low", "medium", "high", "critical"]
Flag = Literal["black", "white", "unknown"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ============ 公共输入 ============


class TrackPoint(StrictModel):
    """单个航迹点（指控平台每秒推送的增量元素）。"""

    target_id: str
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    sog: float = Field(ge=0, description="航速（节）", default=0.0)
    cog: float = Field(ge=0, le=360, description="航向（度）", default=0.0)
    ts: str = Field(description="ISO8601 时间戳，含时区偏移")
    flag: Flag = "unknown"
    anomaly_tags: list[str] = Field(default_factory=list)


class IntentBrief(StrictModel):
    """意图识别结果摘要（backend 调威胁算子时回传 intent 端点的完整输出）。"""

    intent: str
    confidence: float = Field(ge=0, le=1)
    triggers: list[str] = Field(default_factory=list)
    reason: str = Field(default="", description="意图判定依据（威胁算子参考）")


# ============ 意图识别 /v1/operators/intent ============


class IntentRequest(StrictModel):
    target_id: str
    track_window: list[TrackPoint] = Field(min_length=1, max_length=600)
    context_hint: str = Field(default="", description="上下文提示（敏感目标方位/区域关系等）")


class IntentResponse(StrictModel):
    intent: Literal[INTENT_VALUES]
    confidence: float = Field(ge=0, le=1)
    triggers: list[str] = Field(default_factory=list, description="触发依据短语")
    reason: str = Field(default="", description="一句话判定依据（供简报与人工复核）")


# ============ 威胁评估 /v1/operators/threat ============


class ThreatRequest(StrictModel):
    target_id: str
    track_window: list[TrackPoint] = Field(min_length=1, max_length=600)
    intent_result: IntentBrief
    zone_relation: str = Field(default="", description="与敏感区关系描述（如：距核心禁区 2.3km，正在逼近）")


class ThreatFactor(StrictModel):
    factor: str = Field(description="要素名（意图/区域/名单/运动/趋势）")
    weight: int = Field(ge=0, le=100, description="该项对总分的贡献")
    detail: str = Field(default="")


class ThreatResponse(StrictModel):
    threat_score: int = Field(ge=0, le=100)
    threat_level: ThreatLevel
    factors: list[ThreatFactor] = Field(default_factory=list)
    reason: str = Field(default="")


# ============ 态势综合 /v1/operators/situation-synthesis ============


class TargetAssessment(StrictModel):
    """研判矩阵单行（backend 汇总每个目标的意图+威胁结果后传入）。"""

    model_config = ConfigDict(extra="ignore")  # 矩阵由 backend 组装，多带字段宽容

    target_id: str
    flag: str = "unknown"
    intent: str = "未知"
    intent_confidence: float = 0.0
    threat_score: int = 0
    threat_level: str = "low"
    anomaly_tags: list[str] = Field(default_factory=list)
    position: dict | None = Field(default=None, description="最新位置摘要 {lon,lat,sog,cog}")
    status: str = "ok"  # ok / failed（算子降级目标，综合时降权处理）


class SynthesisRequest(StrictModel):
    targets: list[TargetAssessment] = Field(min_length=1, max_length=100)


class SynthesisResponse(StrictModel):
    global_index: int = Field(ge=0, le=100, description="全局态势指数")
    summary: str = Field(description="中文战术简报（值班员 3 秒读完）")
    focus_order: list[str] = Field(default_factory=list, description="按处置优先级降序的 target_id")


# ============ 方案生成 /v1/operators/coa（规则模板，无 LLM） ============


class CoaRequest(StrictModel):
    target_id: str
    threat_level: ThreatLevel
    zone: str = Field(default="", description="目标所在/逼近的区域名称")


class CoaResponse(StrictModel):
    actions: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


# ============ 态势级方案生成 /v1/operators/coa-card ============


class CoaCardTarget(StrictModel):
    """研判卡片单目标摘要（backend 从态势记录 card_json 精简后传入）。"""

    target_id: str
    flag: str = "unknown"
    intent: str = ""
    threat_score: int = Field(default=0, ge=0, le=100)
    threat_level: ThreatLevel


class CoaCardRequest(StrictModel):
    situation_id: str = Field(min_length=1, description="态势 id（关联 MySQL 记录）")
    priority: Literal["P0", "P1", "P2"]
    headline: str = ""
    targets: list[CoaCardTarget] = Field(min_length=1, max_length=100)
    global_index: int = Field(default=0, ge=0, le=100)


class CoaCardTargetCoa(StrictModel):
    """单目标处置条目（actions/constraints 已按目标个性化）。"""

    target_id: str
    actions: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


class CoaCardResponse(StrictModel):
    overall: list[str] = Field(default_factory=list, description="全局行动（按态势档位取模板）")
    per_target: list[CoaCardTargetCoa] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list, description="全局约束")
