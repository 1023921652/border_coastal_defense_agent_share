"""指控平台仿真剧本（Python 纯函数重实现）。

目标编成 = 3 友方固定（T-01/02/03，不参与研判仅态势显示）+ 未知目标
N 个（N=SIMULATION_UNKNOWN_TARGET_COUNT，默认 2 = 剧本 T-17/T-21
零漂移；超出部分确定性生成 T-Uxx 压测目标，供态势推送耗时随目标数
梯度测试）。几何约定与真实契约一致（接口文档 V1.0 6.1）：
- 内部推演仍用局部平面（原点指挥所 (121.62, 31.20)，x 东 y 北 km，
  heading 北 0° 顺时针），上报时换算经纬度（度）——算子侧统一做投影；
- 位置按拍积分：第 t 拍上报位置 = 起点 + Σ(第 k 拍速度步进, k=0..t-1)，
  故 tick=0 即起点；上报的 speed/iff/rcs 是第 t 拍当前状态
  （heading 不上报，由算子从航迹推算）。
- type 收窄两值（uav/boat，域由 type 硬表判定）；uuid 沿用旧编号。

时空压缩声明：文档目标初距 20km/流程 45min → 画布 ±20km/300 拍 5min
安全阀。阶段切换压缩进 300 拍：UAV 红外发现 t=60 / USV 前出占位
t=120 / 声光警告生效目标减速 t=180（对齐六阶段「发现→拦截」段）。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from app.agent.tracks.schemas import (
    UpstreamEventStream,
    UpstreamTargetIncrement,
)
from app.core.config import settings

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

# 未知目标数上限（镜像 Settings.simulation_unknown_target_count 的 le=197，
# 防绕过 Settings 的调用方越界；3 友方 + 197 未知 = 200 恰达契约批上限）
_MAX_UNKNOWN_TARGETS = 197


@dataclass(frozen=True)
class _TargetSpec:
    """单目标剧本定义：起点 + 逐拍状态函数 (heading°, speed_kn, iff, rcs)。

    type 两值（uav/boat）；alt_at 仅 air 目标提供（UAV 按阶段变换高度），
    boat 目标恒 0.0。
    """

    target_id: str
    type: str
    start_x: float
    start_y: float
    state_at: Callable[[int], tuple[float, float, str, float]]
    domain: str = "surface"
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


# 我方「1+1+1」编成三平台（固定不参数化：友方被研判入口统一过滤，
# 不参与研判链，数量不是推送耗时的自变量；type 两值：T-02 前出侦察
# 无人机 uav（air），其余平台/船舶 boat（surface））。
_FRIENDLY_SPECS: tuple[_TargetSpec, ...] = (
    _TargetSpec("T-01", "boat", -2.0, 2.0, _t01_state),
    _TargetSpec("T-02", "uav", 7.5, -6.5, _t02_state,
                domain="air", alt_at=_t02_alt),
    _TargetSpec("T-03", "boat", 0.0, 3.5, _t03_state),
)

# 剧本原生未知目标（顺序即优先级：N=1 只留查缉目标 T-17）
_SCRIPTED_UNKNOWN_SPECS: tuple[_TargetSpec, ...] = (
    _TargetSpec("T-17", "boat", 4.0, -7.0, _t17_state),
    _TargetSpec("T-21", "boat", -12.0, -2.0, _t21_state),
)


def _generated_unknown_spec(i: int) -> _TargetSpec:
    """确定性生成第 i 个合成未知目标（i 从 1 起，纯算术无随机，跨运行可复现）。

    压测目标画像：起点在原点周围 5.5~13.5km 环带按黄金角散布（方位全覆盖
    且不重叠），恒速直航朝原点 ±10° 内偏移（突防向 → 算子产出有意义的
    意图/威胁而非匀速远离）；每 4 个一个 uav（air 域混合，算子两分支都
    被压到）。画布边界论证：航向朝原点侧偏 ≤10°，最大速度 28kn×300 拍
    ≈ 4.3km 位移，最坏终点距原点 ≤ 13.5×cos10° + 4.3 ≈ 17.6km < 20km。
    """
    theta_deg = (i * 137.5) % 360            # 黄金角方位散布
    radius_km = 5.5 + (i % 5) * 2.0          # 5.5~13.5km 环带
    start_x = radius_km * math.sin(math.radians(theta_deg))
    start_y = radius_km * math.cos(math.radians(theta_deg))
    # 指向原点的反方位角 + 索引取模 ±10° 五档侧偏（突防向微分散）
    heading = (theta_deg + 180.0 + (i % 5) * 5.0 - 10.0) % 360
    speed_kn = (28.0, 18.0, 12.0, 22.0, 8.0)[i % 5]
    is_uav = i % 4 == 0
    rcs = 0.2 if is_uav else (0.3, 8.0, 1.2, 0.4, 3.0)[i % 5]
    alt = 90.0 + ((i // 4) % 4) * 40 if is_uav else 0.0  # 90~210m（uav 即 i%4==0，取 i//4 分档）

    def _state(tick: int) -> tuple[float, float, str, float]:
        return heading, speed_kn, "unknown", rcs

    def _alt(tick: int) -> float:
        return alt

    return _TargetSpec(
        target_id=f"T-U{i:02d}",
        type="uav" if is_uav else "boat",
        start_x=start_x,
        start_y=start_y,
        state_at=_state,
        domain="air" if is_uav else "surface",
        alt_at=_alt if is_uav else None,
    )


def _build_target_specs(unknown_count: int) -> tuple[_TargetSpec, ...]:
    """按未知目标总数构建剧本目标表（纯函数，供模块常量与测试共用）。

    N≤2 取剧本原生未知目标前 N 个（N=2 = 原五目标零漂移）；N>2 在其外
    确定性生成 N-2 个。越界（<1 或 >_MAX_UNKNOWN_TARGETS）raise
    ValueError——直接调用方（测试/未来复用）绕过 Settings 时的守卫。
    """
    if not 1 <= unknown_count <= _MAX_UNKNOWN_TARGETS:
        raise ValueError(
            f"未知目标数须在 1~{_MAX_UNKNOWN_TARGETS}（当前 {unknown_count}）"
        )
    unknowns = list(_SCRIPTED_UNKNOWN_SPECS[:unknown_count])
    unknowns.extend(
        _generated_unknown_spec(i) for i in range(1, unknown_count - 1)
    )
    specs = _FRIENDLY_SPECS + tuple(unknowns)
    if len(specs) > 200:  # 接口文档 V1.0 6.1.8 单批上限（防御性，当前上限恒不触发）
        raise ValueError(f"剧本目标总数超 200 契约批上限（当前 {len(specs)}）")
    return specs


_TARGET_SPECS: tuple[_TargetSpec, ...] = _build_target_specs(
    settings.simulation_unknown_target_count
)


def current_target_count() -> int:
    """当前剧本目标总数（/script/start 响应透出，供确认 env 生效）。"""
    return len(_TARGET_SPECS)


def _position_at(spec: _TargetSpec, tick: int) -> tuple[float, float]:
    """起点按拍积分到第 tick 拍（每拍 1s），返回局部平面坐标 (km)。"""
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
    :param now_ts: 当前 UTC 时间戳（秒），同时用作 batch/target 时间戳。
    """
    targets: list[UpstreamTargetIncrement] = []
    for spec in _TARGET_SPECS:
        _, speed_kn, iff, rcs = spec.state_at(tick)
        x, y = _position_at(spec, tick)
        alt = spec.alt_at(tick) if spec.alt_at is not None else 0.0
        targets.append(
            UpstreamTargetIncrement(
                t=now_ts,
                uuid=spec.target_id,
                type=spec.type,
                iff=iff,
                rcs=rcs,
                longitude=round(ORIGIN_LON + x * 1000.0 / (M_PER_DEG * COS_LAT), 6),
                latitude=round(ORIGIN_LAT + y * 1000.0 / M_PER_DEG, 6),
                altitude=alt,
                speed=round(speed_kn * KN_MS, 2),
                domain=spec.domain,
            )
        )
    return UpstreamEventStream(batchTimestamp=now_ts, targets=targets)
