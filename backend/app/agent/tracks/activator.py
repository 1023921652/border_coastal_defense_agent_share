"""海防图自动激活：1Hz 节拍 + busy-lock（跑不完就跳拍，取最新快照不追旧账）。

为什么 busy-lock：一轮研判（N 目标 × 2 算子 + 海防智能体 LLM + 回写主控）
耗时 3-8s，远超 1s 节拍，不锁会任务堆积雪崩。设计「至多一个激活在跑，
拿不到锁即跳拍」——跳拍直接丢积压取最新快照（drop-stale），永远处理
当前态势而非追旧账。

激活链路（直调，不经主控 LLM）：航迹增量 → 本模块 → ainvoke_maritime()
→ maritime StateGraph（算子 → gate → assemble → analyze_node[海防智能体] → 推卡）
→ bridge 把研判结论回写主控 supervisor-auto thread（零 LLM 成本的记忆增强，
值班员随后问「刚才 T-17 什么情况」主控凭记忆作答；graph.py 内 writeback
调用当前注释禁用）。主控侧双工具
（route_to_maritime / route_to_maritime_consult）只服务值班员主动询问，
与本自动链路互不影响。

主控 agent 实例：后台 task 无 Request 拿不到 app.state——lifespan 装配完经
set_auto_agent() 注入模块级引用（bridge 回写用；构建失败注入 None，回写跳过）。

异常铁律：except Exception 全捕 WARN——后台 task 里 HTTPException 无意义，
绝不阻塞下一节拍。
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.core.config import settings

logger = logging.getLogger(__name__)

# busy-lock：非阻塞判定，拿不到 = 上一轮未完成 → 跳拍
_activate_lock = asyncio.Lock()

# lifespan 注入的主控 agent 引用（maritime bridge 回写研判结论用）
_agent_ref = None


def set_auto_agent(agent) -> None:
    """lifespan 装配完主控 agent 后注入；构建失败传 None（回写跳过）。"""
    global _agent_ref
    _agent_ref = agent


def get_auto_agent():
    """取 lifespan 注入的主控 agent 引用（未装配为 None）。"""
    return _agent_ref


async def _run_maritime_round(inc_count: int) -> None:
    from app.agent.subagent.maritime.exceptions import MaritimeError
    from app.agent.subagent.maritime.service import ainvoke_maritime

    started = time.monotonic()
    try:
        result = await ainvoke_maritime()
        logger.info(
            "[activator] 海防研判完成 targets=%d gate=%s priority=%s "
            "inc=%d elapsed=%.1fs",
            len(result.get("matrix") or {}), result.get("gate_passed"),
            result.get("priority") or "skip", inc_count,
            time.monotonic() - started,
        )
    except MaritimeError as e:
        # 无数据（窗口空）是常态不算错；超时/未知 WARN，下秒节拍自然重试
        log = logger.info if e.error_code == "M_NO_DATA" else logger.warning
        log(
            "[activator] 海防研判失败（下秒自然重试）elapsed=%.1fs "
            "code=%s detail=%s",
            time.monotonic() - started, e.error_code, e.detail,
        )
    except Exception as e:  # noqa: BLE001 —— 后台 task 全捕，不阻塞下一节拍
        logger.warning(
            "[activator] 海防研判异常（下秒自然重试）elapsed=%.1fs %s: %s",
            time.monotonic() - started, type(e).__name__, e,
        )


async def maybe_activate(inc_count: int) -> None:
    """每包增量到达后由 subscriber 调用：busy-lock 跳拍 + 激活海防研判图。"""
    if not settings.tracks_auto_activation_enabled:
        return
    if _activate_lock.locked():
        logger.info("[activator] 跳拍：上一轮研判未完成（增加新航迹点，丢弃过时航迹）")
        return
    # 积压的旧节拍直接扔掉，每轮研判永远基于最新态势快照，不追旧账。
    async with _activate_lock:
        await _run_maritime_round(inc_count)
