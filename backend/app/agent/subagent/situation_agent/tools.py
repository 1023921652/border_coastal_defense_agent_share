"""situation_agent 工具层：route_to_situation_agent（主控侧路由）。

import 约定（断环，route_to_coa 同范式）：跨包重依赖（maritime.assembly、
本包 agent）函数体内**延迟 import**，模块顶层不 import；tracks.window /
_shared.operators / c2.client 为叶依赖顶层引入（tool/operators.py 同款）。

@tool 永不抛铁律（tool/operators.py 同款）：TenantContextMissingError →
re-raise（系统 bug 走 500）；OperatorError → ⚠️ 降级文案；未知 Exception →
⚠️ 异常文案。本工具只读研判：不推卡、不落库、不触发 auto-coa（推帧链路
归 _direct_round 研判轮）。
"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import (
    OperatorError,
    TenantContextMissingError,
)
from app.agent.tool._shared.operators import (
    af_assess_situation,
    research_targets_from_snap,
)
from app.agent.tracks.window import track_registry
from app.c2.client import aget_scenario

logger = logging.getLogger(__name__)


@tool
async def route_to_situation_agent() -> str:
    """态势综合研判：对当前时间窗内全量目标执行一轮综合态势研判
    （态势综合算子 + 态势智能体 AI 四段研判），返回研判结论。

    适用场景：值班员要求当场研判当前全局态势——「立即研判当前态势」
    「现在海上情况怎么样」「重新研判一遍所有目标」。

    Args: 无（自动取当前时间窗全量目标；友好目标已滤除）。

    返回：态势研判结论（标题 + 综合摘要 + 四段分析 markdown），
    或降级/失败 ⚠️ 说明。
    """
    # 延迟 import 断环（见模块 docstring）
    from app.agent.subagent.maritime.assembly import (
        build_matrix_from_summaries,
        fallback_synthesis,
    )
    from app.agent.subagent.situation_agent.agent import ainvoke_situation_agent

    try:
        snap = await track_registry.snapshot()
        targets = research_targets_from_snap(snap)
        if not targets:
            return ("当前时间窗内无有效研判目标（友好目标已滤除或航迹不足 2 点），"
                    "无法执行综合态势研判。")
        try:
            synthesis = await af_assess_situation(
                [t["schema"] for t in targets], await aget_scenario())
            matrix = build_matrix_from_summaries(targets, synthesis)
        except OperatorError as e:
            # 镜像 _direct_round：算子降级不弃轮——matrix 全 failed +
            # fallback_synthesis 继续喂智能体（LLM 仍研判）
            logger.warning("[route_to_situation] 综合算子降级：%s", e)
            matrix = build_matrix_from_summaries(targets, {})
            synthesis = fallback_synthesis(matrix)
        # epilogue=False：工具结果已在 supervisor-consult 会话中，
        # 跳过收尾回写避免同会话重复注入（用户裁定）
        result = await ainvoke_situation_agent(matrix, synthesis, epilogue=False)
    except TenantContextMissingError:
        raise
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("[route_to_situation] 未知异常")
        return f"⚠️ 综合态势研判异常：{e!r}"
    if result is None:
        # ainvoke 契约不抛、失败返 None —— 算子确定性结果降级文案
        return ("⚠️ 综合态势研判降级：AI 研判文案生成失败，以下为综合算子确定性结果——"
                f"全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
                f"研判目标 {len(targets)} 个。")
    return (f"## {result['headline']}\n\n{result['synthesis_text']}"
            f"\n\n---\n\n{result['analysis_md']}")
