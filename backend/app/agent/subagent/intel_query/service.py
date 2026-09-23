"""route_to_intel_query 与内层 agent 之间的薄编排。

职责：
1. 参数校验（query 非空）
2. 构造 inner agent 输入（query + context_hint 拼自然语言 prompt）
3. 阻塞调 agent.ainvoke + 隔离 thread_id + tenant 上下文传播
4. 只取 result["messages"][-1].content（中间 ToolMessage 全部丢弃，不冒泡）
5. 异常分类：构建失败 / 参数缺失 / 超时 / 解析失败
6. 超时保护（asyncio.wait_for + wall clock 30s）
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.intel_query.agent import get_intel_agent
from app.agent.subagent.intel_query.exceptions import (
    IntelAgentBuildError,
    IntelInvokeTimeoutError,
    IntelQueryError,
    IntelResultParseError,
    NoQueryError,
)
from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)

logger = logging.getLogger(__name__)

# wall clock 超时（秒）。inner agent 5 次工具调用 + LLM 推理 P99 约 12s，留 2.5x buffer
_INNER_TIMEOUT_SEC = 30.0


async def ainvoke_intel_query(
    query: str,
    context_hint: str | None,
) -> str:
    """编排：校验 → 构造 prompt → 内层 ainvoke → 取最终 content。

    返回：内层 agent 最终 AIMessage.content（markdown 数据）
    抛出：NoQueryError / IntelAgentBuildError / IntelInvokeTimeoutError /
         IntelResultParseError / IntelQueryError
    """
    # 1. 参数校验
    if not query or not query.strip():
        raise NoQueryError("query 参数为空")
    query = query.strip()
    if context_hint:
        context_hint = context_hint.strip()

    # 2. 构造 prompt
    parts = [f"## query\n{query}"]
    if context_hint:
        parts.append(f"## context_hint\n{context_hint}")
    parts.append("请按 [输出格式] 返回查询结果。")
    user_prompt = "\n\n".join(parts)

    # 3. 阻塞调内层 agent
    try:
        agent = await get_intel_agent()
    except IntelAgentBuildError:
        raise

    thread_id = f"intel_query:{uuid.uuid4()}"
    started = time.monotonic()
    # 内层 agent 跨 langgraph task，用 propagate_tenant_context_from_config 兜底重建
    # contextvar（仅当当前 task 未继承主 agent 的 contextvar 时才重建）
    inner_config = {
        "configurable": {
            "thread_id": thread_id,
            "tenant_id": tenant_id_ctx_var.get() or None,
            "user_id": user_id_ctx_var.get() or None,
            "scopes": list(scopes_ctx_var.get()),
        },
        "recursion_limit": 25,  # 5 工具调用 × 5 步冗余
    }

    try:
        async with propagate_tenant_context_from_config(inner_config):
            # wall clock 超时保护（防 LLM 单次推理慢导致 recursion_limit 不触发）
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
                    "intel agent timeout after %.1fs: query=%.100s",
                    _INNER_TIMEOUT_SEC, query,
                )
                raise IntelInvokeTimeoutError(
                    f"inner agent 超过 {_INNER_TIMEOUT_SEC}s 未完成", cause=e
                ) from e
    except IntelQueryError:
        raise
    except Exception as e:
        logger.exception(
            "intel agent invoke failed: query=%.100s hint=%s",
            query, context_hint,
        )
        raise IntelQueryError(
            f"agent invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e

    # 4. 只取最终 AIMessage content（中间 ToolMessage 全部丢弃）
    try:
        content: str = result["messages"][-1].content
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise IntelResultParseError(
            f"agent result 结构异常: {e}", cause=e
        ) from e

    if not isinstance(content, str):
        raise IntelResultParseError(
            f"content 类型异常: {type(content).__name__}",
        )

    logger.info(
        "intel agent done: query=%.100s hint=%s elapsed=%.2fs output_len=%d",
        query, context_hint,
        time.monotonic() - started, len(content),
    )
    return content
