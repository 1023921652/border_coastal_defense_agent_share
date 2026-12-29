"""route_to_maritime_consult @tool —— 主控侧海防咨询工具（单）。

把值班员问题转发给海防咨询智能体：凭历史研判记忆作答，需要最新态势时
智能体自主调用其内部工具 refresh_maritime_assessment（重跑三算子），
结合实时数据与历史上下文综合回复。
"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.subagent.maritime.agent import consult_maritime_agent
from app.agent.subagent.maritime.exceptions import MaritimeError

logger = logging.getLogger(__name__)


@tool
async def route_to_maritime_consult(question: str) -> str:
    """海防态势咨询：把值班员的问题转发给海防智能体，凭其历史研判记忆
    （跨轮研判趋势/重复事件）作答；问题涉最新态势时智能体会自主刷新
    实时研判快照后综合回复（不重跑完整推卡链，快）。

    适用场景：海防态势相关问题——「当前海上什么情况」「T-17 最近怎么样」
    「刚才为什么升级 P0」「哪个目标有持续越界趋势」。

    Args:
        question: 值班员的问题原文（保留目标编号等细节，不要改写）。

    返回：海防智能体基于历史研判记忆与最新态势的回答，或 ⚠️ 失败说明。
    """
    logger.info("route_to_maritime_consult called: %s", question[:80])
    try:
        answer = await consult_maritime_agent(question)
    except MaritimeError as e:
        logger.warning("consult failed: code=%s detail=%s", e.error_code, e.detail)
        return f"⚠️ 海防咨询失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in route_to_maritime_consult")
        return f"⚠️ 海防咨询失败 [M_UNKNOWN]：{type(e).__name__}: {e}"
    logger.info("route_to_maritime_consult done: %d chars", len(answer))
    return answer
