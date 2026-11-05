"""运动特征提取（笛卡尔几何核心）——四算子共用的底座模块。

单位严格对齐文档：坐标/距离 km、track 速度 km/s（出参 speed_kmh = ×3600）、
高度 km；heading 罗盘制（北 0°、东 90°，顺时针）。
近段 = 航迹后段 50%（文档 4.2 注：意图与机动证据取近期行为）。
全部纯函数，无副作用。
"""
from __future__ import annotations

import math
from typing import Optional

from app.schemas import (
    MANEUVER_LABELS,
    TYPE_INFO,
    ZONE_KIND_DEPTH,
    Asset,
    ManeuverEnum,
    Scenario,
    TargetSchema,
    Zone,
)

# ---- 常量 ----
_PARALLEL_DEG = 15.0                  # 近段航向与基线段夹角 < 视为平行
_PERPENDICULAR_DEG = 65.0             # 近段航向与基线段夹角 > 视为垂直穿越
_LOITER_NET_RATIO = 0.4               # 近段净位移/总路程 < 视为徘徊滞航
_SHARP_TURN_DEG = 25.0                # 相邻段转向角 > 视为一次显著转向
_DIVE_ALT_DROP_KM = 0.2               # air 近段高度累计降幅 > 视为俯冲
_SURFACE_HARD_TURN_DEG = 60.0         # surface 单次大角度转向 → 急转下潜

# 十六方位中文（每扇区 22.5°，起点北）
_COMPASS16 = [
    "北", "北东北", "东北", "东东北", "东", "东东南", "东南", "南东南",
    "南", "南西南", "西南", "西西南", "西", "西西北", "西北", "北西北",
]


def clamp01(v: float) -> float:
    return min(1.0, max(0.0, v))


def heading_deg(dx: float, dy: float) -> float:
    """位移矢量 → 航向角（北 0°顺时针，[0,360)）。"""
    if dx == 0.0 and dy == 0.0:
        return 0.0
    return math.degrees(math.atan2(dx, dy)) % 360.0


def angle_between_deg(a: float, b: float) -> float:
    """两航向角夹角（最短弧，[0,180]）。"""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(bx - ax, by - ay)


