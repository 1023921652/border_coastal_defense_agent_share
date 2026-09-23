"""route_to_weather 与内层 agent 之间的薄编排。

weather agent wall clock 超时较短（20s），因为：
- Redis 缓存命中：~50ms
- 缓存未命中 + QWeather API：~2-5s
- LLM 推理 + 工具调用：~3-8s
- 留 2.5x buffer → 20s
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional

from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.weather.agent import get_weather_agent
from app.agent.subagent.weather.exceptions import (
    NoWeatherRequestError,
    WeatherAgentBuildError,
    WeatherError,
    WeatherInvokeTimeoutError,
    WeatherResultParseError,
)
from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)

logger = logging.getLogger(__name__)

# wall clock 超时（秒）。Redis 缓存 + QWeather API + LLM 推理 P99 约 8s，留 2.5x buffer
_INNER_TIMEOUT_SEC = 20.0


async def ainvoke_weather(
    request: str,
    kind: Optional[str],
) -> str:
    """编排：校验 → 构造 prompt → 内层 ainvoke → 取最终 content。

    返回：内层 agent 最终 AIMessage.content（markdown 天气数据 + 业务影响）
    抛出：NoWeatherRequestError / WeatherAgentBuildError / WeatherInvokeTimeoutError /
         WeatherResultParseError / WeatherError
    """
    # 1. 参数校验
    if not request or not request.strip():
        raise NoWeatherRequestError("request 参数为空")
    request = request.strip()
    if kind:
        kind = kind.strip()

    # 2. 构造 prompt
    parts = [f"## request\n{request}"]
    if kind:
        parts.append(f"## kind\n{kind}")
    parts.append("请按 [输出格式] 返回天气查询结果。")
    user_prompt = "\n\n".join(parts)

    # 3. 阻塞调内层 agent
    try:
        agent = await get_weather_agent()
    except WeatherAgentBuildError:
        raise

    thread_id = f"weather:{uuid.uuid4()}"
    started = time.monotonic()
    inner_config = {
        "configurable": {
            "thread_id": thread_id,
            "tenant_id": tenant_id_ctx_var.get() or None,
            "user_id": user_id_ctx_var.get() or None,
            "scopes": list(scopes_ctx_var.get()),
        },
        "recursion_limit": 12,  # 2 工具调用 × 5 步冗余 + buffer
    }

    try:
        async with propagate_tenant_context_from_config(inner_config):
            try:
                result = await asyncio.wait_for(
                    agent.ainvoke(
                        {"messages": [{"role": "user", "content": user_prompt}]},
                        config=inner_config,
                    ),
                    timeout=_INNER_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError as e:
                logger.warning(
                    "weather agent timeout after %.1fs: request=%.100s",
                    _INNER_TIMEOUT_SEC, request,
                )
                raise WeatherInvokeTimeoutError(
                    f"inner agent 超过 {_INNER_TIMEOUT_SEC}s 未完成", cause=e
                ) from e
    except WeatherError:
        raise
    except Exception as e:
        logger.exception(
            "weather agent invoke failed: request=%.100s kind=%s",
            request, kind,
        )
        raise WeatherError(
            f"agent invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e

    # 4. 只取最终 AIMessage content
    try:
        content: str = result["messages"][-1].content
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise WeatherResultParseError(
            f"agent result 结构异常: {e}", cause=e
        ) from e

    if not isinstance(content, str):
        raise WeatherResultParseError(
            f"content 类型异常: {type(content).__name__}",
        )

    logger.info(
        "weather agent done: request=%.100s kind=%s elapsed=%.2fs output_len=%d",
        request, kind,
        time.monotonic() - started, len(content),
    )
    return content
