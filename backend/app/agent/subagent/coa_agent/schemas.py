"""方案生成智能体输出契约（pydantic 单一真相源）。

AgentPlanOutput 与防御方案算子（operator generate_defense_plan）输出
``{"tasks": [...]}`` 同构（四处同构契约：算子输出 / coa-result 帧 /
coa-post body / override 落库）：任务项 targetUuids/taskType/
taskTypeLabel/planText/equipments。

字段规范由 schema 自动生成嵌入 prompt（plan_schema_json），输出经
model_validate 校验——prompt 与校验永不漂移。不用 ToolStrategy：其内部
强制 tool_choice="required"，当前 token_plan 私有端点在该模式下挂死
（实测 >150s 无响应，situation_agent 同款结论）。

taskTypeLabel 允许 LLM 抖动（service 层按 TASK_TYPE_LABELS 确定性纠偏），
taskType 本身 Literal 四值严格校验；equipments 的 uid/名称/pk 取自知识
图谱材料（prompt 铁律），弹道/时序数值不在契约内——LLM 方案的价值在
策略决策与值班员指令融合，不在弹道数值。
"""
from __future__ import annotations

import json

from pydantic import BaseModel, Field
from typing import Literal


class AgentEquipment(BaseModel):
    """任务装备清单项（equipmentTypeCode=知识库 uid 类编码原样）。"""

    equipmentType: str = Field(description="装备中文名（必须取自知识库 units[].name）")
    equipmentTypeCode: str = Field(description="装备类编码（必须取自知识库 units[].uid 原样）")
    domain: Literal["air", "surface"] = Field(description="适战域（air/surface）")
    quantity: int = Field(ge=1, description="装备数量")


class AgentTask(BaseModel):
    """任务项（与算子输出/coa-result 帧/coa-post body/override 落库同构）。"""

    targetUuids: list[str] = Field(
        min_length=1,
        description="任务覆盖的目标 uuid（同组目标合并为一个任务项，多元素）",
    )
    taskType: Literal["monitor", "soft kill", "intercept", "none"] = Field(
        description="任务类型（monitor 监视/soft kill 软杀伤/intercept 拦截/none 无）"
    )
    taskTypeLabel: str = Field(description="任务类型中文标签（监视/软杀伤/拦截/无）")
    planText: str = Field(
        min_length=1,
        description="任务级处置文本（行式结构：首行目标态势摘要→策略行→装备行，无人协同平台按行解析）",
    )
    equipments: list[AgentEquipment] = Field(
        default_factory=list, description="任务装备清单（仅监视/无任务可为空）"
    )


class AgentPlanOutput(BaseModel):
    """方案生成智能体结构化输出（算子 tasks 契约同构，见模块 docstring）。"""

    tasks: list[AgentTask] = Field(min_length=1, description="任务清单（至少一条）")


def plan_schema_json() -> str:
    """由 AgentPlanOutput 生成嵌入 prompt 的输出契约（schema 单一真相源）。"""
    return json.dumps(AgentPlanOutput.model_json_schema(), ensure_ascii=False)


class PlanTextItem(BaseModel):
    """快速路径 planText 总结输出项（key=任务 targetUuids 逗号串）。"""

    key: str = Field(
        min_length=1, description="任务键（=材料中该任务的 targetUuids 逗号串，原样回传）"
    )
    planText: str = Field(
        min_length=1, max_length=600,
        description="任务级处置文本（行式结构，按材料总结）",
    )


class PlanTextSummaries(BaseModel):
    """快速路径（suggestions 空）planText LLM 总结输出契约。

    算子输出严格四字段（无 planText），本契约承载 coa_agent 对逐任务
    处置方案的总结；service 层按 key 回填、缺项/整体失败回退模板渲染。
    """

    plans: list[PlanTextItem] = Field(
        min_length=1, description="逐任务 planText 总结（材料中每个任务一项）"
    )


def plan_text_schema_json() -> str:
    """由 PlanTextSummaries 生成嵌入 prompt 的输出契约（schema 单一真相源）。"""
    return json.dumps(PlanTextSummaries.model_json_schema(), ensure_ascii=False)
