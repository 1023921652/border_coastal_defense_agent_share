"""指控平台仿真剧本（Python 纯函数重实现）。

五目标 1Hz 推演（海警无人装备跨域协同场景：《无人装备跨域协同典型场景
与年底演示方案》），几何约定与真实契约一致（表1-1~1-4）：
- 原点指挥所 (121.62, 31.20)，x 东 y 北 km，heading 北 0° 顺时针；
- 位置按拍积分：第 t 拍上报位置 = 起点 + Σ(第 k 拍速度步进, k=0..t-1)，
  故 tick=0 即起点；上报的 heading/speed/iff/rcs 是第 t 拍当前状态。

时空压缩声明：文档目标初距 20km/流程 45min → 画布 ±20km/300 拍 5min
安全阀。阶段切换压缩进 300 拍：UAV 红外发现 t=60 / USV 前出占位
t=120 / 声光警告生效目标减速 t=180（对齐六阶段「发现→拦截」段）。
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

# 阶段切换拍号（六阶段闭环的时空压缩锚点）
UAV_DETECT_TICK = 60      # UAV 红外发现目标 → 转向抵近成像、降高
USV_INTERCEPT_TICK = 120  # 下达占位指令 → USV 前出封堵
WARNING_EFFECT_TICK = 180 # 声光警告生效 → 目标减速（P1→常态演化真实感）


@dataclass(frozen=True)
class _TargetSpec:
    """单目标剧本定义：起点 + 逐拍状态函数 (heading°, speed_kn, iff, rcs)。

    domain 默认 vessel；alt_at 仅 air 目标提供（UAV 按阶段变换高度），
    vessel 目标恒 0.0。
    """

    target_id: str
    name: str
    type: str
    start_x: float
    start_y: float
    state_at: Callable[[int], tuple[float, float, str, float]]
    domain: str = "vessel"
    alt_at: Callable[[int], float] | None = None


def _t01_state(tick: int) -> tuple[float, float, str, float]:
    """T-01 海警执法艇（指挥母船）：8kn 锚地附近缓行巡航，航向每拍 +2°。"""
    return float((tick * 2) % 360), 8.0, "friendly", 5.5


def _t02_state(tick: int) -> tuple[float, float, str, float]:
    """T-02 前出侦察无人机：t<60 前出扇区边缘盘旋搜索（heading 每拍 +3°）；
    t≥60 红外发现目标 → 转向目标航线（270° 正西）抵近、减速慢飞成像。"""
    if tick < UAV_DETECT_TICK:
        return float((tick * 3) % 360), 40.0, "friendly", 0.2
    return 270.0, 30.0, "friendly", 0.2


def _t02_alt(tick: int) -> float:
    """T-02 高度：例行搜索 250m → 发现后降至 150m 抵近成像（文档升降约定）。"""
    return 250.0 if tick < UAV_DETECT_TICK else 150.0


def _t03_state(tick: int) -> tuple[float, float, str, float]:
    """T-03 无人拦截艇：t<120 12kn 环形警戒绕锚地（heading 每拍 +5°）；
    t≥120 收占位指令 → 加速 25kn 朝目标航线前出（230° 西南对向封堵）。"""
    if tick < USV_INTERCEPT_TICK:
        return float((tick * 5) % 360), 12.0, "friendly", 1.5
    return 230.0, 25.0, "friendly", 1.5


def _t17_state(tick: int) -> tuple[float, float, str, float]:
    """T-17 无AIS走私快艇（15m 双引擎）：t<180 32kn（16.5m/s）315° 直线突防
    插向锚地；t≥180 声光警告生效减速至 8kn（威胁自然降级）。
    rcs 0.3（小目标）——iff 全程 unknown（执法场景非敌军，待查证）。"""
    if tick < WARNING_EFFECT_TICK:
        return 315.0, 32.0, "unknown", 0.3
    return 315.0, 8.0, "unknown", 0.3


def _t21_state(tick: int) -> tuple[float, float, str, float]:
    """T-21 过路商船：12kn 恒 60° 东北向直航（背景目标，远离要地）。"""
    return 60.0, 12.0, "unknown", 8.0


_TARGET_SPECS: tuple[_TargetSpec, ...] = (
    # 我方「1+1+1」编成三平台 + 查缉目标 + 背景商船（五目标全上态势图）。
    # type 对齐 2026-11 规范 v2 的 14 枚举：海警执法艇 patrol→destroyer、
    # 无人机 uav、无人艇 usv→missile_boat、走私快艇 smuggling_boat→armed_fishing、
    # 过路商船 cargo→merchant（domain 字段保留 upstream air|vessel 契约）。
    _TargetSpec("T-01", "海警执法艇", "destroyer", -2.0, 2.0, _t01_state),
    _TargetSpec("T-02", "前出侦察无人机", "uav", 7.5, -6.5, _t02_state,
                domain="air", alt_at=_t02_alt),
    _TargetSpec("T-03", "无人拦截艇", "missile_boat", 0.0, 3.5, _t03_state),
    _TargetSpec("T-17", "无AIS走私快艇", "armed_fishing", 4.0, -7.0, _t17_state),
    _TargetSpec("T-21", "过路商船", "merchant", -12.0, -2.0, _t21_state),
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
        alt = spec.alt_at(tick) if spec.alt_at is not None else 0.0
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
                    alt=alt,
                ),
                motion=MotionState(
                    speed=round(speed_kn * KN_MS, 2),
                    heading=heading,
                ),
                domain=spec.domain,
            )
        )
    return UpstreamEventStream(batch_timestamp=now_ts, targets=targets)
