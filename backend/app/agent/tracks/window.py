"""多目标航迹时间窗注册表（主控的「态势记忆」）。

职责：
- per-target deque[(epoch, point_dict)] 时间窗队列，TTL（tracks_window_sec）过时点自动淘汰
- 算子的 track_window 输入 / 激活事件摘要 / Gate 运动突变检测，统一从这里取快照
- asyncio.Lock 保护：publisher 端点（HTTP task）与 subscriber（后台 task）并发写入

淘汰策略：惰性清理——append_batch 与 snapshot 顺带淘汰过期点（无独立 GC 任务）；
另设每目标点数硬上限（1Hz × 300s 窗口 ≈ 300 点，防突发批量注入撑爆内存）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.agent.tracks.schemas import TrackPoint
from app.core.config import settings

logger = logging.getLogger(__name__)

# 北京时区（ts 缺时区偏移时的兜底解释）
_BJ_TZ = timezone(timedelta(hours=8))

# 这个函数把航迹点里的 ISO8601 时间字符串转换成 epoch 秒（Unix 时间戳，float）
def ts_to_epoch(ts: str) -> Optional[float]:
    """ISO8601 → epoch 秒；解析失败返回 None（调用方丢弃该点）。"""
    try:
        dt = datetime.fromisoformat(ts) # "2026-10-10T14:30:00+08:00" → datetime
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:               # 字符串没带时区 → 按北京时区(UTC+8)兜底
        dt = dt.replace(tzinfo=_BJ_TZ)
    return dt.timestamp()


class TrackWindowRegistry:
    def __init__(
        self,
        window_sec: Optional[int] = None,
        max_points_per_target: int = 600,
    ):
        # 当访问 self._windows[some_key] 且 some_key 不存在时，会自动执行 deque()，生成一个空队列，并把这个键和空队列插入字典。
        self._windows: dict[str, deque[tuple[float, dict]]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._window_sec = window_sec or settings.tracks_window_sec
        self._max_points = max_points_per_target

    async def append_batch(self, points: list[TrackPoint]) -> int:
        """批量入队，返回成功数（坏 ts 点 WARN 丢弃，不炸整批）。"""
        accepted = 0
        now = time.time()
        async with self._lock:
            for p in points:
                ts_f = ts_to_epoch(p.ts)
                if ts_f is None:
                    logger.warning("[tracks] 坏 ts 丢弃：target=%s ts=%r", p.target_id, p.ts)
                    continue
                self._windows[p.target_id].append((ts_f, p.model_dump()))
                accepted += 1
            self._evict_locked(now)
        return accepted

    def _evict_locked(self, now: float) -> None:
        """必须在持锁状态下调用。过期 + 超量淘汰，空窗口目标删除。"""
        cutoff = now - self._window_sec
        empty = []
        # dp是双端队列
        for tid, dq in self._windows.items():
            while dq and dq[0][0] < cutoff:
                dq.popleft()
            # 控制队列中点的数量
            while len(dq) > self._max_points:
                dq.popleft()
            # not dq 检测的是空容器
            if not dq:
                empty.append(tid)
        for tid in empty:
            # 把队列连同 key 一起从字典里清掉
            del self._windows[tid]

    async def snapshot(
        self, target_ids: Optional[list[str]] = None
    ) -> dict[str, list[dict]]:
        """快照 {target_id: [点 dict，时间升序]}；顺带淘汰过期点。"""
        async with self._lock:
            self._evict_locked(time.time())
            if target_ids is None:
                return {tid: [pt for _, pt in dq] for tid, dq in self._windows.items()}
            return {
                tid: [pt for _, pt in self._windows[tid]]
                for tid in target_ids
                if tid in self._windows and self._windows[tid]
            }

    async def target_ids(self) -> list[str]:
        async with self._lock:
            return list(self._windows.keys())

    async def latest(self, target_id: str) -> Optional[dict]:
        """单目标最新点（激活事件消息摘要用）。"""
        async with self._lock:
            dq = self._windows.get(target_id)
            return dq[-1][1] if dq else None

    async def clear(self) -> None:
        async with self._lock:
            self._windows.clear()


# 模块级单例：subscriber（写入）/ @tool 与 maritime 子图（读取）共享
track_registry = TrackWindowRegistry()
