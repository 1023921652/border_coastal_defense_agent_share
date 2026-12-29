"""指控平台秒级事件流契约（指控平台仿真 → backend，接口文档 V1.0 6.1）。

与 operator/app/schemas.py 的 TargetSchema 分工：这里收「单目标增量航迹项」
（每目标每秒一条，type/iff/rcs 随点携带），backend 时间窗累积后组装成
operator 的完整 TargetSchema（track 点列）。几何/区域/机动判定与坐标投影
全部在 operator 侧完成，本契约只透传经纬度原始数据——旧 anomaly_tags/flag
打标机制已废除（敌我属性由 iff 承接，anomaly 判定移入 operator features
模块）；name/heading/motion/x/y 旧稿字段已删（heading 由算子从航迹推算）。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

UpstreamIff = Literal["friendly", "hostile", "unknown"]
UpstreamType = Literal["uav", "boat"]
UpstreamDomain = Literal["air", "surface"]


class UpstreamTargetIncrement(BaseModel):
    """6.1.4 单目标增量航迹项（经纬度/高度/速度顶层平铺，接口文档 V1.0 6.1.5 示例）。"""

    model_config = ConfigDict(extra="forbid")

    t: int = Field(description="UTC 时间戳（秒）")
    uuid: str = Field(min_length=1, max_length=64, description="目标唯一标识")
    type: UpstreamType = Field(description="目标类型（域由 type 硬表判定）")
    iff: UpstreamIff = Field(default="unknown", description="敌我识别属性")
    rcs: float = Field(default=1.0, description="雷达散射截面积 (m²)")
    longitude: float = Field(ge=-180, le=180, description="经度（度）")
    latitude: float = Field(ge=-90, le=90, description="纬度（度）")
    altitude: float = Field(default=0.0, description="高度 (m)，水面 0、空中为正")
    speed: float = Field(ge=0.0, description="对地航速 (m/s)")
    domain: UpstreamDomain = Field(default="surface", description="作战域别（空情/海情）")

    @field_validator("rcs")
    @classmethod
    def _rcs_zero_normalized(cls, v: float) -> float:
        # 上游偶发误报 rcs=0（零散射物理不可能），入口归一默认 1.0，
        # 防零值污染下游（operator 特征提取 / 态势卡 position.rcs）。
        # 负值不归一：契约未定义负值语义，静默修正反而掩盖上游故障
        return 1.0 if v == 0 else v


class UpstreamEventStream(BaseModel):
    """6.1.4 指控平台秒级事件流包。"""

    model_config = ConfigDict(extra="forbid")

    batchTimestamp: int = Field(description="批次 UTC 时间戳（秒）")
    targets: list[UpstreamTargetIncrement] = Field(default_factory=list)
