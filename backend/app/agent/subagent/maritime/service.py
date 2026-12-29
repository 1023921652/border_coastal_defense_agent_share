"""maritime 图对外服务入口：墙钟超时 + 异常翻译 + 研判矩阵组装。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from app.agent.subagent.maritime.exceptions import (
    MaritimeError,
    MaritimeNoDataError,
    MaritimeTimeoutError,
    wrap_unknown,
)
from app.agent.subagent.maritime.graph import get_maritime_app
from app.agent.tool._shared.operators import research_targets_from_snap
from app.agent.tracks.window import track_registry
from app.core.config import settings
from app.core.time import now_bj_aware
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)


def _record_round(
    *, trace_id: str, thread_id: str, ok: bool, elapsed_sec: float,
    tid_count: int, final: Optional[dict] = None,
    error: Optional[Exception] = None,
) -> None:
    """研判轮次 root span（阶段Ⅱ；trace_id=实际生效链路 id（定时链路沿用
    外层 activation trace），thread_id=graph checkpointer 互查锚点）。"""
    card = (final or {}).get("card") or {}
    recorder.record_span(
        interface="maritime_round", name="主控研判轮次", agent="research", stage_no=2,
        trace_id=trace_id, ok=ok, duration_ms=elapsed_sec * 1000,
        input_summary=f"时间窗 {tid_count} 目标",
        output_summary=(
            f"sid={card.get('situationId') or '-'}"
            if final else None
        ),
        task_id=card.get("situationId"),
        attributes={"thread_id": thread_id},
        error=str(error) if error else None,
    )


def _record_dispatch(tids: list[str], trace_id: str, thread_id: str) -> None:
    """调度海防研判graph叙事 span（主控智能体第（2）子任务；周期激活与
    调度是同一动作，单条 span 承载。request 带窗口目标清单供 L1 详情
    渲染参数；瞬时叙事动作 duration_ms=0.0（W1 行尾真实耗时）；
    record_span 纯内存永不抛，payload 超限逐级丢防线兜底）。"""
    recorder.record_span(
        interface="supervisor_dispatch", name="调度海防研判graph",
        agent="supervisor", stage_no=1, trace_id=trace_id, duration_ms=0.0,
        input_summary=f"时间窗 {len(tids)} 目标",
        output_summary="周期激活 · 调度海防研判graph",
        request={"window_targets": list(tids), "trigger": "timer"},
        attributes={"thread_id": thread_id, "trigger": "timer"},
    )


async def ainvoke_maritime() -> dict:
    """执行一轮海防研判（全窗目标）。

    返回：
        {
          "matrix": {uuid: {...研判快照}},
          "card": dict | None,              # 每轮必推（智能体失败也有模板降级卡）
          "analysis_md": str | None,        # 海防智能体分析 markdown（降级为模板版）
          "elapsed": float,
          "thread_id": str,                 # 本轮 checkpointer thread（调试回看 state 用）
        }
    抛出：MaritimeNoDataError（窗口无目标）/ MaritimeTimeoutError / MaritimeUnknownError
    """
    # 判空目标 = 研判目标（共享构造滤友方与 <2 点）：全窗只剩友方时正确走
    # 无数据路径，不打无效研判轮
    tids = [t["uuid"] for t in research_targets_from_snap(await track_registry.snapshot())]
    if not tids:
        raise MaritimeNoDataError(f"时间窗 {settings.tracks_window_sec}s 内无任何目标航迹")

    started = time.monotonic()
    # 每轮唯一 thread_id（毫秒防同秒冲突）：图带 checkpointer 时可事后回看
    # 该轮完整 state（调试用）；无 checkpointer 时 config 无害。
    # 绝对禁止固定 thread——会从上次 checkpoint 恢复叠加旧 state
    # （merge_dicts reducer 累积旧目标）。
    # trace 上下文以 thread_id 为 trace_id（L1 全链路视图锚点）——图内
    # Send fanout 子 task 按 PEP 567 复制 context，算子 span 自动挂本轮。
    thread_id = "maritime-graph-" + now_bj_aware().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    # trace 合一：定时链路外层已是 supervisor-activation trace（activator
    # set）→ 沿用不覆盖，图内全部 span（Send fanout 子 task 按 PEP 567 复制
    # context）落同一 trace——L1 单链路层级视图（主控调度→海防研判→态势
    # 分析）、W1 pipeline 含第一层 activation span；手动/散 span 路径（无
    # 外层，如单测直调）仍以 thread_id 自建 trace（现状保留）。
    outer_trace = trace_context.current_trace()
    trace_id = outer_trace or thread_id
    token = None if outer_trace else trace_context.set_trace(thread_id)
    # 主控调度叙事 span（主控智能体第（2）子任务）打在图执行前——这正是
    # 「定时器激活 → 调度海防研判graph开工」的时刻；窗口无目标时上方
    # 已提前抛出，不会打到。
    _record_dispatch(tids, trace_id, thread_id)
    try:
        try:
            final = await asyncio.wait_for(
                (await get_maritime_app()).ainvoke(
                    {
                        "targets": [],
                        "intent_results": {},
                        "threat_results": {},
                        "matrix": {},
                        "synthesis": {},
                        "card_targets": [],
                        "agent_result": None,
                        "analysis_md": None,
                        "card": None,
                    },
                    config={"configurable": {"thread_id": thread_id}},
                ),
                timeout=settings.maritime_graph_timeout_sec,
            )
        except asyncio.TimeoutError as e:
            logger.warning("[maritime] 整图超时 %.0fs", settings.maritime_graph_timeout_sec)
            _record_round(
                trace_id=trace_id, thread_id=thread_id, ok=False,
                elapsed_sec=time.monotonic() - started,
                tid_count=len(tids), error=e,
            )
            raise MaritimeTimeoutError(
                f"海防研判超过 {settings.maritime_graph_timeout_sec:.0f}s 墙钟", cause=e
            ) from e
        except MaritimeError as e:
            _record_round(
                trace_id=trace_id, thread_id=thread_id, ok=False,
                elapsed_sec=time.monotonic() - started,
                tid_count=len(tids), error=e,
            )
            raise
        except Exception as e:
            logger.exception("[maritime] 图执行失败")
            _record_round(
                trace_id=trace_id, thread_id=thread_id, ok=False,
                elapsed_sec=time.monotonic() - started,
                tid_count=len(tids), error=e,
            )
            raise wrap_unknown(e) from e
    finally:
        if token is not None:
            trace_context.reset_trace(token)

    elapsed = time.monotonic() - started
    logger.info(
        "[maritime] done: targets=%d elapsed=%.1fs",
        len(final.get("targets") or []), elapsed,
    )
    _record_round(
        trace_id=trace_id, thread_id=thread_id, ok=True, elapsed_sec=elapsed,
        tid_count=len(tids), final=final,
    )
    return {
        "matrix": final.get("matrix") or {},
        "card": final.get("card"),
        "analysis_md": final.get("analysis_md"),
        "elapsed": elapsed,
        "thread_id": thread_id,
    }
