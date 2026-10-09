"""增量航迹推送契约（指控平台 BorderCoastalDefense → backend）。

与 operator/app/schemas.py 的 TrackPoint 保持镜像——改这里必须同步改 operator 侧。

anomaly_tags 语义（指控平台侧按剧本/装备计算，backend Gate 直接消费标签，
不做 DCPA/TCPA 几何解算）：
- speed_surge 急提速 / sharp_turn 急转向
- geo_violation 越界（核心禁区）/ cpa_alarm 会遇告警
- ais_off AIS 关闭 / track_resumed 航迹中断后恢复
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TrackFlag = Literal["black", "white", "unknown"]

# 约定标签白名单（校验宽松处理：未知标签透传，Gate 只消费认识的）
KNOWN_ANOMALY_TAGS = frozenset({
    "speed_surge", "sharp_turn", "geo_violation", "cpa_alarm",
    "ais_off", "track_resumed",
})


class TrackPoint(BaseModel):
    """指控平台每秒推送的增量航迹元素。"""

    model_config = ConfigDict(extra="forbid")

    target_id: str = Field(min_length=1, max_length=64)
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    sog: float = Field(ge=0, default=0.0, description="对地航速（节）")
    cog: float = Field(ge=0, le=360, default=0.0, description="对地航向（度）")
    ts: str = Field(description="ISO8601 时间戳（含时区偏移）")
    flag: TrackFlag = "unknown"
    anomaly_tags: list[str] = Field(default_factory=list)