def compass16(bearing: float) -> str:
    """角度 → 十六方位中文词。"""
    return _COMPASS16[int(((bearing % 360.0) + 11.25) // 22.5) % 16]


def bearing_text(bearing: float) -> str:
    """角度 → 十六方位文字（文档格式「北(2°)」/「东南(143°)」）。"""
    b = bearing % 360.0
    if b >= 360.0 - 0.5:  # 四舍五入进位到 360 的边界 → 归 0
        b = 0.0
    return f"{compass16(b)}({b:.0f}°)"


def velocity_vector(heading: float, speed_kms: float) -> tuple[float, float]:
    """航向/速度 → 平面速度矢量 (km/s)。x 东 y 北，北 0°顺时针。"""
    rad = math.radians(heading)
    return speed_kms * math.sin(rad), speed_kms * math.cos(rad)


# ---- 近段切片 ----


def recent_track(track) -> list:
    """近段 = 航迹后段 50%（至少 2 点；2 点航迹全取）。"""
    if len(track) <= 2:
        return list(track)
    cut = max(1, len(track) // 2)
    return list(track[cut:])


# ---- 区域几何 ----


def point_in_zone(x: float, y: float, z: Zone) -> bool:
    if z.center is not None and z.radius is not None:
        return dist(x, y, z.center[0], z.center[1]) <= z.radius
    if z.baseline is not None and z.band_width is not None:
        return _seg_min_dist(x, y, z.baseline) <= z.band_width
    return False  # Zone 校验器保证不可达


def _seg_min_dist(px: float, py: float, polyline: list[list[float]]) -> float:
    """点到折线的最小距离。"""
    best = float("inf")
    for (x1, y1), (x2, y2) in zip(polyline, polyline[1:]):
        best = min(best, _point_seg_dist(px, py, x1, y1, x2, y2))
    return best


def _point_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    if dx == 0.0 and dy == 0.0:
        return dist(px, py, x1, y1)
    t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
    t = min(1.0, max(0.0, t))
    return dist(px, py, x1 + t * dx, y1 + t * dy)


def locate_zone_deepest(x: float, y: float, zones: list[Zone]) -> Optional[Zone]:
    """目标所处管控区（多区重叠取最深：alert/territorial_sea > identification/
    contiguous_zone > early_warning/eez；同深取先声明者）。"""
    best: Optional[tuple[Zone, int]] = None
    for z in zones:
        if point_in_zone(x, y, z):
            d = ZONE_KIND_DEPTH[z.kind.value]
            if best is None or d > best[1]:
                best = (z, d)
    return best[0] if best else None


def zone_label(x: float, y: float, zones: list[Zone]) -> str:
    z = locate_zone_deepest(x, y, zones)
    return z.name if z is not None else "远域（预警区外）"


# ---- 机动/运动模式识别（5 枚举） ----


def heading_series(track) -> list[float]:
    """逐段航向序列（相邻点位移矢量；零位移段跳过）。"""
    out: list[float] = []
    for a, b in zip(track, track[1:]):
        if b.t > a.t and (b.x - a.x or b.y - a.y):
            out.append(heading_deg(b.x - a.x, b.y - a.y))
    return out if out else [0.0]


def classify_maneuver(domain: str, recent: list) -> ManeuverEnum:
    """近段机动 5 分类：dive/loiter/snake/erratic/straight。

    - air：高度剖面累计下降 > 阈值 → dive（俯冲突防）
    - surface：单次大角度转向 → dive（急转下潜）
    - 净位移/总路程 < 0.4 → loiter（徘徊滞航）
    - 显著转向 ≥3 次：转向方向规则交替 → snake（蛇形），否则 erratic
    - 其余 → straight
    """
    if len(recent) < 2:
        return ManeuverEnum.straight

    alts = [p.alt for p in recent]
    if domain == "air" and alts[0] - alts[-1] > _DIVE_ALT_DROP_KM:
        return ManeuverEnum.dive

    turns = heading_series(recent)
    sharp_angles: list[float] = []  # 显著转向的角度差（带符号方向）
    for a, b in zip(turns, turns[1:]):
        delta = (b - a + 180.0) % 360.0 - 180.0  # (-180, 180]
        if abs(delta) > _SHARP_TURN_DEG:
            sharp_angles.append(delta)

    if domain == "surface" and any(abs(d) > _SURFACE_HARD_TURN_DEG for d in sharp_angles):
        return ManeuverEnum.dive

    net = dist(recent[0].x, recent[0].y, recent[-1].x, recent[-1].y)
    path = sum(dist(a.x, a.y, b.x, b.y) for a, b in zip(recent, recent[1:]))
    if path > 1e-9 and net / path < _LOITER_NET_RATIO:
        return ManeuverEnum.loiter

    if len(sharp_angles) >= 3:
        signs = [1 if d > 0 else -1 for d in sharp_angles]
        alternations = sum(1 for a, b in zip(signs, signs[1:]) if a != b)
        return ManeuverEnum.snake if alternations >= 2 else ManeuverEnum.erratic

    return ManeuverEnum.straight


# ---- 基线关系 ----


def _border_segment_headings(border: list[list[float]]) -> list[float]:
    return [
        heading_deg(x2 - x1, y2 - y1)
        for (x1, y1), (x2, y2) in zip(border, border[1:])
    ]


def min_angle_to_border(heading: float, border: list[list[float]]) -> float:
    """航向与基线各段夹角的最小值（度）。"""
    if not border:
        return 180.0
    return min(
        (angle_between_deg(heading, seg_h) for seg_h in _border_segment_headings(border)),
        default=180.0,
    )


def is_parallel_to_border(heading: float, border: list[list[float]]) -> bool:
    return min_angle_to_border(heading, border) < _PARALLEL_DEG


def border_dist_mean(recent: list, border: list[list[float]]) -> Optional[float]:
    """近段各点距基线折线距离均值；基线不可得 → None。"""
    if not border or not recent:
        return None
    ds = [_seg_min_dist(p.x, p.y, border) for p in recent]
    return sum(ds) / len(ds)


# ---- CPA / TCPA ----


def cpa_tcpa(
    x: float, y: float, heading: float, speed_kms: float, assets: list[Asset]
) -> tuple[float, float, Asset]:
    """匀速直线外推：对每个要地解 CPA，返回全局最近 (cpa_km, tcpa_s, asset)。

    tcpa > 0 表示未来最近点时刻；≤ 0 表示已过最近点正在远离
    （cpa 报当前距离、tcpa 归 0）。"""
    vx, vy = velocity_vector(heading, speed_kms)
    best: Optional[tuple[float, float, Asset]] = None
    for a in assets:
        rx, ry = x - a.x, y - a.y
        if vx == 0.0 and vy == 0.0:
            c, t = dist(x, y, a.x, a.y), 0.0
        else:
            t = -(rx * vx + ry * vy) / (vx * vx + vy * vy)  # 秒（v 单位 km/s）
            if t <= 0.0:
                c, t = dist(x, y, a.x, a.y), 0.0
            else:
                c = math.hypot(rx + vx * t, ry + vy * t)
        if best is None or c < best[0]:
            best = (c, t, a)
    assert best is not None  # 调用方保证 assets 非空（extract_features 已兜底）
    return best


# ---- 特征主入口 ----


def nearest_asset(x: float, y: float, assets: list[Asset]) -> tuple[Asset, float]:
    """最近要地（空想定退化：构造原点虚拟要地，保证算子永不抛）。"""
    if not assets:
        return (
            Asset(name="原点", x=0.0, y=0.0, importance=0.5, alert_radius=10.0),
            dist(x, y, 0.0, 0.0),
        )
    a = min(assets, key=lambda s: dist(x, y, s.x, s.y))
    return a, dist(x, y, a.x, a.y)


def heading_of_track(track) -> float:
    """当前航向：最近一段非零位移矢量（静止点列回退 0°）。"""
    for a, b in reversed(list(zip(track, track[1:]))):
        if b.t > a.t and (b.x - a.x or b.y - a.y):
            return heading_deg(b.x - a.x, b.y - a.y)
    return 0.0


def extract_features(target: TargetSchema, scenario: Scenario) -> dict:
    """TargetSchema+Scenario → FeaturesSummary 的 model_validate dict。

    返回 dict（而非模型）便于各算子按需复用内部数值。
    """
    track = target.track
    recent = recent_track(track)
    last = track[-1]
    heading = heading_of_track(track)
    speed_kms = last.speed

    # 首要要地：CPA 全局最近的要地（空想定退化）
    if scenario.assets:
        cpa, tcpa, cpa_asset = cpa_tcpa(
            last.x, last.y, heading, speed_kms, scenario.assets
        )
    else:
        nearest, dist_near = nearest_asset(last.x, last.y, [])
        cpa, tcpa, cpa_asset = dist_near, 0.0, nearest
    range_km = dist(last.x, last.y, cpa_asset.x, cpa_asset.y)

    domain = TYPE_INFO[target.type.value][0]
    maneuver = classify_maneuver(domain, recent)
    parallel = is_parallel_to_border(heading, scenario.border)

    return {
        "domain": domain,
        "position_km": [last.x, last.y],
        "altitude_km": last.alt,
        "speed_kmh": speed_kms * 3600.0,
        "heading_deg": heading,
        "maneuver": maneuver,
        "maneuver_label": MANEUVER_LABELS[domain][maneuver.value],
        "primary_asset": {
            "name": cpa_asset.name,
            "range_km": range_km,
            "cpa_km": cpa,
            "tcpa_s": tcpa,
            "closing": tcpa > 0.0,
        },
        "zone": zone_label(last.x, last.y, scenario.zones),
        "border_parallel": parallel,
        "border_dist_mean_km": border_dist_mean(recent, scenario.border),
        "bearing_from_center": bearing_text(
            heading_deg(last.x - scenario.center[0], last.y - scenario.center[1])
        ),
    }
