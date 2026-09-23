"""route_to_situation 与内层 agent 之间的薄编排。

职责：
1. 参数校验（query 非空）
2. **预评估**（_pre_evaluate_unassessed）：自动批量评估未评估目标，让聚合 SQL
   返回真实等级分布而非全 0；永不抛异常（feature flag + scope + timeout 全降级）
3. 构造 inner agent 输入（query + context_hint 拼自然语言 prompt）
4. 阻塞调 agent.ainvoke + 隔离 thread_id + tenant 上下文传播
5. 只取 result["messages"][-1].content（中间 ToolMessage 全部丢弃，不冒泡）
6. 异常分类：构建失败 / 参数缺失 / 超时 / 解析失败
7. 超时保护（asyncio.wait_for 40s + recursion_limit=20 双保险）
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.situation.agent import get_situation_agent
from app.agent.subagent.situation.exceptions import (
    NoSituationQueryError,
    SituationAgentBuildError,
    SituationError,
    SituationInvokeTimeoutError,
    SituationResultParseError,
)
from app.agent.subagent.threat_assessment import aassess_threat_batch
from app.agent.tool._shared.exceptions import DataAccessError
from app.agent.tool._shared.repository import alist_unassessed_targets
from app.core.config import settings
from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)
from app.core.tenant import has_scope

logger = logging.getLogger(__name__)

# wall clock 超时（秒）。inner agent 3 次工具调用 + LLM 推理 P99 约 15s，留 2.5x buffer
_INNER_TIMEOUT_SEC = 40.0


async def _pre_evaluate_unassessed() -> None:
    """situation 调用前预评估作用域内未评估目标。

    业务背景：
        defense_targets.threat_level NULL 时聚合 SQL 全为 0，主 agent 输出"目标未
        进行威胁评估"。本函数在 inner agent 调 @tool 之前，对作用域内未评估目标
        批量执行 PACT 评估，让态势 markdown 返回真实等级分布。

    降级链（任一环节失败都不影响 inner agent 调用）：
        1. feature flag off → 立即返回
        2. 缺 defense:assess scope → INFO 日志返回（inner agent 仍可拿到 unassessed 计数）
        3. repository 错误 → warn 日志返回
        4. 无未评估目标 → INFO 日志返回
        5. 批量评估整体 timeout → warn 日志返回（已评估部分生效）
        6. 批量评估部分失败 → INFO 日志记录失败目标，不阻塞

    永不抛异常（all exception paths return）—— 保证对 inner agent 调用链零影响。
    """
    # 1. feature flag
    if not settings.situation_pre_evaluate_enabled:
        return

    # 2. scope gate（与 route_to_threat_assessment 一致的权限语义）
    if not has_scope("defense:assess"):
        logger.info(
            "situation pre-evaluate skipped: missing defense:assess scope "
            "(user_id=%s)",
            user_id_ctx_var.get(),
        )
        return

    started = time.monotonic()
    max_targets = settings.situation_pre_evaluate_max_targets
    overall_timeout = settings.situation_pre_evaluate_timeout_seconds

    # 3. 查未评估目标列表（多取 1 个用于判断 overflow）
    try:
        async with asyncio.timeout(overall_timeout):
            targets = await alist_unassessed_targets(
                limit=max_targets + 1,
            )
    except asyncio.TimeoutError:
        logger.warning(
            "situation pre-evaluate list timeout after %.1fs", overall_timeout,
        )
        return
    except DataAccessError as e:
        logger.warning(
            "situation pre-evaluate list failed (non-blocking): %s", e.detail,
        )
        return
    except Exception as e:
        # 兜底：任何意外异常都不阻塞 situation 主流程
        logger.warning(
            "situation pre-evaluate list unexpected error (non-blocking): "
            "%s: %s", type(e).__name__, e,
        )
        return

    if not targets:
        logger.info(
            "situation pre-evaluate: no unassessed targets (tenant_id=%s)",
            tenant_id_ctx_var.get(),
        )
        return

    # 4. 截断 + 计算 overflow（超过 max_targets 的部分下次评估）
    overflow = max(0, len(targets) - max_targets)
    ids_to_assess = [t.id for t in targets[:max_targets]]

    # 5. 批量评估（aassess_threat_batch 内部 Semaphore + 单目标 timeout）
    try:
        async with asyncio.timeout(overall_timeout):
            result = await aassess_threat_batch(
                ids_to_assess,
                concurrency=settings.situation_pre_evaluate_concurrency,
                timeout_per_target=5.0,
            )
    except asyncio.TimeoutError:
        logger.warning(
            "situation pre-evaluate batch timeout after %.1fs "
            "(requested=%d, partial result生效)",
            overall_timeout, len(ids_to_assess),
        )
        return
    except Exception as e:
        logger.warning(
            "situation pre-evaluate batch unexpected error (non-blocking): "
            "%s: %s", type(e).__name__, e,
        )
        return

    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "situation pre-evaluate done: assessed=%d failed=%d skipped=%d "
        "overflow=%d duration_ms=%d tenant_id=%s user_id=%s",
        result.assessed_count, result.failed_count, result.skipped_count,
        overflow, duration_ms,
        tenant_id_ctx_var.get(), user_id_ctx_var.get(),
    )
    if result.failed:
        logger.info(
            "situation pre-evaluate failed targets: %s",
            result.failed,
        )
    if result.skipped:
        logger.info(
            "situation pre-evaluate skipped targets: %s",
            result.skipped,
        )


async def ainvoke_situation(
    query: str,
    context_hint: str | None,
) -> str:
    """编排：校验 → 预评估 → 构造 prompt → 内层 ainvoke → 取最终 content。

    返回：内层 agent 最终 AIMessage.content（markdown 数据）
    抛出：NoSituationQueryError / SituationAgentBuildError /
         SituationInvokeTimeoutError / SituationResultParseError / SituationError
    """
    # 1. 参数校验
    if not query or not query.strip():
        raise NoSituationQueryError("query 参数为空")
    query = query.strip()
    if context_hint:
        context_hint = context_hint.strip()

    # 2. 预评估（永不抛；feature flag + scope + timeout 全降级在内部处理）
    # 这个没有指定时间，初次压力大，但是每一个目标（多条航迹记录）只评估最新的
    await _pre_evaluate_unassessed()

    # 2. 构造 prompt
    parts = [f"## query\n{query}"]
    if context_hint:
        parts.append(f"## context_hint\n{context_hint}")
    parts.append("请按 [输出格式] 返回聚合结果。")
    user_prompt = "\n\n".join(parts)

    # 3. 阻塞调内层 agent
    try:
        agent = await get_situation_agent()
    except SituationAgentBuildError:
        raise

    thread_id = f"situation:{uuid.uuid4()}"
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
        "recursion_limit": 20,  # 3 工具调用 × 6 步冗余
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
                    "situation agent timeout after %.1fs: query=%.100s",
                    _INNER_TIMEOUT_SEC, query,
                )
                raise SituationInvokeTimeoutError(
                    f"inner agent 超过 {_INNER_TIMEOUT_SEC}s 未完成", cause=e
                ) from e
    except SituationError:
        raise
    except Exception as e:
        logger.exception(
            "situation agent invoke failed: query=%.100s hint=%s",
            query, context_hint,
        )
        raise SituationError(
            f"agent invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e

    # 4. 只取最终 AIMessage content（中间 ToolMessage 全部丢弃）
    try:
        content: str = result["messages"][-1].content
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise SituationResultParseError(
            f"agent result 结构异常: {e}", cause=e
        ) from e

    if not isinstance(content, str):
        raise SituationResultParseError(
            f"content 类型异常: {type(content).__name__}",
        )

    logger.info(
        "situation agent done: query=%.100s hint=%s elapsed=%.2fs output_len=%d",
        query, context_hint,
        time.monotonic() - started, len(content),
    )
    return content
