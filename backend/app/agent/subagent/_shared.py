"""子代理共享：tenant 上下文兜底重建。

业务背景：
- 主 agent 在 with_tenant_context 包裹下运行，contextvar 在同 asyncio task 内自动透传
- 但子代理可能通过 langgraph 内部 `asyncio.create_task` / 跨 task 调用运行
- 这种场景下 contextvar 不会自动透传，需要从 config["configurable"] 显式重建

设计：
- propagate_tenant_context_from_config(config): async ctx mgr
- 进入时检查 contextvar；若已 set → 沿用（不污染）；若未 set → 从 config 重建
- 退出时仅在「本层 set」的情况下 reset（用 token 标记）

注意：
- 仅作兜底；主路径仍是主 agent 入口的 with_tenant_context
- 如果 config 也缺 tenant_id 而 contextvar 也未 set → 不重建，让 repository 的
  _require_tenant() 抛 TenantContextMissingError（清晰的失败信号）
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any, AsyncIterator

from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)
from app.core.tenant import with_tenant_context

logger = logging.getLogger(__name__)


def _extract_ctx_from_config(config: Any) -> tuple[int | None, int | None, list[str]]:
    """从 langgraph config['configurable'] 提取 (tenant_id, user_id, scopes)。

    config 可能是 None / dict / mapping；configurable 子字典也可能缺失。
    返回 (None, None, []) 表示 config 未携带用户上下文。
    """
    if not config:
        return None, None, []
    cfg = config.get("configurable", {}) if isinstance(config, dict) else {}
    if not isinstance(cfg, dict):
        return None, None, []
    tid = cfg.get("tenant_id")
    uid = cfg.get("user_id")
    scopes = list(cfg.get("scopes") or [])
    try:
        tid_int = int(tid) if tid is not None else None
    except (TypeError, ValueError):
        tid_int = None
    try:
        uid_int = int(uid) if uid is not None else None
    except (TypeError, ValueError):
        uid_int = None
    return tid_int, uid_int, scopes


@contextlib.asynccontextmanager
async def propagate_tenant_context_from_config(config: Any) -> AsyncIterator[None]:
    """子代理入口包裹：contextvar 已 set 则沿用，否则从 config 重建。

    用法：
        async with propagate_tenant_context_from_config(config):
            result = await inner_agent.ainvoke(...)

    决策逻辑：
    - contextvar tenant_id 非空 → 已在 with_tenant_context 内，直接 yield（不重建）
    - contextvar 为空 + config 携带 tenant_id → 重建 contextvar，yield，最后 reset
    - 两者皆空 → 不重建，让下游 _require_tenant 抛 TenantContextMissingError
    """
    current_tid = tenant_id_ctx_var.get()
    if current_tid:
        # 主路径已 set，沿用
        yield
        return

    tid, uid, scopes = _extract_ctx_from_config(config)
    if tid is None or tid <= 0:
        # config 也无；不重建，下游会抛 TenantContextMissingError（清晰的失败信号）
        logger.debug(
            "[subagent] propagate skip: contextvar empty and config has no tenant_id"
        )
        yield
        return

    logger.debug(
        "[subagent] propagate rebuild from config: tenant_id=%s user_id=%s scopes=%d",
        tid, uid, len(scopes),
    )
    async with with_tenant_context(
        tenant_id=tid,
        user_id=uid if uid is not None else 0,
        scopes=scopes,
    ):
        yield


def get_trigger_user_id() -> str | None:
    """取当前请求 user_id（用于审计字段 triggered_by）。

    替代旧的 triggered_by 函数参数：通过 contextvar 隐式获取，避免子代理
    service 层把 user_id 暴露成参数。返回 str(user_id) 或 None。
    """
    raw = user_id_ctx_var.get()
    if not raw:
        return None
    try:
        uid = int(raw)
    except (TypeError, ValueError):
        return None
    return str(uid) if uid > 0 else None
