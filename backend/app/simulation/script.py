"""指控平台仿真剧本（Python 纯函数重实现）。

三目标 1Hz 推演，几何约定与真实契约一致（表1-1~1-4）：
- 原点指挥所 (121.62, 31.20)，x 东 y 北 km，heading 北 0° 顺时针；
- 位置按拍积分：第 t 拍上报位置 = 起点 + Σ(第 k 拍速度步进, k=0..t-1)，
  故 tick=0 即起点；上报的 heading/speed/iff/rcs 是第 t 拍当前状态。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from app.agent.tracks.schemas import (
    MotionState,
    Position2D,
    UpstreamEventStream,
    UpstreamTargetIncrement,
)

# === 剧本常量（纯代码常量，按约定不进 Settings） ===
ORIGIN_LON = 121.62
ORIGIN_LAT = 31.2
M_PER_DEG = 111320.0                     # 每纬度对应的米数
COS_LAT = math.cos(math.radians(31.2))   # 经度方向纬圈修正
KN_MS = 0.5144                           # 节 → 米/秒
TICK_INTERVAL_SEC = 1.0
SCRIPT_MAX_TICKS = 300                   # 安全阀：5 分钟自动停，防剧本永跑


@dataclass(frozen=True)
class _TargetSpec:
    """单目标剧本定义：起点 + 逐拍状态函数 (heading°, speed_kn, iff, rcs)。"""

    target_id: str
    name: str
    type: str
    start_x: float
    start_y: float
    state_at: Callable[[int], tuple[float, float, str, float]]


def _t09_state(tick: int) -> tuple[float, float, str, float]:
    """T-09 海巡巡逻艇：8kn 匀速绕圈，航向每拍 +4°。"""
    return float((tick * 4) % 360), 8.0, "friendly", 5.5


def _t17_state(tick: int) -> tuple[float, float, str, float]:
    """T-17 不明导弹快艇：t<40 12kn/unknown 巡航；t≥40 加速 40kn 并切 hostile，恒 300°。"""
    if tick < 40:
        return 300.0, 12.0, "unknown", 0.4
    return 300.0, 40.0, "hostile", 0.4


def _t21_state(tick: int) -> tuple[float, float, str, float]:
    """T-21 近海渔船：5kn 缓行，航向每拍 +6°；t∈[30,45) 关应答器 rcs 骤降。"""
    rcs = 0.05 if 30 <= tick < 45 else 0.8
    return float((tick * 6) % 360), 5.0, "unknown", rcs


_TARGET_SPECS: tuple[_TargetSpec, ...] = (
    _TargetSpec("T-09", "海巡巡逻艇", "patrol", -12.0, 6.0, _t09_state),
    _TargetSpec("T-17", "不明导弹快艇", "missile_boat", 9.5, -5.0, _t17_state),
    _TargetSpec("T-21", "近海渔船", "fishing", 12.0, 7.0, _t21_state),
)


def _position_at(spec: _TargetSpec, tick: int) -> tuple[float, float]:
    """起点按拍积分到第 tick 拍（每拍 1s），返回局部笛卡尔坐标 (km)。"""
    x, y = spec.start_x, spec.start_y
    for k in range(tick):
        heading_deg, speed_kn, _, _ = spec.state_at(k)
        rad = math.radians(heading_deg)
        v_ms = speed_kn * KN_MS
        x += v_ms * math.sin(rad) / 1000.0
        y += v_ms * math.cos(rad) / 1000.0
    return x, y


def build_tick_payload(tick: int, now_ts: int) -> UpstreamEventStream:
    """构造第 tick 拍的完整仿真航迹包（pydantic 对象，publish 前自行 model_dump_json）。

    :param tick: 拍号（0 起），超出安全阀由 publisher 负责停机，此处不校验。
    :param now_ts: 当前 UTC 时间戳（秒），同时用作 batch/target timestamp。
    """
    targets: list[UpstreamTargetIncrement] = []
    for spec in _TARGET_SPECS:
        heading, speed_kn, iff, rcs = spec.state_at(tick)
        x, y = _position_at(spec, tick)
        targets.append(
            UpstreamTargetIncrement(
                timestamp=now_ts,
                target_id=spec.target_id,
                name=spec.name,
                type=spec.type,
                iff=iff,
                rcs=rcs,
                position=Position2D(
                    x=round(x, 3),
                    y=round(y, 3),
                    lon=round(ORIGIN_LON + x * 1000.0 / (M_PER_DEG * COS_LAT), 6),
                    lat=round(ORIGIN_LAT + y * 1000.0 / M_PER_DEG, 6),
                    alt=0.0,
                ),
                motion=MotionState(
                    speed=round(speed_kn * KN_MS, 2),
                    heading=heading,
                ),
                domain="vessel",
            )
        )
    return UpstreamEventStream(batch_timestamp=now_ts, targets=targets)
