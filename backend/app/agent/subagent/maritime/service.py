"""maritime 图对外服务入口：墙钟超时 + 异常翻译 + 研判矩阵组装。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from app.agent.subagent.maritime.graph import maritime_app
from app.agent.subagent.maritime.exceptions import (
    MaritimeError,
    MaritimeNoDataError,
    MaritimeTimeoutError,
    wrap_unknown,
)
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)


async def ainvoke_maritime() -> dict:
    """执行一轮海防研判（全窗目标）。

    返回：
        {
          "matrix": {target_id: {...研判快照}},
          "gate_passed": bool, "priority": str, "gate_reason": str,
          "card": dict | None,          # gate skip 时为 None
          "analysis_md": str | None,    # 海防智能体分析 markdown（降级为模板版）
          "elapsed": float,
        }
    抛出：MaritimeNoDataError（窗口无目标）/ MaritimeTimeoutError / MaritimeUnknownError
    """
    tids = await track_registry.target_ids()
    if not tids:
        raise MaritimeNoDataError(f"时间窗 {settings.tracks_window_sec}s 内无任何目标航迹")

    started = time.monotonic()
    try:
        final = await asyncio.wait_for(
            maritime_app.ainvoke(
                {
                    "targets": [],
                    "intent_results": {},
                    "threat_results": {},
                    "matrix": {},
                    "gate_passed": False,
                    "priority": "",
                    "gate_reason": "",
                    "synthesis": {},
                    "card_targets": [],
                    "agent_result": None,
                    "analysis_md": None,
                    "card": None,
                }
            ),
            timeout=settings.maritime_graph_timeout_sec,
        )
    except asyncio.TimeoutError as e:
        logger.warning("[maritime] 整图超时 %.0fs", settings.maritime_graph_timeout_sec)
        raise MaritimeTimeoutError(
            f"海防研判超过 {settings.maritime_graph_timeout_sec:.0f}s 墙钟", cause=e
        ) from e
    except MaritimeError:
        raise
    except Exception as e:
        logger.exception("[maritime] 图执行失败")
        raise wrap_unknown(e) from e

    elapsed = time.monotonic() - started
    logger.info(
        "[maritime] done: targets=%d gate=%s priority=%s elapsed=%.1fs",
        len(final.get("targets") or []), final.get("gate_passed"),
        final.get("priority") or "skip", elapsed,
    )
    return {
        "matrix": final.get("matrix") or {},
        "gate_passed": final.get("gate_passed", False),
        "priority": final.get("priority", ""),
        "gate_reason": final.get("gate_reason", ""),
        "card": final.get("card"),
        "analysis_md": final.get("analysis_md"),
        "elapsed": elapsed,
    }
