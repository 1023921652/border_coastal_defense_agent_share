"""仿真状态（进程内存单例）：环形事件缓冲 + 航迹快照 + 方案字典，供 HTTP 轮询读取。

数据来源：publisher 写 tracks 快照与剧本节拍；card/coa-result 推送端点
写归一化帧（card / coa_result）。并发模型：所有方法同事件循环单线程执行，
多步变更内部无 await 不会被交叉；append_frame 加锁是防御性约定（未来引入
await 点时语义不漂移）。

多 worker 部署下本状态不跨进程——依赖项目「单 pod 单 uvicorn worker」
拓扑（见 backend/CLAUDE.md 部署节）；多 worker 时轮询需粘滞同一 worker。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque

from app.agent.tracks.schemas import UpstreamTargetIncrement

EVENT_BUFFER_MAX = 500   # 归一化帧环形缓冲上限（events 增量窗口）
COA_KEEP = 50            # coa_by_sid 最多保留的态势数（保最近）
REPORT_KEEP = 50         # report_by_sid 最多保留的态势数（保最近）

# 快照单次返回 events 上限（HTTP 轮询单拍体积防线）
SNAPSHOT_LIMIT_DEFAULT = 100
SNAPSHOT_LIMIT_MAX = 200


class SimulationState:
    """仿真状态单例；字段即 /api/v3/simulation/state 响应的数据层。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.seq: int = 0                     # 帧序号，单调递增（环形淘汰后不回绕）
        self.events: deque[dict] = deque(maxlen=EVENT_BUFFER_MAX)  # {seq, frame}
        self.tracks: dict[str, dict] = {}     # target_id → 最新航迹扁平 dict
        self.latest_card: dict | None = None  # 最近一张态势卡片（单卡槽语义）
        self.coa_by_sid: dict[str, dict] = {} # situation_id → 最新 coa_result 帧
        self.report_by_sid: dict[str, dict] = {} # situation_id → 最新 report_result 帧
        self.running: bool = False
        self.tick: int = 0
        self.started_at: int | None = None    # 剧本启动 epoch 秒

    # --- 帧入列（card/coa-result 推送端点调用） ---

    async def append_frame(self, frame: dict) -> int:
        """归一化帧入环形缓冲并分流：card 刷单卡槽、coa_result 写方案字典、
        report_result 写简报字典。

        :return: 本帧 seq（推送端点回给推送方对账 events 游标）。
        """
        async with self._lock:
            self.seq += 1
            self.events.append({"seq": self.seq, "frame": frame})
            ftype = frame.get("type")
            if ftype == "card":
                self.latest_card = frame.get("data") or None
            elif ftype == "coa_result":
                sid = str(frame.get("situation_id") or "")
                if sid:
                    self.coa_by_sid[sid] = frame
                    if len(self.coa_by_sid) > COA_KEEP:
                        # dict 保插入序，弹出最旧（同 sid 重写不挪位）
                        self.coa_by_sid.pop(next(iter(self.coa_by_sid)))
            elif ftype == "report_result":
                sid = str(frame.get("situation_id") or "")
                if sid:
                    self.report_by_sid[sid] = frame
                    if len(self.report_by_sid) > REPORT_KEEP:
                        self.report_by_sid.pop(next(iter(self.report_by_sid)))
            return self.seq

    # --- 航迹快照（publisher 调用） ---

    def apply_tracks(self, targets: list[UpstreamTargetIncrement]) -> None:
        """以最新一拍覆盖各目标航迹快照（扁平化，供前端地图直接消费）。"""
        for t in targets:
            d = t.model_dump()
            self.tracks[d["target_id"]] = {
                "target_id": d["target_id"],
                "name": d["name"],
                "type": d["type"],
                "iff": d["iff"],
                "rcs": d["rcs"],
                "x": d["position"]["x"],
                "y": d["position"]["y"],
                "lon": d["position"]["lon"],
                "lat": d["position"]["lat"],
                "speed": d["motion"]["speed"],
                "heading": d["motion"]["heading"],
                "timestamp": d["timestamp"],
            }

    # --- 剧本节拍（router/publisher 调用） ---

    def start_script(self) -> None:
        """启动/重启剧本：重置拍号与启动时间（历史 events/cards/coa 保留）。"""
        self.running = True
        self.tick = 0
        self.started_at = int(time.time())

    def stop_script(self) -> None:
        self.running = False

    # --- 快照（HTTP 轮询读取） ---

    def snapshot(self, since: int = -1, limit: int = SNAPSHOT_LIMIT_DEFAULT) -> dict:
        """全量状态 + events 增量窗口。

        :param since: 客户端已消费到的 seq（-1 表示首次，取最近 limit 条）。
        :param limit: events 单次上限，钳位 [1, SNAPSHOT_LIMIT_MAX]。
        :return: ``next_cursor`` 为本次窗口末尾 seq；``truncated`` 表示
            since 落后于环形缓冲头（有帧被淘汰，客户端须全量重建）。
        """
        limit = max(1, min(limit, SNAPSHOT_LIMIT_MAX))
        if since < 0:
            window = list(self.events)[-limit:]
        else:
            window = [e for e in self.events if e["seq"] > since][-limit:]
        next_cursor = window[-1]["seq"] if window else max(since, 0)
        truncated = bool(
            since >= 0
            and self.events
            and since < self.events[0]["seq"] - 1
        )
        return {
            "running": self.running,
            "tick": self.tick,
            "started_at": self.started_at,
            "tracks": list(self.tracks.values()),
            "latest_card": self.latest_card,
            "coa_by_sid": dict(self.coa_by_sid),
            "report_by_sid": dict(self.report_by_sid),
            "events": window,
            "next_cursor": next_cursor,
            "truncated": truncated,
        }

    def reset_for_test(self) -> None:
        """测试专用：整态归零（生产路径不调用）。"""
        self.seq = 0
        self.events.clear()
        self.tracks.clear()
        self.latest_card = None
        self.coa_by_sid.clear()
        self.report_by_sid.clear()
        self.running = False
        self.tick = 0
        self.started_at = None


simulation_state = SimulationState()
