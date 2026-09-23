"""token 用量采集层：contextvar + configure hook 全链路挂 handler。

机制（源码已验证，langchain-core 1.4.8）：
- 模块级单例 ContextVar + ``register_configure_hook(var, inheritable=True)``
  模块加载时注册**一次**。callbacks/manager.py 消费：var.get() 非 None 时
  handler 自动进 callback manager，``handler is var_handler`` 指针比较去重
  （嵌套 run 不双计）。
- inheritable=True 传播子 run；asyncio create_task/gather 拷贝 contextvars
  → 主 agent 的 @tool（route_to_*）task 里 inner agent 的独立 config 也自动
  被钩到——5 个 LLM 子代理零侵入覆盖。
- 不依赖 config 透传 → task 直连路径 ``llm.ainvoke(lc_msgs)``（无 config）
  同样覆盖。
- **勿用官方 ``get_usage_metadata_callback()``**：每次调用注册新 hook，
  累积泄漏。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Optional

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.tracers.context import register_configure_hook

from app.core.config import settings

logger = logging.getLogger("token_usage")

_usage_cv: ContextVar[Optional[UsageMetadataCallbackHandler]] = ContextVar(
    "token_usage_handler", default=None
)
# 模块加载时注册一次（import 系统保证模块体只执行一次；勿移入函数内）
register_configure_hook(_usage_cv, inheritable=True)


@asynccontextmanager
async def no_usage_metering() -> AsyncIterator[None]:
    """系统侧 LLM 调用不计量的公共助手（偏好总结后台任务等）。

    usage_scope 内 asyncio.create_task 会拷贝 contextvar（含计量 handler），
    后台系统调用若不隔离会把 token 记到用户账上；本助手把 handler 置 None
    遮蔽外层，finally 正确恢复。可嵌套（reset 回外层值）。
    """
    token = _usage_cv.set(None)
    try:
        yield
    finally:
        _usage_cv.reset(token)


@asynccontextmanager
async def usage_scope(*, user_id: int, tenant_id: int) -> AsyncIterator[None]:
    """请求级采集上下文（stream_chat / nonstream_chat 入口包裹）。

    finally 保证 agent 抛 APIError / 流式中断 / 客户端断开（generator
    aclose）时**部分 usage 照记**（真实消耗）；record 失败仅 WARN——
    统计是旁路，绝不影响主聊天路径。
    """
    if not settings.token_usage_enabled:
        yield
        return
    # 延迟 import 防环：aggregator → repository → auth.models 无回边，稳妥起见
    from app.agent.llm.token_usage.aggregator import arecord, note_empty_scope

    handler = UsageMetadataCallbackHandler()
    token = _usage_cv.set(handler)
    try:
        yield
    finally:
        _usage_cv.reset(token)  # 非 set(None)：正确恢复外层，防嵌套误伤
        usage = dict(handler.usage_metadata)  # 浅拷贝快照
        if usage:
            try:
                await arecord(user_id=user_id, tenant_id=tenant_id, usage=usage)
            except Exception:
                logger.warning(
                    "[token-usage] record failed (non-fatal)", exc_info=True
                )
        else:
            # provider 未回 usage（缓存/网关剥离）；宁缺勿假，不做估算上报
            note_empty_scope()
