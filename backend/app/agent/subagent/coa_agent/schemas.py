"""方案智能体结构化输出契约（LLM 输出 JSON 的 pydantic 单一真相源）。

schema 经 model_json_schema() 嵌入系统提示词（maritime 分析实例范式），
输出解析失败降级 md-only（见 agent.py::_parse_structured）。

字段语义对齐前端编辑模型（admin CoaDialog / override 回写）：
- soft_kills 为多条模型（operator 原方案单条 soft_kill 由智能体归一为数组）
- InterceptLayerOut.quantity 为编辑链路新增字段（operator 无此字段）
- TargetPlanOut.tactics 为智能体从战术库（tactics.py）为该目标选择的战术
- CoaStructuredOutput.overview 为综述（算子底稿结果 + 战术选择依据 +
  值班员指令/约束采纳说明），前端显示在方案表单上方
"""
from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class _OutModel(BaseModel):
    """extra=allow：容忍 LLM 透传算子底稿的展示类字段（name/policy_note 等）。"""

    model_config = ConfigDict(extra="allow")


class SoftKillOut(_OutModel):
    """软杀伤条目（多条；对齐前端 SoftKillAllocation 编辑模型）。"""

    unit: str = ""
    capability: str = ""
    effective_pk: float = 0.0
    execution_time: float = 0.0


class InterceptLayerOut(_OutModel):
    """硬拦截梯次行（对齐前端 InterceptLayerItem 编辑模型，quantity 为新增）。"""

    layer: str = "outer"  # outer/middle/inner/terminal
    unit: str = ""
    capability: str = ""
    quantity: int = Field(default=1, ge=1, le=99)
    launch_time_offset: float = 0.0
    intercept_time_offset: float = 0.0
    effective_pk: float = 0.0


class ActionOut(_OutModel):
    """单目标行动指令。"""

    action_id: str = ""
    time_offset: float = 0.0
    actor: str = ""
    instruction: str = ""


class TargetPlanOut(_OutModel):
    """逐目标方案（智能体在算子底稿基础上结合指令/约束调整后输出）。"""

    tid: str
    tactics: str = ""
    name: str = ""
    intent_label: str = ""
    threat_index: float = 0.0
    threat_level_label: str = ""
    tcpa_s: Optional[float] = None
    soft_kills: List[SoftKillOut] = Field(default_factory=list)
    intercept_layers: List[InterceptLayerOut] = Field(default_factory=list)
    actions: List[ActionOut] = Field(default_factory=list)
    monitor_only: bool = False
    policy_note: str = ""
    skip_reason: Optional[str] = None


class CoaStructuredOutput(_OutModel):
    """结构化处置方案整体（LLM 最终输出契约）。"""

    overview: str = ""
    summary: dict[str, Any] = Field(default_factory=dict)
    target_plans: List[TargetPlanOut] = Field(default_factory=list)
    timeline: List[dict[str, Any]] = Field(default_factory=list)
    resource_usage: List[dict[str, Any]] = Field(default_factory=list)
