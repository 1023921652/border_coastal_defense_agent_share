"""增量航迹 Redis 订阅者（lifespan 后台 task）——纯入队，零研判职责。

无人兜底的后台消费者必须自带重连：
- 外层 while 断线重连：get_message 抛错 → sleep(1) 重建 pubsub 重订阅
- 60s 看门狗：长静默先 pubsub.ping() 探活——pong=连接健康（上游停推，
  重置计时继续等，不空转重建）；ping 超时/异常才重建（防静默半开连接
  ——TCP 没断但服务端已丢订阅）
- 每包：JSON 解析（坏包 WARN 丢弃）→ track_registry 入队

worker 锁与研判激活已迁 activator.py（定时器驱动）：本文件不再判定
active/passive，所有进程都入队本地 Registry（多 worker 下各自持有完整
态势窗，研判由 activator 的锁持有者独跑）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from app.agent.tracks.schemas import UpstreamEventStream
from app.agent.tracks.window import track_registry
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_WATCHDOG_SEC = 60.0          # 无消息看门狗：超时先探活，真坏才重建
_PING_TIMEOUT_SEC = 3.0       # 探活超时：超过视为连接已坏


async def _connection_alive(pubsub) -> bool:
    """pubsub 连接探活（订阅连接上直接发 PING 合法）。

    只要 pong 不抛即视为健康；wait_for 取消造成的解析器残态无碍——
    本函数返回 False 后调用方必然走重建路径，旧 pubsub 整体丢弃。
    """
    try:
        await asyncio.wait_for(pubsub.ping(), timeout=_PING_TIMEOUT_SEC)
    except Exception:
        return False
    return True


async def _sleep(sec: float) -> None:
    """可取消的 sleep（CancelledError 让 lifespan 关闭流程接手）。"""
    try:
        await asyncio.sleep(sec)
    except asyncio.CancelledError:
        raise


async def _handle_message(data) -> None:
    """单包处理：解析 → 入队；坏包 WARN 丢弃不炸循环。

    UpstreamEventStream 嵌套校验（targets 逐点，camelCase/extra=forbid），
    任一点坏整包丢弃——保持既有粒度：半包入队会造成时间窗点列残缺。

    友方目标（iff=friendly）不参与研判链（意图/威胁/态势/方案），
    入窗前整点丢弃——上游契约仍接受 friendly（producer 无需改造），
    仅态势记忆不收。
    """
    if isinstance(data, bytes):
        # errors="replace" 的作用是：当字节序列无法按 UTF-8 正常解码时，不抛异常，而是用替换字符 �（U+FFFD）代替那些非法字节。
        data = data.decode("utf-8", errors="replace")
    try:
        stream = UpstreamEventStream.model_validate_json(data)
    except Exception:
        logger.warning("[tracks-subscriber] 坏包丢弃：%r", str(data)[:200])
        return

    # 友方目标入窗前整点丢弃（1Hz 持续含友方，丢弃数打 DEBUG 防 INFO 刷屏）
    targets = [t for t in stream.targets if t.iff != "friendly"]
    dropped = len(stream.targets) - len(targets)
    if dropped:
        logger.debug("[tracks-subscriber] 丢弃 %d 个友方目标（不参与研判链）", dropped)

    await track_registry.append_batch(targets)

    # 刷新近端推送时间戳：供 activator 第③闸近端活跃判定（入队成功才刷，
    # 坏包丢弃路径不触发；passive 进程也刷——升级 active 时本地 ts 是真实值。
    # 延迟 import 防包内顶层互相引用）
    from app.agent.tracks.activator import mark_push_received

    mark_push_received()


async def _subscribe_loop() -> None:
    """一轮订阅生命周期：subscribe → 收包循环 →（异常/看门狗）返回由外层重建。"""
    pubsub = str_redis_client.pubsub()
    await pubsub.subscribe(settings.tracks_channel)
    logger.info("[tracks-subscriber] 已订阅 %s", settings.tracks_channel)
    # time.monotonic() 拿到的是单调时钟的当前读数，返回一个 float，单位是秒。
    last_msg_ts = time.monotonic()
    try:
        while True:
            # ignore_subscribe_messages=True 的作用是：忽略 Redis Pub/Sub 的订阅/取消订阅确认消息，只返回真正的业务消息。
            msg = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=1.0
            )
            now = time.monotonic()
            if msg and msg.get("type") == "message":
                last_msg_ts = now
                await _handle_message(msg.get("data"))
            # 看门狗：长静默先探活再裁决（1Hz 业务下 60s 无消息要么上游停推
            # 要么连接已坏——ping 区分两者，健康就不空转重建）
            if now - last_msg_ts > _WATCHDOG_SEC:
                if await _connection_alive(pubsub):
                    logger.debug(
                        "[tracks-subscriber] %.0fs 无消息但 ping 通（上游停推），继续等待",
                        _WATCHDOG_SEC,
                    )
                    last_msg_ts = now
                    continue
                logger.warning(
                    "[tracks-subscriber] %.0fs 无消息且 ping 失败，看门狗重建连接",
                    _WATCHDOG_SEC,
                )
                return
    finally:
        try:
            await pubsub.unsubscribe(settings.tracks_channel)
            await pubsub.aclose()
        except Exception:
            pass


async def run_tracks_subscriber() -> None:
    """lifespan 后台 task 入口；永不正常返回（CancelledError 结束）。"""
    while True:
        try:
            await _subscribe_loop()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("[tracks-subscriber] 订阅异常，1s 后重连", exc_info=True)
        await _sleep(1.0)
