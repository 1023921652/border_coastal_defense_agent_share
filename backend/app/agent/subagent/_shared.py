"""子代理共享：tenant 上下文兜底重建 + 记忆维护三件套。

业务背景：
- 主 agent 在 with_tenant_context 包裹下运行，contextvar 在同 asyncio task 内自动透传
- 但子代理可能通过 langgraph 内部 `asyncio.create_task` / 跨 task 调用运行
- 这种场景下 contextvar 不会自动透传，需要从 config["configurable"] 显式重建

设计：
- propagate_tenant_context_from_config(config): async ctx mgr
- 进入时检查 contextvar；若已 set → 沿用（不污染）；若未 set → 从 config 重建
- 退出时仅在「本层 set」的情况下 reset（用 token 标记）

记忆维护三件套（maritime consult / situation_agent / bridge / activator 多方
共用，同源防漂移——多条研判记忆 thread 的轮边界与滑窗语义必须一致）：
- model_node_name(agent)：探测 create_agent 编译图的模型节点名（as_node 用）
- last_ai_text(final)：末条 AI 消息文本归一化
- prune_thread_memory(agent, thread_id)：thread 记忆滑窗（按完整轮删）

注意：
- 仅作兜底；主路径仍是主 agent 入口的 with_tenant_context
- 如果 config 也缺 tenant_id 而 contextvar 也未 set → 不重建，让 repository 的
  _require_tenant() 抛 TenantContextMissingError（清晰的失败信号）
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage, RemoveMessage

from app.core.config import settings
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


def model_node_name(agent: Any) -> str:
    """探测 create_agent 编译图的模型节点名（langchain v1 主线 "model"，
    旧 prebuilt "agent"，版本漂移不写死——as_node 写错抛 InvalidUpdateError）。
    探测失败回退 "model"。bridge 回写主控 / 研判记忆注入均复用本函数。"""
    try:
        names = set(agent.get_graph(xray=True).nodes.keys())
    except Exception:
        return "model"
    for cand in ("model", "agent"):
        if cand in names:
            return cand
    return "model"


def last_ai_text(final: dict) -> str:
    """末条 AI 消息文本（非 str content——多模态 list 等——归空串）。"""
    msgs = final.get("messages") or []
    content = msgs[-1].content if msgs else ""
    return content if isinstance(content, str) else ""


async def prune_thread_memory(agent: Any, thread_id: str,
                              limit: int | None = None) -> None:
    """thread 记忆滑窗：消息数超上限时按完整轮删最老消息。

    轮边界 = HumanMessage 起、下一 HumanMessage 前的全部 AI/Tool 消息
    （研判轮含 respond 工具对 AIMessage(tool_calls)+ToolMessage，必须整轮删
    防孤儿 tool_call 炸后续模型调用）。上限默认 settings.maritime_agent_memory_max_messages
    （研判记忆 thread 共用语义：situation-auto / maritime-auto）；limit 显式
    覆盖（supervisor-timer / supervisor-consult 等异上限 thread）。失败仅
    WARN（记忆多留几条无害）。
    config 自构：后台 task 无 HTTP 入口，tenant 三元组显式进 configurable
    由 propagate 兜底。
    """
    try:
        config = {
            "configurable": {
                "thread_id": thread_id,
                "tenant_id": settings.tracks_system_tenant_id,
                "user_id": settings.tracks_system_user_id,
                "scopes": [],
            },
            "recursion_limit": 8,
        }
        snap = await agent.aget_state(config)
        msgs = list(snap.values.get("messages") or [])
        max_messages = limit if limit is not None else settings.maritime_agent_memory_max_messages
        if len(msgs) <= max_messages:
            return
        removes: list[RemoveMessage] = []
        budget = len(msgs) - max_messages
        i = 0
        while i < len(msgs) and budget > 0:
            if isinstance(msgs[i], HumanMessage):
                j = i + 1
                while j < len(msgs) and not isinstance(msgs[j], HumanMessage):
                    j += 1
                turn = msgs[i:j]
                removes.extend(RemoveMessage(id=m.id) for m in turn if m.id)
                budget -= len(turn)
                i = j
            else:
                # 首条非 Human（历史残留）跳过不删
                i += 1
        if removes:
            await agent.aupdate_state(
                config, {"messages": removes}, as_node=model_node_name(agent)
            )
            logger.info("[subagent] 记忆滑窗：thread=%s 删除 %d 条旧消息",
                        thread_id, len(removes))
    except Exception:
        logger.warning("[subagent] 记忆滑窗裁剪失败（忽略）thread=%s", thread_id,
                       exc_info=True)
