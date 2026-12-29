# recorder flusher 事件驱动实时化单测（mock abatch_insert 零真 DB）：
# span 到达 Event 唤醒即时落库 / 去抖窗合并同批并行 span / 无 span 兜底
# 周期空批不触 DB / 写库失败整批回滚保序重试。加速参数：debounce=0.05s、
# 兜底 interval 按用例拉长或缩短以区分「事件唤醒」与「兜底节拍」路径。
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.trace import recorder
from app.trace import repository as trace_repository

pytestmark = pytest.mark.no_db_reset


def _span(seq: int) -> None:
    recorder.record_span(
        interface=f"op-{seq}", name=f"op-{seq}", agent="operator", stage_no=2,
    )


async def _run_flusher():
    """启动 flusher 后台任务并让出控制权至其进入等待点。"""
    task = asyncio.create_task(recorder.trace_flush_loop())
    await asyncio.sleep(0.02)
    return task


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    recorder.reset_for_test()


async def test_record_wakes_flush(monkeypatch):
    """事件唤醒：record_span 后去抖窗+ε 内落库——不等兜底周期（interval
    拉长 5s 证明是 Event 驱动而非周期命中）。"""
    monkeypatch.setattr(settings, "trace_flush_debounce_sec", 0.05)
    monkeypatch.setattr(settings, "trace_flush_interval_sec", 5.0)
    insert = AsyncMock(return_value=None)
    monkeypatch.setattr(trace_repository, "abatch_insert", insert)
    recorder.reset_for_test()
    task = await _run_flusher()
    try:
        _span(1)
        await asyncio.sleep(0.25)
        assert insert.call_count == 1
        batch = insert.call_args[0][0]
        assert len(batch) == 1 and batch[0]["interface"] == "op-1"
    finally:
        await _stop(task)


async def test_debounce_batches_parallel_spans(monkeypatch):
    """去抖合并：同窗内并行完成的 3 条 span 合并一批单次 INSERT。"""
    monkeypatch.setattr(settings, "trace_flush_debounce_sec", 0.15)
    monkeypatch.setattr(settings, "trace_flush_interval_sec", 5.0)
    insert = AsyncMock(return_value=None)
    monkeypatch.setattr(trace_repository, "abatch_insert", insert)
    recorder.reset_for_test()
    task = await _run_flusher()
    try:
        _span(1)
        _span(2)
        _span(3)
        await asyncio.sleep(0.45)
        assert insert.call_count == 1
        assert [r["interface"] for r in insert.call_args[0][0]] == [
            "op-1", "op-2", "op-3",
        ]
    finally:
        await _stop(task)


async def test_idle_cycle_no_db_call(monkeypatch):
    """兜底空转：无 span 时兜底周期（interval 缩短 0.1s）空批早退，
    不触发任何 DB 调用。"""
    monkeypatch.setattr(settings, "trace_flush_debounce_sec", 0.01)
    monkeypatch.setattr(settings, "trace_flush_interval_sec", 0.1)
    insert = AsyncMock(return_value=None)
    monkeypatch.setattr(trace_repository, "abatch_insert", insert)
    recorder.reset_for_test()
    task = await _run_flusher()
    try:
        await asyncio.sleep(0.5)  # ~4 轮兜底节拍
        assert insert.call_count == 0
    finally:
        await _stop(task)


async def test_flush_failure_rolls_back_and_retries(monkeypatch):
    """失败回滚重试：首批写库抛异常 → 整批回滚 buffer 头保序；新 span
    再唤醒 → 重试批次含回滚行 + 新行（顺序不乱）。"""
    monkeypatch.setattr(settings, "trace_flush_debounce_sec", 0.05)
    monkeypatch.setattr(settings, "trace_flush_interval_sec", 5.0)
    insert = AsyncMock(side_effect=[RuntimeError("db down"), None])
    monkeypatch.setattr(trace_repository, "abatch_insert", insert)
    recorder.reset_for_test()
    task = await _run_flusher()
    try:
        _span(1)
        _span(2)
        await asyncio.sleep(0.25)
        assert insert.call_count == 1  # 首批失败
        assert len(recorder._BUFFER) == 2  # 整批回滚未丢
        _span(3)  # 重新唤醒
        await asyncio.sleep(0.25)
        assert insert.call_count == 2  # 重试成功
        assert [r["interface"] for r in insert.call_args[0][0]] == [
            "op-1", "op-2", "op-3",
        ]
        assert len(recorder._BUFFER) == 0
    finally:
        await _stop(task)
