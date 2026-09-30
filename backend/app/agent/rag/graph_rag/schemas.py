"""graph_rag Pydantic DTO（请求 / 响应 / 背景报告）。

风格对齐 app/agent/rag/schemas.py：Field 约束 + 中文 docstring；
错误响应由路由层 HTTPException(detail={"code", "message"}) 承担，不在此建模。
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

TargetType = Literal["ship", "vehicle", "person"]
TagType = Literal["target", "person", "organization", "location", "event"]
EdgeType = Literal[
    "controlled_by", "affiliated_with", "sleeve_swap", "frequents", "involved_in"
]

PropValue = str | int | float | bool


# ==========================================
# 请求
# ==========================================

class GraphProfileRequest(BaseModel):
    """目标背景检索请求：identifier 为表面标识（MMSI / 车牌 / 证件号）。"""

    identifier: str = Field(..., min_length=1, max_length=64, description="目标表面标识")
    target_type: Optional[TargetType] = Field(
        None, description="限定目标类型（默认全类型匹配）"
    )
    max_hops: int = Field(3, ge=1, le=3, description="控制人穿透最大跳数")


class VertexCreate(BaseModel):
    """写入图顶点（enterprise_id 由服务端从认证上下文注入，不接受客户端指定）。"""

    vid: str = Field(..., min_length=1, max_length=64, description="顶点业务 id")
    tag: TagType
    props: dict[str, PropValue] = Field(
        default_factory=dict, description="tag 属性（key 需在 schema 白名单内）"
    )


class EdgeCreate(BaseModel):
    """写入图边（端点必须已存在且属于当前企业）。"""

    src_vid: str = Field(..., min_length=1, max_length=64)
    dst_vid: str = Field(..., min_length=1, max_length=64)
    edge_type: EdgeType
    props: dict[str, PropValue] = Field(default_factory=dict)


class GraphSeedRequest(BaseModel):
    """触发 seed（dev 演示用）。"""

    enterprise_id: int = Field(..., ge=1)


# ==========================================
# 响应（检索报告）
# ==========================================
#   ┌─────────────┬────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
#   │    字段     │                                                                                  含义                                                                                  │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ vid         │ 图顶点 id（FIXED_STRING(64)），该目标在 NebulaGraph 中的唯一标识；后续调浏览端点（查邻居/详情）用它                                                                    │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ target_type │ 目标类型枚举：ship / vehicle / person                                                                                                                                  │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ name        │ 目标名称——船名（如 SEA GULL、闽渔05117）、车辆描述（重型厢式货车）或人名（丁某某）                                                                                     │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ disguise_id │ 表面标识：当前对外挂着的识别号（MMSI / 车牌 / 证件号）。/profile 的 identifier 入参就是匹配它（建有 idx_target_disguise 索引）——可能是伪装的                           │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ real_id     │ 真实标识：穿透套牌链后的最早真实登记标识。空串 = 该点没有更早的真实身份可回溯；套牌终态点才有值（如 seed 中 FISH2025011 伪装渔船的                                     │
#   │             │ real_id="4128830"——现挂渔船号，最早真实登记是 4128830）                                                                                                                │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ flag        │ 国籍/船旗国代码（seed 中 BZ 伯利兹 / PA 巴拿马 / KH 柬埔寨 / CN 中国 / SG 新加坡）——用于识别「方便旗」船                                                               │
#   ├─────────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ notes       │ 自由备注（如「伪装渔船（终态身份；real_id 回溯到最早真实登记）」）                                                                                                     │
#   └─────────────┴────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
class SurfaceIdentity(BaseModel):
    """表面身份：目标当前对外呈现的登记信息。"""

    model_config = ConfigDict(extra="ignore")

    vid: str
    target_type: Optional[str] = None
    name: Optional[str] = None
    disguise_id: Optional[str] = None
    real_id: Optional[str] = None
    flag: Optional[str] = None
    notes: Optional[str] = None


class PathStep(BaseModel):
    """路径证据中的一步：当前点 + 指向下一步的边（最后一步 edge 为空）。"""

    vid: str
    kind: str = Field(description="点类型：target/person/organization/location/event")
    label: Optional[str] = Field(None, description="展示名（name/org_name/loc_name）")
    role: Optional[str] = Field(None, description="person.role 等业务角色")
    edge: Optional[str] = Field(None, description="下一步边类型")
    edge_props: dict[str, PropValue] = Field(default_factory=dict)


class ControllerPath(BaseModel):
    """一条控制人穿透路径（含证据链与端到端置信度）。"""

    hops: int
    aggregated_confidence: float = Field(description="路径上 confidence 连乘")
    steps: list[PathStep]
    controller: PathStep = Field(description="路径终点（被穿透出的控制人）")


class PersonBrief(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vid: str
    name: Optional[str] = None
    role: Optional[str] = None
    risk_level: Optional[str] = None


class OrganizationDetail(BaseModel):
    """涉案团伙：成员列表 + 经由哪些控制人关联到目标。"""

    vid: str
    org_name: Optional[str] = None
    org_type: Optional[str] = None
    threat_level: Optional[str] = None
    members: list[PersonBrief] = Field(default_factory=list)
    via_persons: list[str] = Field(default_factory=list, description="目标控制链上直通该团伙的成员 vid")


class SleeveSwapRecord(BaseModel):
    """一次套牌/身份改装记录（按时间升序排列）。"""

    swapped_at: Optional[str] = None
    old_id: Optional[str] = None
    new_id: Optional[str] = None
    from_vid: str
    to_vid: str
    to_name: Optional[str] = None


class GeoPoint(BaseModel):
    """常出没地缘点（含套牌链全部身份的聚合）。"""

    vid: str
    loc_name: Optional[str] = None
    loc_type: Optional[str] = None
    lon: Optional[float] = None
    lat: Optional[float] = None
    risk_flag: Optional[bool] = None
    total_frequency: int = 0
    time_windows: list[str] = Field(default_factory=list)
    last_seen: Optional[str] = None
    visited_by: list[str] = Field(default_factory=list, description="到访过的目标身份 vid")


class TargetBackgroundReport(BaseModel):
    """目标背景检索报告：穿透伪装还原真实身份与深层犯罪背景。"""

    surface_identity: SurfaceIdentity
    controllers: list[ControllerPath] = Field(default_factory=list)
    organizations: list[OrganizationDetail] = Field(default_factory=list)
    sleeve_timeline: list[SleeveSwapRecord] = Field(default_factory=list)
    geo_pattern: list[GeoPoint] = Field(default_factory=list)


# ==========================================
# 响应（浏览 / 写入 / 运维）
# ==========================================

class VertexOut(BaseModel):
    """图顶点详情（props 原样展开）。"""

    model_config = ConfigDict(extra="ignore")

    vid: str
    tag: str
    props: dict[str, PropValue] = Field(default_factory=dict)


class NeighborOut(BaseModel):
    """一度邻居（方向以当前点为参照）。"""

    vid: str
    edge: str
    direction: Literal["out", "in"]
    props: dict[str, PropValue] = Field(default_factory=dict)


class VertexDetailOut(BaseModel):
    vertex: VertexOut
    neighbors: list[NeighborOut] = Field(default_factory=list)


class TargetListItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vid: str
    target_type: Optional[str] = None
    name: Optional[str] = None
    disguise_id: Optional[str] = None
    flag: Optional[str] = None


class TargetListOut(BaseModel):
    total: int
    items: list[TargetListItem]


class VertexCreatedOut(BaseModel):
    vid: str
    tag: str


class EdgeCreatedOut(BaseModel):
    src_vid: str
    dst_vid: str
    edge_type: str


class GraphHealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    space: str
    latency_ms: float


class EnsureSchemaOut(BaseModel):
    space: str
    tags: list[str]
    edges: list[str]
    indexes: list[str]


class SeedOut(BaseModel):
    enterprise_id: int
    vertices: int
    edges: int
    deleted_stale: int
