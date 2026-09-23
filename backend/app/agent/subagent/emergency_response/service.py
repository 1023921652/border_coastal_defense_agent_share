"""route_to_emergency_response 与内层 agent 之间的薄编排。

职责：
1. 载体校验（至少一个非空）
2. 上下文预注入（collect_context 并发拉取载体详情）
3. 构造内层 agent 输入消息（context_md + scenario 拼自然语言 prompt）
4. 阻塞调 agent.ainvoke + 隔离 thread_id
5. 只取 result["messages"][-1].content（中间 ToolMessage 全部丢弃，不冒泡）
6. 异常分类：构建失败 / 载体缺失 / 推断失败 / 解析失败
"""
from __future__ import annotations

import logging
import time
import uuid

from app.agent.subagent.emergency_response.agent import get_emergency_agent
from app.agent.subagent.emergency_response.context import collect_context
from app.agent.subagent.emergency_response.exceptions import (
    EmergencyAgentBuildError,
    EmergencyResponseError,
    NoContextError,
)

logger = logging.getLogger(__name__)


async def ainvoke_emergency_response(
    target_ids: list[int] | None,
    zone_codes: list[str] | None,
    assessment_id: int | None,
    scenario: str | None,
) -> str:
    """编排：校验 → 预注入 → 构造 prompt → 内层 ainvoke → 取最终 content。

    返回：内层 agent 最终 AIMessage.content（markdown 报告）
    抛出：NoContextError / EmergencyAgentBuildError / EmergencyResponseError
    """
    # 1. 载体校验
    if not any([target_ids, zone_codes, assessment_id]):
        raise NoContextError(
            "至少提供 target_ids / zone_codes / assessment_id 之一"
        )

    # 2. 上下文预注入（并发，单段失败不阻塞）
    context_md = await collect_context(target_ids, zone_codes, assessment_id)

    # 3. 构造 prompt
    user_prompt = (
        f"{context_md}\n\n"
        f"场景描述：{scenario or '（未提供，请按通用应急流程推理）'}\n\n"
        f"请按 [推理流程] 输出应急响应方案。"
    )

    # 4. 阻塞调内层 agent
    try:
        agent = await get_emergency_agent()
    except EmergencyAgentBuildError:
        raise

    thread_id = f"emergency:{uuid.uuid4()}"
    started = time.monotonic()
    # 内层 agent 跨 langgraph task，用 propagate_tenant_context_from_config 兜底重建
    # contextvar（仅当当前 task 未继承主 agent 的 contextvar 时才重建）
    from app.agent.subagent._shared import propagate_tenant_context_from_config
    from app.core.context import (
        scopes_ctx_var,
        tenant_id_ctx_var,
        user_id_ctx_var,
    )
    inner_config = {
        "configurable": {
            "thread_id": thread_id,
            "tenant_id": tenant_id_ctx_var.get() or None,
            "user_id": user_id_ctx_var.get() or None,
            "scopes": list(scopes_ctx_var.get()),
        },
        "recursion_limit": 35,
    }
    try:
        async with propagate_tenant_context_from_config(inner_config):
            result = await agent.ainvoke(
                {"messages": [{"role": "user", "content": user_prompt}]},
                config=inner_config,
            )
    except Exception as e:
        logger.exception(
            "emergency agent invoke failed: targets=%s zones=%s assessment=%s",
            target_ids, zone_codes, assessment_id,
        )
        raise EmergencyResponseError(
            f"agent invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e

    # 5. 只取最终 AIMessage content（中间 ToolMessage 全部丢弃）
    try:
        content: str = result["messages"][-1].content
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        raise EmergencyResponseError(
            f"agent result parse failed: {e}", cause=e
        ) from e

    logger.info(
        "emergency agent done: targets=%s zones=%s assessment=%s "
        "elapsed=%.2fs output_len=%d",
        target_ids, zone_codes, assessment_id,
        time.monotonic() - started, len(content),
    )
    return content
