"""增量航迹 Redis 订阅者（lifespan 后台 task）。

无人兜底的后台消费者必须自带重连：
- 外层 while 断线重连：get_message 抛错 → sleep(1) 重建 pubsub 重订阅
- 60s 看门狗：无任何消息强制重建（防静默半开连接——TCP 没断但服务端已丢订阅）
- 多 worker 防重复：Redis SET NX tracks:subscriber_lock；拿不到锁的进程
  降级 passive（只入队不激活）。锁带 TTL + 周期续期，进程崩溃后其它
  worker 可在 TTL 后接管（dev 单 worker 无感，k8s 多 replica 保命）。
  锁操作全部 Lua 原子 acquire-or-keep：锁归我 → 续期；不归 → NX 抢。
  看门狗/异常重建不释放锁（仅任务真正退出释放），单实例重建后无缝保
  active，多实例无「释放→重抢」惊群窗口
- **锁维护在收包循环内周期执行**（_maintain_worker_lock，10s）：active 续期，
  锁易主立即降级 passive；passive 周期重试抢锁，持有者崩溃后最坏
  TTL(30s)+周期(10s) 内接管。不能只在订阅循环建立时判定一次——1Hz 业务
  持续有消息，看门狗永不触发、循环永不重建，passive 会永远 passive、
  易主的 active 会与新的 active 并存双跑（Windows 强杀 worker 锁释放
  不执行时必现，症状：研判链死、重启恢复）
- 每包：JSON 解析（坏包 WARN 丢弃）→ track_registry 入队 → maybe_activate
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from app.agent.tracks.schemas import TrackPoint
from app.agent.tracks.window import track_registry
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_WATCHDOG_SEC = 60.0          # 无消息看门狗：超时强制重建连接
_LOCK_KEY = "tracks:subscriber_lock"
_LOCK_TTL_SEC = 30            # worker 锁 TTL（崩溃后其它 worker 接管窗口）
_LOCK_REFRESH_SEC = 10.0      # 锁续期周期（< TTL/2）
_WORKER_ID = f"pid{os.getpid()}-{time.time():.0f}"

# acquire-or-keep：锁归本进程 → 原子续期返回 1；不归 → SET NX 抢（抢到返回 OK，失败返回 nil）。
# 必须整体 Lua 原子：拆成「GET 判归我 + SET 覆盖」两条命令时，中间锁恰好过期被
# 其它 worker 抢走会被盲目覆盖 → 双 active。
_ACQUIRE_OR_KEEP_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then redis.call('set', KEYS[1], ARGV[1], 'ex', ARGV[2]) return 1 end "
    "return redis.call('set', KEYS[1], ARGV[1], 'nx', 'ex', ARGV[2])"
)

# 释放锁：value 比对一致才删（Lua 原子，防 TTL 过期后误删他人的 key；与 voice.py _RELEASE_SEM_LUA 同款）
_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then return redis.call('del', KEYS[1]) else return 0 end"
)

# 激活后台任务集（防 GC；完成后自动移除）
_activation_tasks: set[asyncio.Task] = set()


async def _sleep(sec: float) -> None:
    """可取消的 sleep（CancelledError 让 lifespan 关闭流程接手）。"""
    try:
        await asyncio.sleep(sec)
    except asyncio.CancelledError:
        raise


async def _acquire_worker_lock() -> bool:
    """acquire-or-keep：锁归我 → 续期；不归 → NX 抢（全程原子）。"""
    try:
        ok = await str_redis_client.eval(
            _ACQUIRE_OR_KEEP_LUA, 1, _LOCK_KEY, _WORKER_ID, _LOCK_TTL_SEC
        )
        return bool(ok)
    except Exception:
        # Redis 拿锁失败不阻止本进程工作（订阅本身还要靠 Redis，真挂了订阅循环自己重连）
        logger.warning("[tracks-subscriber] worker 锁获取失败，按 active 运行", exc_info=True)
        return True


async def _maintain_worker_lock(active: bool) -> bool:
    """收包循环内周期锁维护（10s），返回最新 active 状态。

    - active + 锁仍归我 → 续期保活
    - active + 锁易主   → 立即降级 passive（防与新持有者双 active 双跑研判）
    - passive + 抢到锁 → 升级 active（持有者崩溃/退出的接管路径——不能只
      靠订阅循环重建，1Hz 持续消息下看门狗永不触发、循环永不重建）
    - Redis 异常        → 维持现状（抖动不误降级 active，订阅循环自会重连）
    """
    try:
        ok = await str_redis_client.eval(
            _ACQUIRE_OR_KEEP_LUA, 1, _LOCK_KEY, _WORKER_ID, _LOCK_TTL_SEC
        )
    except Exception:
        logger.warning(
            "[tracks-subscriber] worker 锁维护失败（维持 active=%s）", active, exc_info=True
        )
        return active
    if active and not ok:
        logger.warning("[tracks-subscriber] worker 锁已易主，降级 passive（只入队不激活）")
        return False
    if not active and ok:
        logger.info("[tracks-subscriber] 抢到 worker 锁，升级 active（恢复研判激活）")
        return True
    return active


async def _release_worker_lock() -> None:
    """退出时释放锁（Lua 原子比对删除——GET 后锁恰好过期被他人抢走时防误删）。"""
    try:
        await str_redis_client.eval(_RELEASE_LOCK_LUA, 1, _LOCK_KEY, _WORKER_ID)
    except Exception:
        pass


async def _handle_message(data, activate: bool) -> None:
    """单包处理：解析 → 入队 →（active 时）激活主控；坏包 WARN 丢弃不炸循环。"""
    if isinstance(data, bytes):
        # errors="replace" 的作用是：当字节序列无法按 UTF-8 正常解码时，不抛异常，而是用替换字符 �（U+FFFD）代替那些非法字节。
        data = data.decode("utf-8", errors="replace")
    try:
        raw = json.loads(data)
        if not isinstance(raw, list):
            raise ValueError("payload 非数组")
        points = [TrackPoint(**p) for p in raw]
    except Exception:
        logger.warning("[tracks-subscriber] 坏包丢弃：%r", str(data)[:200])
        return

    n = await track_registry.append_batch(points)
    if n and activate:
        from app.agent.tracks.activator import maybe_activate
        t = asyncio.create_task(maybe_activate(n))
        _activation_tasks.add(t)
        t.add_done_callback(_activation_tasks.discard)


async def _subscribe_loop() -> None:
    """一轮订阅生命周期：subscribe → 收包循环 →（异常/看门狗）返回由外层重建。"""
    active = await _acquire_worker_lock()
    if not active:
        logger.info("[tracks-subscriber] worker 锁被占，降级 passive（只入队不激活）")

    pubsub = str_redis_client.pubsub()
    await pubsub.subscribe(settings.tracks_channel)
    logger.info(
        "[tracks-subscriber] 已订阅 %s（mode=%s）",
        settings.tracks_channel, "active" if active else "passive",
    )
    # time.monotonic() 拿到的是单调时钟的当前读数，返回一个 float，单位是秒。
    last_msg_ts = time.monotonic()
    last_lock_maintain = time.monotonic()
    try:
        while True:
            # ignore_subscribe_messages=True 的作用是：忽略 Redis Pub/Sub 的订阅/取消订阅确认消息，只返回真正的业务消息。
            msg = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=1.0
            )
            now = time.monotonic()
            if msg and msg.get("type") == "message":
                last_msg_ts = now
                # passive 进程也入队（本地 Registry 同步态势），仅 active 激活主控
                await _handle_message(msg.get("data"), activate=active)
            # 看门狗：长静默强制重建（1Hz 业务下 60s 无消息 ≈ 连接已坏）
            if now - last_msg_ts > _WATCHDOG_SEC:
                logger.warning(
                    "[tracks-subscriber] %.0fs 无消息，看门狗重建连接", _WATCHDOG_SEC
                )
                return
            # 锁维护对 active 与 passive 一视同仁（升降级路径见 _maintain_worker_lock）
            if now - last_lock_maintain > _LOCK_REFRESH_SEC:
                active = await _maintain_worker_lock(active)
                last_lock_maintain = now
    finally:
        # 只关连接不释放锁：看门狗/异常重建后下一轮 acquire-or-keep 无缝续期保
        # active——若在此释放，sleep(1s) 重抢的窗口会被同相位重建的邻居插队，
        # 造成单实例也 active/passive 交替（本文件修过的 bug）。锁只在
        # run_tracks_subscriber 真正退出（CancelledError）时释放。
        try:
            await pubsub.unsubscribe(settings.tracks_channel)
            await pubsub.aclose()
        except Exception:
            pass


async def run_tracks_subscriber() -> None:
    """lifespan 后台 task 入口；永不正常返回（CancelledError 结束）。"""
    try:
        while True:
            try:
                await _subscribe_loop()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("[tracks-subscriber] 订阅异常，1s 后重连", exc_info=True)
            await _sleep(1.0)
    finally:
        # 唯一的锁释放点：进程关闭/任务取消（Lua 比对本进程 WORKER_ID，锁已易主则 no-op）
        await _release_worker_lock()
