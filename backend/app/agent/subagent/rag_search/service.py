"""route_to_rag_search 与内层 agent 之间的薄编排。

职责：
1. 参数校验（question 非空）
2. 构造 inner agent 输入（question + doc_filter 拼自然语言 prompt）
3. 阻塞调 agent.ainvoke + 隔离 thread_id + tenant 上下文传播
4. 只取 result["messages"][-1].content
5. 异常分类：构建失败 / 参数缺失 / 超时 / 解析失败
6. 超时保护（asyncio.wait_for + wall clock 60s，因 Milvus 检索 + LLM 拆解较慢）
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional

from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.rag_search.agent import get_rag_agent
from app.agent.subagent.rag_search.exceptions import (
    NoQuestionError,
    RagAgentBuildError,
    RagInvokeTimeoutError,
    RagResultParseError,
    RagSearchError,
)
from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)

logger = logging.getLogger(__name__)

# wall clock 超时（秒）。Milvus dense + BM25 + LLM 拆解 P99 约 25s，留 2.4x buffer
_INNER_TIMEOUT_SEC = 60.0


async def ainvoke_rag_search(
    question: str,
    doc_filter: Optional[list[str]],
) -> str:
    """编排：校验 → 构造 prompt → 内层 ainvoke → 取最终 content。

    返回：内层 agent 最终 AIMessage.content（markdown 引用）
    抛出：NoQuestionError / RagAgentBuildError / RagInvokeTimeoutError /
         RagResultParseError / RagSearchError
    """
    # 1. 参数校验
    if not question or not question.strip():
        raise NoQuestionError("question 参数为空")
    question = question.strip()

    # 2. 构造 prompt
    parts = [f"## question\n{question}"]
    if doc_filter:
        parts.append(f"## doc_filter\n{', '.join(doc_filter)}")
    parts.append("请按 [输出格式] 返回检索结果。")
    user_prompt = "\n\n".join(parts)

    # 3. 阻塞调内层 agent
    try:
        agent = await get_rag_agent()
    except RagAgentBuildError:
        raise

    thread_id = f"rag_search:{uuid.uuid4()}"
    started = time.monotonic()
    inner_config = {
        "configurable": {
            "thread_id": thread_id,
            "tenant_id": tenant_id_ctx_var.get() or None,
            "user_id": user_id_ctx_var.get() or None,
            "scopes": list(scopes_ctx_var.get()),
        },
        "recursion_limit": 15,  # 3 工具调用 × 5 步冗余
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
                    "rag agent timeout after %.1fs: question=%.100s",
                    _INNER_TIMEOUT_SEC, question,
                )
                raise RagInvokeTimeoutError(
                    f"inner agent 超过 {_INNER_TIMEOUT_SEC}s 未完成", cause=e
                ) from e
    except RagSearchError:
        raise
    except Exception as e:
        logger.exception(
            "rag agent invoke failed: question=%.100s filter=%s",
            question, doc_filter,
        )
        raise RagSearchError(
            f"agent invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e

    # 4. 只取最终 AIMessage content
    try:
        content: str = result["messages"][-1].content
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise RagResultParseError(
            f"agent result 结构异常: {e}", cause=e
        ) from e

    if not isinstance(content, str):
        raise RagResultParseError(
            f"content 类型异常: {type(content).__name__}",
        )

    logger.info(
        "rag agent done: question=%.100s filter=%s elapsed=%.2fs output_len=%d",
        question, doc_filter,
        time.monotonic() - started, len(content),
    )
    return content
