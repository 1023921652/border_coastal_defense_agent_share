"""内层应急响应 LLM agent。

工具列表：ALL_COMMON_TOOLS（13 个公共查询）+ mineru 3 件套，共 16 个。
- 预注入覆盖了主 agent 给的载体详情，内层 agent 通常无需再调查询工具
- 但内层 agent 仍可自主补查相关信息（防区祖先 / 航迹历史 / 时间窗口目标 / 设备状态等）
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
from app.agent.subagent.emergency_response.prompts import EMERGENCY_SYSTEM_PROMPT
from app.agent.subagent.emergency_response.exceptions import (
    EmergencyAgentBuildError,
)
from app.agent.tool import EMERGENCY_RESPONES_TOOLS
from app.agent.rag.mineru_rag.tools import (
    mineru_decomposed_search,
    mineru_fulltext_search,
    mineru_simple_search,
)

logger = logging.getLogger(__name__)

# 进程级单例
_emergency_agent = None
_build_lock = asyncio.Lock()


async def get_emergency_agent():
    """懒加载 + 双检锁（async-safe）。"""
    global _emergency_agent
    if _emergency_agent is not None:
        return _emergency_agent
    async with _build_lock:
        if _emergency_agent is not None:
            return _emergency_agent
        try:
            checkpointer = await get_subagent_checkpointer("emergency_response")
            _emergency_agent = create_agent(
                model=get_llm(),
                tools=[
                    *EMERGENCY_RESPONES_TOOLS,
                    mineru_decomposed_search,  # 复合查询拆解检索
                    mineru_simple_search,      # 单句语义检索
                    mineru_fulltext_search,    # BM25 精确术语
                ],
                # ToolErrorMiddleware 第一位（first=outermost）：内层工具异常降级不打断；
                # ModelCallLimit before_model 链首位超限优先；ModelRetry 最后=洋葱最内层
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="emergency_response_agent",
                system_prompt=EMERGENCY_SYSTEM_PROMPT,
            )
        except Exception as e:
            logger.exception("emergency agent build failed")
            raise EmergencyAgentBuildError(
                f"build_agent failed: {type(e).__name__}: {e}", cause=e
            ) from e
        logger.info(
            "emergency agent built (tools=%d, checkpointer=%s)",
            len(EMERGENCY_RESPONES_TOOLS) + 3,
            "enabled" if checkpointer is not None else "none",
        )
    return _emergency_agent


def reset_emergency_agent() -> None:
    """测试用：重置单例。"""
    global _emergency_agent
    _emergency_agent = None
