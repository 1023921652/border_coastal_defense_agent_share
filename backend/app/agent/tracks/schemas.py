"""指控平台秒级事件流契约（BorderCoastalDefense → backend，表1-1~1-4）。

与 operator/app/schemas.py 的 TargetSchema 分工：这里收「单目标增量航迹项」
（每目标每秒一条，name/type/iff/rcs 随点携带），backend 时间窗累积后组装成
operator 的完整 TargetSchema（track 点列）。几何/区域/机动判定全部在
operator 侧完成，本契约只透传原始数据——旧 anomaly_tags/flag 打标机制已废除
（敌我属性由 iff 承接，anomaly 判定移入 operator features 模块）。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

UpstreamIff = Literal["friendly", "hostile", "unknown"]
UpstreamDomain = Literal["air", "vessel"]


class Position2D(BaseModel):
    """表1-1 地理坐标模型：局部笛卡尔 + 经纬度双制式。

    x/y 以指挥所 (121.62, 31.20) 为原点、x 东 y 北、单位 km；
    算子消费 x/y，lon/lat 仅供展示层。
    """

    model_config = ConfigDict(extra="forbid")

    x: float = Field(description="局部笛卡尔横坐标 (km)")
    y: float = Field(description="局部笛卡尔纵坐标 (km)")
    lon: float = Field(ge=-180, le=180, description="经度")
    lat: float = Field(ge=-90, le=90, description="纬度")
    alt: float = Field(default=0.0, description="高度/深度 (m)，水面 0、空中为正、潜艇为负")


class MotionState(BaseModel):
    """表1-2 瞬时运动状态。"""

    model_config = ConfigDict(extra="forbid")

    speed: float = Field(ge=0.0, description="对地航速 (m/s)")
    heading: float = Field(ge=0.0, le=360.0, description="对地航向（北 0° 顺时针）")


class UpstreamTargetIncrement(BaseModel):
    """表1-3 单目标增量航迹项。"""

    model_config = ConfigDict(extra="forbid")

    timestamp: int = Field(description="UTC 时间戳（秒）")
    target_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128, description="目标名称/型号")
    type: str = Field(min_length=1, max_length=64, description="目标类型代码（operator engages 匹配键）")
    iff: UpstreamIff = Field(default="unknown", description="敌我识别属性")
    rcs: float = Field(gt=0.0, description="雷达散射截面积 (m²)")
    position: Position2D
    motion: MotionState
    domain: UpstreamDomain = Field(default="vessel", description="作战域别（空情/海情）")


class UpstreamEventStream(BaseModel):
    """表1-4 指控平台秒级事件流包。"""

    model_config = ConfigDict(extra="forbid")

    batch_timestamp: int = Field(description="批次 UTC 时间戳（秒）")
    targets: list[UpstreamTargetIncrement] = Field(default_factory=list)
