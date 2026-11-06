"""处置指令结构化输出契约（LLM 输出 JSON 的 pydantic 单一真相源）。

schema 经 model_json_schema() 嵌入系统提示词（maritime 分析实例范式）。
**输出即任务下发载荷**：仅含逐目标处置指令（targets），不含 md / 综述 /
summary / timeline / resource_usage 等任何其他内容——解析或归一失败
整包拒绝走 error 帧（见 agent.py::_parse_structured/_normalize_structured）。

字段语义对齐前端编辑模型（admin CoaDialog / override 回写）与 operator
InterceptionItem（2026-11 规范 v2：软杀伤/拦截层共用同构条目）：
- soft_kills 为多条模型（operator 原方案单条 soft_kill 由归一层代码化归一为数组）
- InterceptLayerOut.layer 为 0~3 整数（0 软杀伤先导/1 远程/2 中程/3 末端），
  layer_name 为中文层名（quantity 已随新契约废除）
- tactic_ids 引用战术库（app/c2/knowledge.py::COA_TACTICS）稳定 id，每目标
  1~3 个；存在性校验与 tactics 展示串回填在 agent.py 归一层（override 编辑
  链路复用本 schema，中间态不能被 pydantic 硬拒）
- 研判上下文（intent/threat 等）不进指令——态势卡片已有
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_TACTICS_PER_TARGET = 3


class _OutModel(BaseModel):
    """extra=allow：容忍 LLM 透传算子底稿的展示类字段（name/policy_note 等）。"""

    model_config = ConfigDict(extra="allow")


class SoftKillOut(_OutModel):
    """软杀伤条目（多条；对齐 operator InterceptionItem 关键字段）。"""

    unit_uid: str = ""
    unit_name: str = ""
    capability: str = ""
    distance_km: float = 0.0
    launch_t_s: float = 0.0
    intercept_t_s: float = 0.0
    pk_effective: float = 0.0
    feasible: bool = True


class InterceptLayerOut(_OutModel):
    """硬拦截梯次行（对齐 operator InterceptionItem / 前端 InterceptLayerItem）。"""

    layer: int = 0  # 0 软杀伤先导 / 1 远程 / 2 中程 / 3 末端
    layer_name: str = ""
    unit_uid: str = ""
    unit_name: str = ""
    capability: str = ""
    distance_km: float = 0.0
    launch_t_s: float = 0.0
    intercept_t_s: float = 0.0
    pk_effective: float = 0.0
    feasible: bool = True
    reason: str = ""


class ActionOut(_OutModel):
    """单目标行动指令。"""

    action_id: str = ""
    time_offset: float = 0.0
    actor: str = ""
    instruction: str = ""


class TargetPlanOut(_OutModel):
    """单目标处置指令（智能体在算子底稿基础上结合指令/约束调整后输出）。"""

    tid: str
    name: str = ""
    tactic_ids: List[str] = Field(default_factory=list)
    tactics: str = ""  # 展示串：归一层按 tactic_ids 回填战术标题（"+"连接），LLM 不填
    monitor_only: bool = False
    policy_note: str = ""
    skip_reason: Optional[str] = None
    soft_kills: List[SoftKillOut] = Field(default_factory=list)
    intercept_layers: List[InterceptLayerOut] = Field(default_factory=list)
    actions: List[ActionOut] = Field(default_factory=list)

    @field_validator("tactic_ids")
    @classmethod
    def _clean_tactic_ids(cls, v: List[str]) -> List[str]:
        seen: List[str] = []
        for raw in v:
            t = (raw or "").strip()
            if t and t not in seen:
                seen.append(t)
        return seen[:MAX_TACTICS_PER_TARGET]


class CoaStructuredOutput(_OutModel):
    """结构化处置指令整体（LLM 最终输出契约 = 任务下发载荷，仅 targets）。"""

    situation_id: str = ""
    targets: List[TargetPlanOut] = Field(default_factory=list)
