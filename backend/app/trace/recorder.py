"""span 记录器：热路径纯内存 append + 后台事件驱动实时 flush（唯一写入口）。

设计（工业级约束：绝不阻塞研判/方案/简报主链路）：
- ``record_span`` 在热路径（每轮研判 2N+1 次算子调用 + c2 推拉）同步执行
  ——纯内存 ``deque.append`` + ``Event.set`` 零 IO 零 await，单事件循环
  线程内原子；整体 try/except 兜底**永不抛**（trace 故障不能影响业务语义）；
- request/response 存 dict 引用不深拷（调用方对返回值只读，范式同旧
  operator_audit）；JSON 序列化与截断防护推迟到 flush 时（后台不占热路径）；
- flusher 事件驱动实时化：span 到达即唤醒（去抖窗 ``trace_flush_debounce_sec``
  合并同窗并行 span 为一批），兜底周期 ``trace_flush_interval_sec`` 防事件
  丢失——W1 透视屏逐任务点亮的可见延迟 ≈ 去抖 0.2s + 缓存 1s + 轮询 1s；
  批量 INSERT 一次多行 VALUES 比逐条 fire-and-forget 少连接往返；失败整批
  回 buffer 头重试，上限后丢弃 WARN；关闭期 ``trace_shutdown_flush`` 保证
  尾部数据（flusher 已 cancel 无并发竞争，范式同 token_usage）；
- GC 按 ts 滚动清理（DELETE LIMIT 分批防长事务锁表）内嵌 flusher 周期
  执行，省一个后台任务；
- buffer 满（deque maxlen=2000）挤掉最旧并计数 WARN（防刷屏：每 100 次
  汇总一条）——MySQL 长时间不可达时丢最旧数据，主链路全程无感知。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any, Optional

from app.core.config import settings
from app.core.time import now_bj_naive
from app.trace import context as trace_context

logger = logging.getLogger(__name__)

_BUFFER: deque[dict] = deque(maxlen=2000)
_DROP_COUNT = 0          # buffer 挤旧累计（每 100 次汇总 WARN 一条）
_DROP_WARNED = 0

# span 到达唤醒 flusher（去抖后落库）。Python 3.10+ Event 不绑构造时 loop，
# set() 纯标志位——record_span 同步热路径调用安全（无 running loop 语境亦可）。
_WAKE = asyncio.Event()

_SUMMARY_MAX = 384
_ERROR_MAX = 600


def _truncate(text: Any, limit: int) -> Optional[str]:
    """None 安全的字符串截断（超长 span 名/摘要入库防 VARCHAR 溢出）。"""
    if text is None:
        return None
    s = str(text)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def record_span(
    *,
    interface: str,
    name: str,
    agent: str,
    stage_no: int,
    target_id: Optional[str] = None,
    task_id: Optional[str] = None,
    ok: bool = True,
    duration_ms: Optional[float] = None,
    input_summary: Optional[str] = None,
    output_summary: Optional[str] = None,
    request: Optional[dict] = None,
    response: Optional[dict] = None,
    error: Optional[str] = None,
    attributes: Optional[dict] = None,
    flat: Optional[dict] = None,
    trace_id: Optional[str] = None,
) -> None:
    """记一条 span。纯内存永不抛；trace_id 显式参数优先，否则自动取当前
    上下文（无则散 span——链路异常路径记录时 contextvar 可能已退出 scope）。

    flat：对话面 span 平铺通道——SystemMessage/HumanMessage/ToolMessage/
    AIMessage 等消息键与元属性（trigger/thread_id）同层直入 payload 顶层
    （前端详情摊平渲染下即用户所见的顶层键）。与 request/response/
    attributes 互斥（调用方语义二选一）；同传时 flat 优先、其余忽略。
    """
    global _DROP_COUNT, _DROP_WARNED
    try:
        if not settings.trace_enabled:
            return
        had_payload = (
            flat is not None
            or request is not None
            or response is not None
            or attributes is not None
        )
        span = {
            "trace_id": trace_id or trace_context.current_trace(),
            "stage_no": stage_no,
            "agent": agent,
            "interface": _truncate(interface, 48),
            "name": _truncate(name, 96) or interface,
            "target_id": _truncate(target_id, 32) if target_id else None,
            "task_id": _truncate(task_id, 16) if task_id else None,
            "ok": bool(ok),
            "duration_ms": round(duration_ms) if duration_ms is not None else None,
            "input_summary": _truncate(input_summary, _SUMMARY_MAX),
            "output_summary": _truncate(output_summary, _SUMMARY_MAX),
            "error_text": _truncate(error, _ERROR_MAX),
            # 序列化推迟到 flush（后台）；调用方约定对 request/response/flat 只读
            "request": request,
            "response": response,
            "attributes": attributes,
            "flat": flat,
            "had_payload": had_payload,
            "ts": now_bj_naive(),
        }
        was_full = len(_BUFFER) == _BUFFER.maxlen
        _BUFFER.append(span)  # 满时 deque 自动挤掉最旧
        _WAKE.set()  # 唤醒 flusher 去抖落库（实时化：span 完成 → ≤去抖窗+缓存+轮询 可见）
        if was_full:
            _DROP_COUNT += 1
            if _DROP_COUNT - _DROP_WARNED >= 100:
                logger.warning(
                    "[trace] buffer 近满（累计挤旧 %d 条）——MySQL 写入落后或不可达",
                    _DROP_COUNT,
                )
                _DROP_WARNED = _DROP_COUNT
    except Exception:  # noqa: BLE001 —— 埋点永不抛，防拖垮主链路
        logger.warning("[trace] record_span 异常（吞）", exc_info=True)
        return None


def _build_payload(span: dict) -> Optional[dict]:
    """flush 时组装 payload_json（含截断防护：超限逐级丢 attributes → response）。

    flat 通道优先：对话面 span（消息键平铺）浅拷起底——降载 pop 不污染
    调用方原 dict（span 存引用范式）；flat 无 attributes/response 可丢，
    极端超限直接落截断标记（对话面合计 <100KB，1MB 上限远够）。
    """
    keys = ("request", "response", "attributes", "flat")
    if not any(span.get(k) is not None for k in keys):
        return None
    max_bytes = settings.trace_span_json_max_bytes
    if span.get("flat") is not None:
        payload = dict(span["flat"])
    else:
        payload = {k: span[k] for k in keys[:-1] if span.get(k) is not None}
    if span.get("error_text"):
        payload["error"] = span["error_text"]
    # 逐级降载：全量 → 丢 attributes → 丢 response → 只留 request 截断标记
    for drop_key in (None, "attributes", "response"):
        if drop_key is not None:
            payload.pop(drop_key, None)
        try:
            encoded = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            # 不可 JSON 化对象（default=str 兜底后仍失败极罕见）→ 字符串化整体
            payload = {"raw": str(payload)[:4096], "truncated": True}
            return payload
        if len(encoded.encode("utf-8")) <= max_bytes:
            if drop_key is not None:
                payload["truncated"] = True
            return payload
    payload = {"truncated": True, "size_exceeded": True}
    return payload


def _take_batch(limit: int = 500) -> list[dict]:
    """从 buffer 头取一批待写 span（组装 payload / 剥离临时键）。

    _push_back 回滚的行已是 DB 形态（payload_json 已组装、原始键已剥除）
    ——沿用现值不重组（重组会因键缺失返 None 丢 payload）。
    """
    batch: list[dict] = []
    while _BUFFER and len(batch) < limit:
        span = _BUFFER.popleft()
        payload = span["payload_json"] if "payload_json" in span else _build_payload(span)
        row = {
            "trace_id": span["trace_id"],
            "stage_no": span["stage_no"],
            "agent": span["agent"],
            "interface": span["interface"],
            "name": span["name"],
            "target_id": span["target_id"],
            "task_id": span["task_id"],
            "ok": span["ok"],
            "duration_ms": span["duration_ms"],
            "input_summary": span["input_summary"],
            "output_summary": span["output_summary"],
            "error_text": span["error_text"],
            "payload_json": payload,
            "ts": span["ts"],
            "enterprise_id": settings.tracks_system_tenant_id,
        }
        batch.append(row)
    return batch


def _push_back(batch: list[dict]) -> None:
    """写库失败整批回 buffer 头（保序，下轮重试）。"""
    for row in reversed(batch):
        # 还原为 buffer 内部形态（payload 已组装也无妨——重试时不再重复组装）
        _BUFFER.appendleft(row)


async def _flush_once() -> int:
    """取一批写库；失败回滚 buffer 头并抛由 caller 决策重试节奏。返回写入条数。"""
    from app.trace import repository

    batch = _take_batch()
    if not batch:
        return 0
    try:
        await repository.abatch_insert(batch)
    except Exception:
        _push_back(batch)
        raise
    return len(batch)


async def _gc_once() -> int:
    """按保留天数清理过期 span（LIMIT 分批循环防长事务锁表）。返删除条数。"""
    from app.trace import repository

    days = settings.trace_retention_days
    if days <= 0:
        return 0
    total = 0
    while True:
        deleted = await repository.adelete_expired(days, limit=5000)
        total += deleted
        if deleted < 5000:
            break
    return total


_last_gc_ts = 0.0


async def trace_flush_loop() -> None:
    """lifespan 后台任务：span 到达事件唤醒即时 flush（去抖合并）+ 周期
    兜底 + GC；永不抛（异常续跑）。

    竞态说明（单事件循环顺序化，唤醒不丢失）：``set()`` 先于 wait_for
    超时判定 → 正常返回走 flush；wait_for 超时返回到 ``_WAKE.clear()``
    之间无 await（同步执行无插入点）→ set 只能在 clear 后发生 → 下轮
    立即唤醒。``except TimeoutError`` 只吞兜底超时，CancelledError 由
    wait_for 穿透（lifespan 关闭取消不受影响）。
    """
    global _last_gc_ts
    _last_gc_ts = time.monotonic()
    while True:
        try:
            await asyncio.wait_for(
                _WAKE.wait(), timeout=settings.trace_flush_interval_sec
            )
        except asyncio.TimeoutError:
            pass  # 兜底节拍到（无新 span 也走一轮 flush+GC，防事件丢失双保险）
        _WAKE.clear()
        # 去抖：短窗内并行完成的 span 合并一批（防逐条 INSERT 写放大）
        await asyncio.sleep(settings.trace_flush_debounce_sec)
        try:
            await _flush_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— flusher 故障不退出循环
            logger.warning("[trace] 批量写库失败，下轮重试", exc_info=True)
        now = time.monotonic()
        if now - _last_gc_ts >= settings.trace_gc_interval_sec:
            _last_gc_ts = now
            try:
                deleted = await _gc_once()
                if deleted:
                    logger.info("[trace] GC 清理过期 span %d 条", deleted)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.warning("[trace] GC 失败（下周期重试）", exc_info=True)


async def trace_shutdown_flush() -> None:
    """关闭期最终 flush（flusher 已 cancel，无并发竞争）。失败仅 WARN。"""
    try:
        while _BUFFER:
            written = await _flush_once()
            if written == 0:
                break
        logger.info("[trace] shutdown flush 完成")
    except Exception:  # noqa: BLE001
        logger.warning("[trace] shutdown flush 失败（尾部 span 丢弃）", exc_info=True)


def reset_for_test() -> None:
    """测试专用：buffer/唤醒态整态归零（生产路径不调用）。"""
    global _DROP_COUNT, _DROP_WARNED
    _BUFFER.clear()
    _WAKE.clear()
    _DROP_COUNT = 0
    _DROP_WARNED = 0
