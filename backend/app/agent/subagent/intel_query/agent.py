"""内层情报查询 LLM agent。

工具列表：INTEL_QUERY_TOOLS（12 个查询 @tool）
- 不含 get_current_time（时间词由主 agent 预解析）
- 不含 weather（在 weather 子代理）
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
from app.agent.subagent.intel_query.exceptions import IntelAgentBuildError
from app.agent.subagent.intel_query.prompts import INTEL_QUERY_SYSTEM_PROMPT
from app.agent.tool import INTEL_QUERY_TOOLS

logger = logging.getLogger(__name__)

# 进程级单例
_intel_agent = None
_build_lock = asyncio.Lock()


async def get_intel_agent():
    """懒加载 + 双检锁（async-safe）。"""
    global _intel_agent
    if _intel_agent is not None:
        return _intel_agent
    async with _build_lock:
        if _intel_agent is not None:
            return _intel_agent
        try:
            checkpointer = await get_subagent_checkpointer("intel_query")
            _intel_agent = create_agent(
                model=get_llm(),
                tools=list(INTEL_QUERY_TOOLS),
                # ToolErrorMiddleware 第一位（first=outermost）：内层工具异常降级不打断；
                # ModelCallLimit before_model 链首位超限优先；ModelRetry 最后=洋葱最内层
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="intel_query_agent",
                system_prompt=INTEL_QUERY_SYSTEM_PROMPT,
            )
        except Exception as e:
            logger.exception("intel agent build failed")
            raise IntelAgentBuildError(
                f"build_agent failed: {type(e).__name__}: {e}", cause=e
            ) from e
        logger.info(
            "intel agent built (tools=%d, checkpointer=%s)",
            len(INTEL_QUERY_TOOLS),
            "enabled" if checkpointer is not None else "none",
        )
    return _intel_agent


def reset_intel_agent() -> None:
    """测试用：重置单例。"""
    global _intel_agent
    _intel_agent = None
