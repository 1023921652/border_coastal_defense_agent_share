"""内层文档检索 LLM agent。

工具列表：RAG_SEARCH_TOOLS（3 个 mineru @tool）
- 不含 get_current_time（无需时间感知）
- 不含 route_to_*（防递归）

懒加载：lifespan 启动期不构建，首次调用时构建 + 缓存到进程级变量。
"""
from __future__ import annotations

import asyncio
import logging

from langchain.agents import create_agent

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent.rag_search.exceptions import RagAgentBuildError
from app.agent.subagent.rag_search.prompts import RAG_SEARCH_SYSTEM_PROMPT
from app.agent.tool import RAG_SEARCH_TOOLS

logger = logging.getLogger(__name__)

# 进程级单例
_rag_agent = None
_build_lock = asyncio.Lock()


async def get_rag_agent():
    """懒加载 + 双检锁（async-safe）。"""
    global _rag_agent
    if _rag_agent is not None:
        return _rag_agent
    async with _build_lock:
        if _rag_agent is not None:
            return _rag_agent
        try:
            checkpointer = await get_subagent_checkpointer("rag_search")
            _rag_agent = create_agent(
                model=get_llm_no_thinking(),
                tools=list(RAG_SEARCH_TOOLS),
                # ToolErrorMiddleware 第一位（first=outermost）：内层工具异常降级不打断；
                # ModelCallLimit before_model 链首位超限优先；ModelRetry 最后=洋葱最内层
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="rag_search_agent",
                system_prompt=RAG_SEARCH_SYSTEM_PROMPT,
            )
        except Exception as e:
            logger.exception("rag agent build failed")
            raise RagAgentBuildError(
                f"build_agent failed: {type(e).__name__}: {e}", cause=e
            ) from e
        logger.info(
            "rag agent built (tools=%d, checkpointer=%s)",
            len(RAG_SEARCH_TOOLS),
            "enabled" if checkpointer is not None else "none",
        )
    return _rag_agent


def reset_rag_agent() -> None:
    """测试用：重置单例。"""
    global _rag_agent
    _rag_agent = None
