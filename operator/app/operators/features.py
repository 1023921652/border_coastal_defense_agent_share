"""运动特征提取（几何核心）——四算子共用的底座模块。

三层结构（接口规范 V1.0）：
1. 入口投影 build_scene/project_track：经纬度（度）+ m + m/s 请求体 →
   内部局部 km 平面（equirectangular：dx=(lon−lon0)·111.32·cos(lat0)、
   dy=(lat−lat0)·110.57，原点 = assets 全部多边形顶点的质心）；
2. 内核：坐标/距离 km、track 速度 km/s、高度 km（heading 罗盘制北 0°东 90°
   顺时针）；近段 = 航迹后段 50%；
3. 出口反转 features_summary_from_feat：feat dict（km 制 snake 键）→
   FeaturesSummary（camel + 经纬度 + m + m/s）。

全部纯函数，无副作用。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from app.schemas import (
    MANEUVER_LABELS,
    TYPE_INFO,
    ZONE_KIND_DEPTH,
    FeaturesSummary,
    ManeuverEnum,
    PrimaryAssetInfo,
    Scenario,
    TargetSchema,
)

# ---- 常量 ----
_PARALLEL_DEG = 15.0                  # 近段航向与基线段夹角 < 视为平行
_PERPENDICULAR_DEG = 65.0             # 近段航向与基线段夹角 > 视为垂直穿越
_LOITER_NET_RATIO = 0.4               # 近段净位移/总路程 < 视为徘徊滞航
_SHARP_TURN_DEG = 25.0                # 相邻段转向角 > 视为一次显著转向
_DIVE_ALT_DROP_KM = 0.2               # air 近段高度累计降幅 > 视为俯冲
_SURFACE_HARD_TURN_DEG = 60.0         # surface 单次大角度转向 → 加速冲击

# equirectangular 投影系数（km / 度）
_KM_PER_DEG_LAT = 110.574
_KM_PER_DEG_LON = 111.320


# ---- 内部数据结构（km 制；内核与各算子消费的唯一形态）----


@dataclass
class TrackKm:
    """内部航迹点（km 制）：t 秒 / x 东 km / y 北 km / alt km / speed km/s。"""

    t: float
    x: float
    y: float
    alt: float
    speed: float


@dataclass
class InternalAsset:
    """内部要地：多边形质心坐标 + 等效警戒半径（多边形最远顶点距离）。"""

    name: str
    x: float
    y: float
    importance: float
    alert_radius: float  # km；C4 要地价值衰减尺度


@dataclass
class InternalZone:
    """内部管控区：多边形顶点集（km 平面）+ kind 深度判定。"""

    name: str
    kind: str
    vertices: List[Tuple[float, float]]


@dataclass
class Scene:
    """内部想定（投影后 km 平面）：原点即 assets 质心 (0, 0)。"""

    name: str
    enemy_side: str
    border_label: str
    lon0: float
    lat0: float
    kx: float  # km per deg lon（含 cos(lat0) 校正）
    ky: float  # km per deg lat
    assets: List[InternalAsset] = field(default_factory=list)
    zones: List[InternalZone] = field(default_factory=list)
    border: List[List[float]] = field(default_factory=list)  # [[x, y], ...] km


# ---- 基础几何 ----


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


# 十六方位中文（每扇区 22.5°，起点北）
_COMPASS16 = [
    "北", "北东北", "东北", "东东北", "东", "东东南", "东南", "南东南",
    "南", "南西南", "西南", "西西南", "西", "西西北", "西北", "北西北",
]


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


# ---- 入口投影（经纬度 → km 平面）----


def build_scene(scenario: Scenario) -> Scene:
    """请求想定 → 内部 Scene：原点 = assets 全部多边形顶点经纬度质心。

    要地质心 = 自身多边形顶点均值；等效警戒半径 = 质心到最远顶点距离
    （最小 0.5 km，防退化多边形产生零半径）。
    """
    lons: List[float] = []
    lats: List[float] = []
    for a in scenario.assets:
        for lon, lat in a.assetsCoordinates:
            lons.append(lon)
            lats.append(lat)
    if lons:
        lon0 = sum(lons) / len(lons)
        lat0 = sum(lats) / len(lats)
    else:  # 空想定退化：原点取 border 首点（保证投影可逆、bearing 仍有意义）
        lon0 = scenario.border[0][0] if scenario.border else 0.0
        lat0 = scenario.border[0][1] if scenario.border else 0.0

    kx = _KM_PER_DEG_LON * math.cos(math.radians(lat0))
    ky = _KM_PER_DEG_LAT

    def _to_xy(lon: float, lat: float) -> Tuple[float, float]:
        return (lon - lon0) * kx, (lat - lat0) * ky

    assets: List[InternalAsset] = []
    for a in scenario.assets:
        pts = [_to_xy(lon, lat) for lon, lat in a.assetsCoordinates]
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        alert_radius = max(max(dist(cx, cy, px, py) for px, py in pts), 0.5)
        assets.append(InternalAsset(a.name, cx, cy, a.importance, alert_radius))

    zones = [
        InternalZone(
            z.name, z.kind.value, [_to_xy(lon, lat) for lon, lat in z.zonesCoordinates]
        )
        for z in scenario.zones
    ]
    border = [[ *_to_xy(lon, lat) ] for lon, lat in scenario.border]

    return Scene(
        name=scenario.name,
        enemy_side=scenario.enemySide,
        border_label=scenario.borderLabel,
        lon0=lon0,
        lat0=lat0,
        kx=kx,
        ky=ky,
        assets=assets,
        zones=zones,
        border=border,
    )


def project_track(target: TargetSchema, scene: Scene) -> List[TrackKm]:
    """请求航迹（经纬度 m m/s）→ 内部 km 点列（t 透传）。"""
    return [
        TrackKm(
            t=p.t,
            x=(p.longitude - scene.lon0) * scene.kx,
            y=(p.latitude - scene.lat0) * scene.ky,
            alt=p.altitude / 1000.0,
            speed=p.speed / 1000.0,
        )
        for p in target.track
    ]


def to_lonlat(scene: Scene, x: float, y: float) -> Tuple[float, float]:
    """km 平面坐标 → 经纬度（出口反转用）。"""
    return scene.lon0 + x / scene.kx, scene.lat0 + y / scene.ky


# ---- 出口反转（km feat dict → camel SI FeaturesSummary）----


def features_summary_from_feat(feat: dict, scene: Scene) -> FeaturesSummary:
    pa = feat["primary_asset"]
    lon, lat = to_lonlat(scene, feat["position_km"][0], feat["position_km"][1])
    bdm = feat["border_dist_mean_km"]
    return FeaturesSummary(
        domain=feat["domain"],
        position=[lon, lat],
        altitude=feat["altitude_km"] * 1000.0,
        speed=feat["speed_kmh"] / 3.6,
        headingDeg=feat["heading_deg"],
        maneuver=feat["maneuver"],
        maneuverLabel=feat["maneuver_label"],
        primaryAsset=PrimaryAssetInfo(
            name=pa["name"],
            range=pa["range_km"] * 1000.0,
            cpa=pa["cpa_km"] * 1000.0,
            tcpa=pa["tcpa_s"],
            closing=pa["closing"],
        ),
        zone=feat["zone"],
        borderParallel=feat["border_parallel"],
        borderDistMean=bdm * 1000.0 if bdm is not None else None,
        bearingFromCenter=feat["bearing_from_center"],
    )


# ---- 近段切片 ----


def recent_track(track) -> list:
    """近段 = 航迹后段 50%（至少 2 点；2 点航迹全取）。"""
    if len(track) <= 2:
        return list(track)
    cut = max(1, len(track) // 2)
    return list(track[cut:])


# ---- 区域几何（多边形 ray-casting）----


def point_in_poly(x: float, y: float, vertices: List[Tuple[float, float]]) -> bool:
    """ray-casting 点在多边形内判定（边界穿越计数奇偶）。"""
    inside = False
    n = len(vertices)
    j = n - 1
    for i in range(n):
        xi, yi = vertices[i]
        xj, yj = vertices[j]
        if (yi > y) != (yj > y):
            x_int = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_int:
                inside = not inside
        j = i
    return inside


def point_in_zone(x: float, y: float, z: InternalZone) -> bool:
    return point_in_poly(x, y, z.vertices)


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


def locate_zone_deepest(x: float, y: float, zones: List[InternalZone]) -> Optional[InternalZone]:
    """目标所处管控区（多区重叠取最深：alert/territorial_sea > identification/
    contiguous_zone > early_warning/eez；同深取先声明者）。"""
    best: Optional[tuple[InternalZone, int]] = None
    for z in zones:
        if point_in_zone(x, y, z):
            d = ZONE_KIND_DEPTH[z.kind]
            if best is None or d > best[1]:
                best = (z, d)
    return best[0] if best else None


def zone_label(x: float, y: float, zones: List[InternalZone]) -> str:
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

    - air：高度剖面累计下降 > 阈值 → dive（俯冲突击）
    - surface：单次大角度转向 → dive（加速冲击）
    - 净位移/总路程 < 0.4 → loiter（回旋机动）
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
    x: float, y: float, heading: float, speed_kms: float, assets: list[InternalAsset]
) -> tuple[float, float, InternalAsset]:
    """匀速直线外推：对每个要地解 CPA，返回全局最近 (cpa_km, tcpa_s, asset)。

    tcpa > 0 表示未来最近点时刻；≤ 0 表示已过最近点正在远离
    （cpa 报当前距离、tcpa 归 0）。"""
    vx, vy = velocity_vector(heading, speed_kms)
    best: Optional[tuple[float, float, InternalAsset]] = None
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


def nearest_asset(x: float, y: float, assets: list[InternalAsset]) -> tuple[InternalAsset, float]:
    """最近要地（空想定退化：构造原点虚拟要地，保证算子永不抛）。"""
    if not assets:
        return (
            InternalAsset(name="原点", x=0.0, y=0.0, importance=0.5, alert_radius=10.0),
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


def extract_features(target: TargetSchema, scene: Scene) -> dict:
    """TargetSchema + Scene → 内部特征 dict（km 制 snake 键）。

    返回 dict（而非模型）便于各算子按需复用内部数值；出口 camel 化经
    features_summary_from_feat 完成。
    """
    track = project_track(target, scene)
    recent = recent_track(track)
    last = track[-1]
    heading = heading_of_track(track)
    speed_kms = last.speed

    # 首要要地：CPA 全局最近的要地（空想定退化）
    if scene.assets:
        cpa, tcpa, cpa_asset = cpa_tcpa(
            last.x, last.y, heading, speed_kms, scene.assets
        )
    else:
        nearest, dist_near = nearest_asset(last.x, last.y, [])
        cpa, tcpa, cpa_asset = dist_near, 0.0, nearest
    range_km = dist(last.x, last.y, cpa_asset.x, cpa_asset.y)

    domain = TYPE_INFO[target.type.value][0]
    maneuver = classify_maneuver(domain, recent)
    parallel = is_parallel_to_border(heading, scene.border)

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
        "zone": zone_label(last.x, last.y, scene.zones),
        "border_parallel": parallel,
        "border_dist_mean_km": border_dist_mean(recent, scene.border),
        # 原点即 assets 质心（投影定义）——中心方位 = 原点看目标
        "bearing_from_center": bearing_text(heading_deg(last.x, last.y)),
    }
