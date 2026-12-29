"""剧本发布器：1Hz 构造仿真航迹并经 Redis 发布（指控平台侧角色）。

铁律：必须走 ``str_redis_client.publish``——真实 subscriber 收包才会刷
activator 近端活跃闸；严禁直调 ``track_registry.append_batch``（不刷 ts，
研判定时器永远跳拍，研判链死）。本地 ``state.apply_tracks`` 仅作前端
航迹快照，与研判链无关。

异常语义：单拍构造/发布失败 WARN 跳过并推进拍号（不退环、不终止剧本）；
到达 ``SCRIPT_MAX_TICKS`` 安全阀或被置停时自然退出并自动置停标志。
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.core.config import settings
from app.db.redis.clients import str_redis_client
from app.simulation.script import SCRIPT_MAX_TICKS, TICK_INTERVAL_SEC, build_tick_payload
from app.simulation.state import simulation_state

logger = logging.getLogger(__name__)

# 剧本任务注册表（防 GC；lifespan 关停时统一 cancel）
_PUBLISHER_TASKS: set[asyncio.Task] = set()


def _on_publisher_done(task: asyncio.Task) -> None:
    _PUBLISHER_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[simulation-publisher] task crashed", exc_info=task.exception())


def start_publisher() -> None:
    """置位运行标志并拉起剧本任务（router /script/start 调用，幂等由调用方判定）。"""
    state = simulation_state
    state.start_script()
    task = asyncio.create_task(run_script_publisher(), name="simulation-publisher")
    _PUBLISHER_TASKS.add(task)
    task.add_done_callback(_on_publisher_done)


async def cancel_publisher() -> None:
    """lifespan 关停用：cancel 所有在跑剧本任务并等待退出（置停由任务 finally 兜底）。"""
    tasks = list(_PUBLISHER_TASKS)
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.warning("[simulation-publisher] cancel await error", exc_info=True)
    _PUBLISHER_TASKS.clear()



async def run_script_publisher() -> None:
    """剧本推流主循环（router /script/start 以 create_task 拉起）。"""
    state = simulation_state
    logger.info("[simulation-publisher] 剧本启动")
    try:
        while state.running and state.tick < SCRIPT_MAX_TICKS:
            tick = state.tick
            try:
                payload = build_tick_payload(tick, int(time.time()))
                await str_redis_client.publish(
                    settings.tracks_channel, payload.model_dump_json()
                )
                state.apply_tracks(payload.targets)
                state.tick = tick + 1
            except Exception:
                # 单拍失败跳过（推进拍号防同拍死循环）；剧本继续
                state.tick = tick + 1
                logger.warning(
                    "[simulation-publisher] 第 %d 拍发布失败，跳过", tick, exc_info=True
                )
            await asyncio.sleep(TICK_INTERVAL_SEC)
    finally:
        state.stop_script()
        logger.info("[simulation-publisher] 剧本结束，tick=%d", state.tick)
