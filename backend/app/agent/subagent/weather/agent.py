"""内层天气查询 LLM agent。

工具列表：WEATHER_TOOLS（4 个天气 @tool）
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
from app.agent.subagent.weather.exceptions import WeatherAgentBuildError
from app.agent.subagent.weather.prompts import WEATHER_SYSTEM_PROMPT
from app.agent.tool import WEATHER_TOOLS

logger = logging.getLogger(__name__)

# 进程级单例
_weather_agent = None
_build_lock = asyncio.Lock()


async def get_weather_agent():
    """懒加载 + 双检锁（async-safe）。"""
    global _weather_agent
    if _weather_agent is not None:
        return _weather_agent
    async with _build_lock:
        if _weather_agent is not None:
            return _weather_agent
        try:
            checkpointer = await get_subagent_checkpointer("weather")
            _weather_agent = create_agent(
                model=get_llm_no_thinking(),
                tools=list(WEATHER_TOOLS),
                # ToolErrorMiddleware 第一位（first=outermost）：内层工具异常降级不打断；
                # ModelCallLimit before_model 链首位超限优先；ModelRetry 最后=洋葱最内层
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="weather_agent",
                system_prompt=WEATHER_SYSTEM_PROMPT,
            )
        except Exception as e:
            logger.exception("weather agent build failed")
            raise WeatherAgentBuildError(
                f"build_agent failed: {type(e).__name__}: {e}", cause=e
            ) from e
        logger.info(
            "weather agent built (tools=%d, checkpointer=%s)",
            len(WEATHER_TOOLS),
            "enabled" if checkpointer is not None else "none",
        )
    return _weather_agent


def reset_weather_agent() -> None:
    """测试用：重置单例。"""
    global _weather_agent
    _weather_agent = None
