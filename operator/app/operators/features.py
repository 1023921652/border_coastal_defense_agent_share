"""运动特征提取（笛卡尔几何核心）——四算子共用的底座模块。

坐标系约定：x 向东、y 向北（km），heading 北为 0°顺时针（0~360），
速度 m/s。全部纯函数，无副作用。
"""
from __future__ import annotations

import math
from typing import Optional

from app.schemas import Asset, Scenario, TargetSchema, Zone

# ---- 常量 ----
KM_PER_M = 0.001                      # m → km
_PARALLEL_DEG = 15.0                  # 航向与基线段夹角阈值（< 视为平行）
_HEADING_TO_ASSET_DEG = 25.0          # 航向指向要地判定阈值（直线突防识别）
_LOITER_NET_RATIO = 0.4               # 净位移/总路程 < 视为徘徊
_SHARP_TURN_DEG = 25.0                # 单次转向角 > 视为急转
_RECENT_K = 10                        # 近期窗口点数（机动识别）
_AIR_TYPE_KEYWORDS = ("机", "弹", "air", "UAV", "uav")
_SUB_TYPE_KEYWORDS = ("潜艇", "sub", "submarine")

# 类型中文标签（TargetSummaryItem.type_label 用；未知原样透传）
TYPE_LABELS: dict[str, str] = {
    "fishing": "渔船",
    "cargo": "货轮",
    "tanker": "油轮",
    "patrol": "巡逻艇",
    "missile_boat": "导弹快艇",
    "warship": "军舰",
    "uav": "无人机",
    "fighter": "战斗机",
    "aircraft": "飞机",
    "missile": "导弹",
    "submarine": "潜艇",
    "unknown": "不明目标",
}


def type_label(t: str) -> str:
    return TYPE_LABELS.get(t, t)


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


def velocity_vector(heading: float, speed_ms: float) -> tuple[float, float]:
    """航向/速度 → 平面速度矢量 (km/s)。x 东 y 北，北 0°顺时针。"""
    v_kms = speed_ms * KM_PER_M
    rad = math.radians(heading)
    return v_kms * math.sin(rad), v_kms * math.cos(rad)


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


def locate_zone(x: float, y: float, zones: list[Zone]) -> str:
    """目标所处管制区（想定 zones 顺序即严格顺序，第一个命中即返回；
    未命中返回公海文案）。"""
    for z in zones:
        if point_in_zone(x, y, z):
            return z.name
    return "公海/无管制区"


# ---- 机动/运动模式识别 ----


def heading_series(track) -> list[float]:
    """逐段航向序列（相邻点位移矢量）。"""
    out: list[float] = []
    for a, b in zip(track, track[1:]):
        if b.t > a.t:
            out.append(heading_deg(b.x - a.x, b.y - a.y))
    return out if out else [0.0]


def classify_maneuver(target: TargetSchema, heading: float, nearest: Asset, dist_near: float,
                      is_parallel: bool) -> str:
    track = target.track
    recent = track[-_RECENT_K:]
    speeds = [p.speed for p in recent]
    avg_s = sum(speeds) / len(speeds) if speeds else 0.0

    # 急转：近期相邻段转向角超阈值次数
    turns = heading_series(recent)
    sharp = sum(1 for a, b in zip(turns, turns[1:]) if angle_between_deg(a, b) > _SHARP_TURN_DEG)
    # 徘徊：净位移/总路程 比值小（原地打转）
    net = dist(recent[0].x, recent[0].y, recent[-1].x, recent[-1].y)
    path = sum(dist(a.x, a.y, b.x, b.y) for a, b in zip(recent, recent[1:]))
    loitering = path > 0 and net / path < _LOITER_NET_RATIO

    if loitering and avg_s < 8.0:
        return "低速徘徊侦察"
    if sharp >= 3:
        return "多次急转规避"
    if speeds and speeds[-1] > avg_s * 1.5 + 1.0:
        return "加速机动"
    if is_parallel:
        return "平行基线巡航"
    # 直线突防：航向直指要地且已逼近要地警戒圈外沿
    to_asset = heading_deg(nearest.x - track[-1].x, nearest.y - track[-1].y)
    if dist_near < 3.0 * nearest.alert_radius and angle_between_deg(heading, to_asset) < _HEADING_TO_ASSET_DEG:
        return "直线突防"
    return "常规巡航"


def is_parallel_to_border(heading: float, border: list[list[float]]) -> bool:
    for (x1, y1), (x2, y2) in zip(border, border[1:]):
        seg_h = heading_deg(x2 - x1, y2 - y1)
        if angle_between_deg(heading, seg_h) < _PARALLEL_DEG:
            return True
    return False


# ---- CPA / TCPA ----


def cpa_tcpa(x: float, y: float, heading: float, speed_ms: float,
             assets: list[Asset]) -> tuple[float, float, Asset]:
    """匀速直线外推：对每个要地解 CPA，返回全局最近 (cpa_km, tcpa_s, asset)。
    tcpa=0 表示已过最近点正在远离（cpa 报当前距离）。"""
    vx, vy = velocity_vector(heading, speed_ms)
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
        return (Asset(name="原点", x=0.0, y=0.0, importance=0.5, alert_radius=10.0),
                dist(x, y, 0.0, 0.0))
    a = min(assets, key=lambda s: dist(x, y, s.x, s.y))
    return a, dist(x, y, a.x, a.y)


def infer_domain(target: TargetSchema, alt: float) -> str:
    t = target.type or ""
    if any(k in t for k in _SUB_TYPE_KEYWORDS):
        return "surface"  # 潜艇归海情域（alt 为负潜深）
    if alt > 0.0 or any(k in t for k in _AIR_TYPE_KEYWORDS):
        return "air"
    return "surface"


def heading_of_track(track) -> float:
    """当前航向：最近一段非零位移矢量（静止点列回退 0°）。"""
    for a, b in reversed(list(zip(track, track[1:]))):
        if b.t > a.t and (b.x - a.x or b.y - a.y):
            return heading_deg(b.x - a.x, b.y - a.y)
    return 0.0


def extract_features(target: TargetSchema, scenario: Scenario) -> dict:
    """TargetSchema+Scenario → FeaturesSummary 的 model_validate dict。

    返回 dict（而非模型）便于各算子按需复用。
    """
    last = target.track[-1]
    heading = heading_of_track(target.track)
    speed = last.speed

    distances = {a.name: dist(last.x, last.y, a.x, a.y) for a in scenario.assets}
    nearest, dist_near = nearest_asset(last.x, last.y, scenario.assets)
    if scenario.assets:
        cpa, tcpa, cpa_asset = cpa_tcpa(last.x, last.y, heading, speed, scenario.assets)
    else:  # 空想定退化，永不抛
        cpa, tcpa, cpa_asset = dist_near, 0.0, nearest

    parallel = is_parallel_to_border(heading, scenario.border)
    maneuver = classify_maneuver(target, heading, nearest, dist_near, parallel)
    # 站在 CPA 要地看目标的方位角
    bearing = heading_deg(last.x - cpa_asset.x, last.y - cpa_asset.y)

    return {
        "domain": infer_domain(target, last.alt),
        "position": [last.x, last.y],
        "altitude": last.alt,
        "speed": speed,
        "heading": round(heading, 1),
        "maneuver": maneuver,
        "distance_to_assets": {k: round(v, 2) for k, v in distances.items()},
        "cpa": round(cpa, 2),
        "tcpa": round(tcpa, 1),
        "zone": locate_zone(last.x, last.y, scenario.zones),
        "is_parallel_border": parallel,
        "bearing": round(bearing, 1),
    }
