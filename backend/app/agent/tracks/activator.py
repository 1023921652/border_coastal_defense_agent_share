"""主控自动激活：1Hz 节拍 + busy-lock（跑不完就跳拍，取最新快照不追旧账）。

为什么 busy-lock：主控一轮（route_to_maritime → 子图 → 三层算子）耗时 3-8s，
远超 1s 节拍，不锁会任务堆积雪崩。设计「至多一个激活在跑，拿不到锁即跳拍」
——跳拍直接丢积压取最新快照（drop-stale），永远处理当前态势而非追旧账。

主控在链路中的价值：研判矩阵经工具返回进入主控上下文（supervisor:auto
thread + Redis checkpointer 记忆）——值班员随后在助手问「刚才 T-17 什么
情况」，主控能凭记忆回答；未来阶段四方案生成也由它统一调度。

agent 实例：后台 task 无 Request 拿不到 app.state——lifespan 装配完经
set_auto_agent() 注入模块级引用（构建失败注入 None，激活降级跳过）。

异常铁律：except Exception 全捕 WARN——后台 task 里 HTTPException 无意义，
绝不阻塞下一节拍。
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.auth.deps import AuthContext
from app.core.config import settings

logger = logging.getLogger(__name__)

# busy-lock：非阻塞判定，拿不到 = 上一轮未完成 → 跳拍
_activate_lock = asyncio.Lock()

# lifespan 注入的主控 agent 引用
_agent_ref = None

# 系统 AuthContext（不走 JWT decode 链：jti="system"/exp=0 仅占位）
_system_ctx_cache: AuthContext | None = None

# 摘要里最多列出的目标数（防 N 大撑爆 prompt）
_SUMMARY_MAX_TARGETS = 12


def set_auto_agent(agent) -> None:
    """lifespan 装配完主控 agent 后注入；构建失败传 None（激活跳过）。"""
    global _agent_ref
    _agent_ref = agent


def _system_ctx() -> AuthContext:
    global _system_ctx_cache
    if _system_ctx_cache is None:
        _system_ctx_cache = AuthContext(
            user_id=settings.tracks_system_user_id,
            tenant_id=settings.tracks_system_tenant_id,
            roles=["system"],
            scopes=[],
            jti="system",
            exp=0,
        )
    return _system_ctx_cache


async def _snapshot_summary(inc_count: int) -> str | None:
    """时间窗快照 → 事件消息文本（逐目标一行，超长截断）。"""
    from app.agent.tracks.window import track_registry
    from app.core.time import now_bj_aware

    snap = await track_registry.snapshot()
    if not snap:
        return None
    lines = []
    # 上下文中限制了目标的数量
    for tid, pts in list(snap.items())[:_SUMMARY_MAX_TARGETS]:
        latest = pts[-1] if pts else {}
        tags = ",".join(latest.get("anomaly_tags") or []) or "-"
        lines.append(
            f"- {tid}（{latest.get('flag', 'unknown')}）"
            f"{latest.get('lon', 0):.4f},{latest.get('lat', 0):.4f} "
            f"sog{latest.get('sog', 0):.1f} cog{latest.get('cog', 0):.0f} "
            f"anomaly=[{tags}]"
        )
    ts = now_bj_aware().strftime("%H:%M:%S")
    hidden = len(snap) - min(len(snap), _SUMMARY_MAX_TARGETS)
    head = f"[态势事件 {ts}] 窗口内 {len(snap)} 目标，本轮增量 {inc_count}："
    if hidden > 0:
        head += f"（仅列前 {_SUMMARY_MAX_TARGETS}，余 {hidden} 略）"
    return (
        head + "\n" + "\n".join(lines)
        + "\n请立即调用 route_to_maritime 完成多目标研判，并用一句话确认调度。"
    )


async def _run_supervisor_round(inc_count: int) -> None:
    from app.agent.llm import get_llm
    from app.chat.schemas import ChatCompletionRequest, ChatMessage
    from app.chat.service import nonstream_chat

    agent = _agent_ref
    if agent is None:
        logger.warning("[activator] 主控 agent 未就绪，本轮跳过")
        return

    content = await _snapshot_summary(inc_count)
    if content is None:
        return

    started = time.monotonic()
    try:
        req = ChatCompletionRequest(
            model=settings.default_model,
            messages=[ChatMessage(role="user", content=content)],
            stream=False,
        )
        # thread 固定 supervisor-auto：自动研判记忆与人工会话隔离
        # （不用冒号——chat history 文件持久化拿 thread_id 当文件名，Windows 非法）
        await nonstream_chat(
            agent, get_llm(), req,
            thread_id="supervisor-auto", ctx=_system_ctx(),
        )
        logger.info(
            "[activator] 主控激活完成 elapsed=%.1fs", time.monotonic() - started
        )
    except Exception as e:  # noqa: BLE001 —— 后台 task 全捕，不阻塞下一节拍
        logger.warning(
            "[activator] 主控激活失败（下秒自然重试）elapsed=%.1fs err=%s",
            time.monotonic() - started, e,
        )


async def maybe_activate(inc_count: int) -> None:
    """每包增量到达后由 subscriber 调用：busy-lock 跳拍 + 激活主控研判。"""
    if not settings.tracks_auto_activation_enabled:
        return
    if _activate_lock.locked():
        logger.info("[activator] 跳拍：上一轮研判未完成（drop-stale 取最新快照）")
        return
    async with _activate_lock:
        await _run_supervisor_round(inc_count)
