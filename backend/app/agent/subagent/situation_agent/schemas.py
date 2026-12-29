"""态势分析智能体输出契约（pydantic 单一真相源）。

AnalysisCardText 字段规范由 schema 自动生成嵌入 prompt（analysis_schema_json），
输出经 model_validate 校验——prompt 与校验永不漂移。不用 ToolStrategy：
其内部强制 tool_choice="required"，当前 token_plan 私有端点在该模式下挂死
（实测 >150s 无响应）。
"""
from __future__ import annotations

import json

from pydantic import BaseModel, Field


class AnalysisCardText(BaseModel):
    """本轮研判卡片 AI 产出（analyze_node 结构化输出 schema，字段规范即输出契约）。
    全局威胁等级由态势综合算子 globalThreatLevel 确定性承载（P0/P1/P2 已退役），
    智能体只产标题与综合分析两个文案字段。"""

    headline: str = Field(
        min_length=1,
        max_length=60,
        description="30字内研判卡标题：当轮最主要威胁概括（目标名+威胁等级+关键指数），数字取自矩阵",
    )

    synthesis_text: str = Field(
        min_length=1,
        description=(
            "四段研判文案（段标签开头、换行分隔，总≤200字）："
            "【全局态势】≤70字全域态势综合研判（结合历史趋势），每轮必出；"
            "【轮间变化】≤60字轮间变化（新出现/消失目标、等级跃变、意图转变），无显著变化不写本段"
            "【前兆预警】≤40字演变前兆预警（预计下N拍升级）趋势不明朗不写本段，"
            "【预警抖动】≤30字结论稳定性（结论抖动时提示勿随单轮结论反复调整部署）"
            "——后三段基于对话记忆中历轮研判与当轮态势对比有依据时输出；"
            "记忆中无历史研判（首轮/重启）或无显著变化时不写该段"
        ),
    )


def analysis_schema_json() -> str:
    """由 AnalysisCardText 生成嵌入 prompt 的输出契约（schema 单一真相源，
    prompt 与校验永不漂移）。"""
    return json.dumps(AnalysisCardText.model_json_schema(), ensure_ascii=False)
