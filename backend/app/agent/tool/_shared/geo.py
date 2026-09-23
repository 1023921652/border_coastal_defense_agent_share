"""几何工具：haversine 距离、方位角、航向夹角、坐标校验。

纯函数（无 IO），便于单元测试。所有子代理共享。
"""
from __future__ import annotations

import math
from decimal import Decimal
from typing import Union

Number = Union[int, float, Decimal]

_EARTH_RADIUS_KM = 6371.0


def _to_float(x: Number) -> float:
    """Decimal/None 安全转 float。"""
    if x is None:
        raise ValueError("coordinate is None")
    return float(x)


def validate_coords(lon: Number, lat: Number) -> None:
    """校验经纬度合法性，非法抛 ValueError（service 层包装为业务异常）。"""
    lon_f = _to_float(lon)
    lat_f = _to_float(lat)
    if not -180.0 <= lon_f <= 180.0:
        raise ValueError(f"longitude out of range: {lon_f}")
    if not -90.0 <= lat_f <= 90.0:
        raise ValueError(f"latitude out of range: {lat_f}")


def haversine_km(
    lon1: Number, lat1: Number, lon2: Number, lat2: Number
) -> float:
    """Haversine 球面大圆距离（km）。

    输入接受 Decimal（ORM Numeric 列原值）/ float / int。
    """
    lon1_f, lat1_f = _to_float(lon1), _to_float(lat1)
    lon2_f, lat2_f = _to_float(lon2), _to_float(lat2)
    rl1, rl2 = math.radians(lat1_f), math.radians(lat2_f)
    dlon = math.radians(lon2_f - lon1_f)
    dlat = math.radians(lat2_f - lat1_f)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(rl1) * math.cos(rl2) * math.sin(dlon / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def bearing(
    lon1: Number, lat1: Number, lon2: Number, lat2: Number
) -> float:
    """起始方位角 [0, 360)，正北为 0，顺时针增加。

    用于 C 因子：目标航向 heading 与"目标→防区"方位的夹角。
    """
    lon1_f, lat1_f = _to_float(lon1), _to_float(lat1)
    lon2_f, lat2_f = _to_float(lon2), _to_float(lat2)
    rl1, rl2 = math.radians(lat1_f), math.radians(lat2_f)
    dlon = math.radians(lon2_f - lon1_f)
    x = math.cos(rl2) * math.sin(dlon)
    y = math.cos(rl1) * math.sin(rl2) - math.sin(rl1) * math.cos(rl2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def heading_diff(a: float | None, b: float) -> float:
    """两个航向的夹角 [0, 180]。

    a=None 时返回 90.0（视为侧向，C 因子走 fallback）。
    """
    if a is None:
        return 90.0
    diff = (a - b + 540.0) % 360.0 - 180.0
    return abs(diff)


def bbox_of_radius(
    lon: Number, lat: Number, radius_km: float
) -> tuple[float, float, float, float]:
    """给定圆心和半径，返回 BBox (min_lon, min_lat, max_lon, max_lat)。

    用于空间范围查询的 SQL 预筛：WHERE lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?
    再用 haversine 精筛。1 度纬度 ≈ 111km，经度随纬度变化。
    """
    lon_f, lat_f = _to_float(lon), _to_float(lat)
    dlat = radius_km / 111.0
    cos_lat = max(0.01, abs(math.cos(math.radians(lat_f))))
    dlon = radius_km / (111.0 * cos_lat)
    return (lon_f - dlon, lat_f - dlat, lon_f + dlon, lat_f + dlat)
