"""方案生成智能体输出契约（pydantic 单一真相源）。

AgentPlanOutput 与防御方案算子（operator generate_defense_plan）输出五键
同构：summary / targetPlans / timeline / resourceUsage / planText——
推送契约（simulation CoaResultPush）与消费端（admin 方案框/W5 并行推演、
render.summarize_plan、report_agent format_plan）零适配复用。

字段规范由 schema 自动生成嵌入 prompt（plan_schema_json），输出经
model_validate 校验——prompt 与校验永不漂移。不用 ToolStrategy：其内部
强制 tool_choice="required"，当前 token_plan 私有端点在该模式下挂死
（实测 >150s 无响应，situation_agent 同款结论）。

剔除算子输出中的弹道解算字段（distance/launch/intercept/cumulativePk/
feasible）——这些需解包线方程与逐次扣减推算，LLM 生成必错；智能体方案的
价值在策略决策（单元选择/梯次编排/时序规划）与指挥员指令融合，不在弹道
数值。内层缺失字段经 CoaResultPush extra=allow 透传，消费端 get 取值
空值跳过（render 范式）。
"""
from __future__ import annotations

import json

from pydantic import BaseModel, Field


class PlanSummary(BaseModel):
    """全局概览（计数由 LLM 按方案自洽给出，prompt 铁律约束与逐目标条目一致）。"""

    globalThreatLevel: str = Field(description="全局威胁等级（low/moderate/high/severe，取自威胁评估材料）")
    globalLevelLabel: str = Field(description="全局威胁等级中文标签（低/一般/重要/严重）")
    nTargets: int = Field(ge=0, description="方案覆盖目标总数")
    nIntercepted: int = Field(ge=0, description="分配拦截梯次的目标数")
    nMonitored: int = Field(ge=0, description="仅跟踪监视的目标数")
    nConstrained: int = Field(ge=0, description="受限处置（软杀伤/通告威慑）目标数")
    nSkipped: int = Field(ge=0, description="跳过处置的目标数（友方/政策否决）")


class InterceptLayer(BaseModel):
    """单层拦截/软杀伤安排（装备单元取自知识库 units，pk 取自 capabilities）。"""

    unitUid: str = Field(description="装备单元编号（必须取自知识库 units[].uid）")
    unitName: str = Field(description="装备单元名称")
    unitKind: str = Field(description="硬软杀伤（hard/soft）")
    unitAsset: str = Field(description="驻扎要地名称")
    capability: str = Field(description="使用的能力名（必须取自知识库 capabilities 键）")
    layer: int = Field(ge=0, le=3, description="防御层级（0 软杀伤先导/1 远程/2 中程/3 末端）")
    layerName: str = Field(description="层级中文名（软杀伤先导/第1层·远程/第2层·中程/第3层·末端）")
    pkEffective: float = Field(ge=0.0, le=1.0, description="该层有效杀伤/处置概率（取自知识库 capabilities.pk）")
    reason: str = Field(default="", description="选择该单元该层的理由（一句）")


class PlanAction(BaseModel):
    """逐目标行动条目（时刻 + 执行单元 + 标准战术动作指令）。"""

    tOffsetS: int = Field(ge=0, description="相对方案启动时刻的偏移秒数")
    actor: str = Field(description="执行单元名称")
    actorUid: str = Field(description="执行单元编号")
    action: str = Field(description="标准战术动作指令文本")
    uuid: str = Field(description="作用目标编号")


class TargetPlan(BaseModel):
    """单目标处置安排（策略决策核心载体）。"""

    uuid: str = Field(description="目标编号")
    intentLabel: str = Field(description="意图标签（取自意图研判材料）")
    threatLevel: str = Field(description="威胁等级（low/moderate/high/severe，取自威胁评估材料）")
    threatLevelLabel: str = Field(description="威胁等级中文标签")
    threatIndex: float = Field(ge=0.0, le=1.0, description="威胁指数（取自威胁评估材料，禁改）")
    policyNote: str = Field(description="处置策略说明（融合值班员指令/约束后的决策理由，1~3 句）")
    monitorOnly: bool = Field(description="是否仅跟踪监视（不分配处置单元）")
    skipReason: str | None = Field(default=None, description="跳过处置原因（monitorOnly 且政策否决时给）")
    softKill: InterceptLayer | None = Field(default=None, description="软杀伤先导安排（威胁达重要及以上时配置）")
    interceptLayers: list[InterceptLayer] = Field(default_factory=list, description="硬杀伤拦截梯次（layer 升序）")
    actions: list[PlanAction] = Field(default_factory=list, description="该目标行动时序")


class TimelineEvent(BaseModel):
    """全场统一时间轴事件（按 tOffsetS 升序）。"""

    tOffsetS: int = Field(ge=0, description="相对方案启动时刻的偏移秒数")
    uuid: str = Field(description="关联目标编号（全场级事件填主要目标）")
    actor: str = Field(description="执行单元名称")
    action: str = Field(description="动作描述")


class ResourceUsage(BaseModel):
    """资源消耗审计（弹药/器材批次——used 不得超 magazine，-1 不限）。"""

    uid: str = Field(description="装备单元编号")
    name: str = Field(description="装备单元名称")
    kind: str = Field(description="硬软杀伤（hard/soft）")
    asset: str = Field(description="驻扎要地名称")
    used: int = Field(ge=1, description="本方案消耗批次")
    magazine: int = Field(ge=-1, description="总库存（-1 表示不限，取自知识库 units[].magazine）")


class AgentPlanOutput(BaseModel):
    """方案生成智能体结构化输出（算子五键同构，见模块 docstring）。"""

    summary: PlanSummary
    targetPlans: list[TargetPlan] = Field(min_length=1, description="逐目标处置安排（至少一条）")
    timeline: list[TimelineEvent] = Field(description="全场统一时间轴")
    resourceUsage: list[ResourceUsage] = Field(description="资源消耗审计")
    planText: str = Field(min_length=1, description="方案全文（四段：一、态势综述 二、逐目标处置策略 三、统一步调时间轴 四、资源占用审计）")


def plan_schema_json() -> str:
    """由 AgentPlanOutput 生成嵌入 prompt 的输出契约（schema 单一真相源）。"""
    return json.dumps(AgentPlanOutput.model_json_schema(), ensure_ascii=False)
