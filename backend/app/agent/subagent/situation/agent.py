"""内层态势聚合 LLM agent。

工具列表：SITUATION_TOOLS（6 个聚合 @tool）
- 不含 get_current_time（时间词由主 agent 预解析后通过 context_hint 传 since_hours/days）
- 不含 route_to_*（防递归）

懒加载：lifespan 启动期不构建（import 时序复杂），首次调用时构建 + 缓存到进程级变量。
"""
from __future__ import annotations

import asyncio
import logging

from langchain.agents import create_agent

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent.situation.exceptions import SituationAgentBuildError
from app.agent.subagent.situation.prompts import SITUATION_SYSTEM_PROMPT
from app.agent.tool import SITUATION_TOOLS

logger = logging.getLogger(__name__)

# 进程级单例
_situation_agent = None
_build_lock = asyncio.Lock()


async def get_situation_agent():
    """懒加载 + 双检锁（async-safe）。"""
    global _situation_agent
    if _situation_agent is not None:
        return _situation_agent
    async with _build_lock:
        if _situation_agent is not None:
            return _situation_agent
        try:
            checkpointer = await get_subagent_checkpointer("situation")
            _situation_agent = create_agent(
                model=get_llm(),
                tools=list(SITUATION_TOOLS),
                # ToolErrorMiddleware 第一位（first=outermost）：内层工具异常降级不打断；
                # ModelCallLimit before_model 链首位超限优先；ModelRetry 最后=洋葱最内层
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="situation_agent",
                system_prompt=SITUATION_SYSTEM_PROMPT,
            )
        except Exception as e:
            logger.exception("situation agent build failed")
            raise SituationAgentBuildError(
                f"build_agent failed: {type(e).__name__}: {e}", cause=e
            ) from e
        logger.info(
            "situation agent built (tools=%d, checkpointer=%s)",
            len(SITUATION_TOOLS),
            "enabled" if checkpointer is not None else "none",
        )
    return _situation_agent


def reset_situation_agent() -> None:
    """测试用：重置单例。"""
    global _situation_agent
    _situation_agent = None
