"""请求级 tenant 上下文管理。

业务背景：
- agent 是进程级单例，@tool 与 repository 不在 HTTP 请求栈内
- 必须显式注入「当前请求的 user_id / tenant_id / scopes」到 contextvar
- repository 通过 `_require_tenant()` 读 contextvar，做 where 过滤
- 跨租户访问与 NotFound 对外行为一致（防 IDOR / timing attack）

设计要点：
- `with_tenant_context` 是 async ctx mgr，set 与 reset 严格配对，异常路径也清理
- contextvar 是 task-local（asyncio task 间互不污染）
- reset 用 ContextVar.reset(token) 而非 set("")，避免污染外层
- 清理路径的 reset 异常被吞掉（避免 finally 抛出掩盖主异常）
- 进入时打 DEBUG 日志（含 tenant_id/user_id 便于追踪调用栈）
"""
from __future__ import annotations

import contextlib
import logging
from typing import AsyncIterator

from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)

logger = logging.getLogger(__name__)


@contextlib.asynccontextmanager
async def with_tenant_context(
    *,
    tenant_id: int,
    user_id: int,
    scopes: list[str] | tuple[str, ...] | None = None,
) -> AsyncIterator[None]:
    """请求级 tenant 上下文。set 严格配对 reset，异常路径也清理。

    用法：
        async with with_tenant_context(tenant_id=ctx.tenant_id, user_id=ctx.user_id, scopes=ctx.scopes):
            await agent.ainvoke(...)  # repository 内部 get() contextvar

    嵌套调用安全：ContextVar.set 返回 token，reset(token) 恢复外层值。
    """
    tid_tok = tenant_id_ctx_var.set(str(tenant_id))
    uid_tok = user_id_ctx_var.set(str(user_id))
    scp_tok = scopes_ctx_var.set(tuple(scopes or ()))

    logger.debug(
        "[tenant] enter context: tenant_id=%s user_id=%s scopes=%s",
        tenant_id, user_id, list(scopes or ()),
    )

    try:
        yield
    finally:
        # reset 不抛 —— 即使 token 失效也吞掉，避免清理路径再抛掩盖主异常
        for var, tok in (
            (tenant_id_ctx_var, tid_tok),
            (user_id_ctx_var, uid_tok),
            (scopes_ctx_var, scp_tok),
        ):
            try:
                var.reset(tok)
            except (LookupError, ValueError):
                # token 不属于当前 contextvar（极少见，比如嵌套 set 被中途篡改）
                logger.warning("[tenant] reset failed for %s; context may leak", var.name)


def get_current_tenant_id() -> int | None:
    """显式取当前 tenant_id；未 set 或非法 → None。

    用于 @tool / 子代理 service 内显式读取（如 audit log）。
    repository 内部用 _require_tenant()（抛异常）；这里只查询。
    """
    raw = tenant_id_ctx_var.get()
    if not raw:
        return None
    try:
        tid = int(raw)
    except (TypeError, ValueError):
        return None
    return tid if tid > 0 else None


def get_current_user_id() -> int | None:
    """显式取当前 user_id；未 set → None。"""
    raw = user_id_ctx_var.get()
    if not raw:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def get_current_scopes() -> tuple[str, ...]:
    """显式取当前 scopes；未 set → 空 tuple。"""
    return scopes_ctx_var.get()


def has_scope(name: str) -> bool:
    """判断当前请求是否拥有某 scope。"""
    return name in scopes_ctx_var.get()
