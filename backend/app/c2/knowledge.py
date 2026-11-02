"""海防想定与防御知识库本地兜底数据（``app/c2`` 永久资产，不随 ``app/simulation`` 删除）。

模拟期经 ``GET /api/v3/simulation/scenario|knowledge`` 分发给 ``app.c2.client``
拉取层；真实指控系统上线后 ``c2_base_url`` 改向真实系统，本模块转为指控系统
故障时的降级数据源（``aget_*`` 失败回退）。坐标/数据模式/历史说明段保留。

坐标系：以指挥所 (lon 121.62, lat 31.20) 为原点的局部笛卡尔平面，
x 向东、y 向北，单位 km；速度 m/s。经纬度仅前端展示层使用，算子侧一律
消费 x/y。模拟器 x/y 换算基准（app/simulation/script.py 的 ORIGIN_LON/LAT）
须与本模块数据保持一致。

数据模式：
- 常量模式（默认）：DEFAULT_* 内嵌常量，启动零外部依赖；
- 文件模式：SIMULATION_SCENARIO_FILE / SIMULATION_KNOWLEDGE_FILE 非空时
  启动期加载 YAML/JSON 文件，pydantic 校验失败 RuntimeError 拒绝启动
  （fail-fast，防带病上线）；成功打 INFO（版本 + 路径）。
  （配置项历史命名，由本模块消费；改名涉及 .env 迁移，保留。）

历史：真相源原在 operator（GET /v1/operators/scenario|knowledge 分发，backend
经 HTTP 拉取层消费）；后迁入 backend ``app/simulation/knowledge.py``；现随 c2
接口层永久化迁入本包——``app/simulation`` 整体下线时本模块保留。

消费契约：算子（operator plan_generation）仍收 scenario/knowledge 参数——
无状态设计不变，数据由调用方（graph / coa 工具）从本模块取后传入。
"""
from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any, List, Literal, Optional, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import settings

logger = logging.getLogger(__name__)

# 数据版本（人工递增；GET 分发信封与日志观测对齐用）
SCENARIO_VERSION = "2026.10.29-1"
KNOWLEDGE_VERSION = "2026.10.29-1"


# ============ 数据契约模型（extra=forbid，自 operator schemas 平移）============


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Asset(_StrictModel):
    """防护要地/核心保卫资产"""

    name: str = Field(..., description="要地名称 (如 '指挥中心', '海底光缆禁锚区')")
    x: float = Field(..., description="要地 X 坐标 (km)")
    y: float = Field(..., description="要地 Y 坐标 (km)")
    importance: float = Field(..., ge=0.0, le=1.0, description="战略重要度权重 [0, 1]")
    alert_radius: float = Field(..., gt=0.0, description="防空/海防警戒触发半径 (km)")


class Zone(_StrictModel):
    """防空/海防管控区域，支持多边形（圆 / 带二选一）"""

    name: str = Field(..., description="区域名称 (如 '禁飞区', '外围监控带')")
    center: Optional[List[float]] = Field(
        None, min_length=2, max_length=2, description="圆形区域圆心 [x, y]"
    )
    radius: Optional[float] = Field(None, gt=0.0, description="圆形区域半径 (km)")
    baseline: Optional[List[List[float]]] = Field(
        None, description="带状区域基准线折线点集"
    )
    band_width: Optional[float] = Field(None, gt=0.0, description="带状区域缓冲带宽 (km)")

    @model_validator(mode="after")
    def _shape_two_choose_one(self) -> "Zone":
        """圆（center+radius）与带（baseline+band_width）必须恰给一套：
        都缺无法判定归属、都全无法取舍——启动期当场暴露。"""
        circle = self.center is not None and self.radius is not None
        band = self.baseline is not None and self.band_width is not None
        if circle == band:  # 同真（都给）或同假（都缺/半给）
            raise ValueError(
                f"区域 {self.name!r} 形状参数须二选一：圆(center+radius) / 带(baseline+band_width)"
            )
        return self


class Scenario(_StrictModel):
    """全局想定上下文环境"""

    center: List[float] = Field(
        ..., min_length=2, max_length=2, description="坐标系原点 [x, y] (km)"
    )
    assets: List[Asset] = Field(..., description="防护要地列表")
    border: List[List[float]] = Field(..., description="边境线/领海基线折线点集 [[x, y], ...]")
    zones: List[Zone] = Field(default_factory=list, description="防空/海防管控区域列表")
    # 地方威胁来自哪个方向
    enemy_side: Optional[str] = Field(None, description="威胁侧方位 (如 'east', 'north-west')")
    border_label: Optional[str] = Field(None, description="基线/国界名称")
    name: Optional[str] = Field(None, description="想定名称")

    @model_validator(mode="after")
    def _border_min_points(self) -> "Scenario":
        if len(self.border) < 2:
            raise ValueError("border 基线折线至少 2 个点")
        return self


class DefenseUnit(_StrictModel):
    """防御装备/海巡勤务实体 (知识图谱节点)"""

    uid: str = Field(..., description="装备唯一编号 (如 'UNIT-CG-3102')")
    name: str = Field(..., description="装备名称 (如 '海巡3102执法艇', '红旗-9防空连')")
    kind: str = Field(..., description="装备类型 (如 '无人机', '无人艇')")
    # 它驻扎/保护的要地名称。算子会自动从 scenario.assets 里查出该要地的坐标，作为该装备的阵地坐标。
    asset: str = Field(..., description="部署要地名称 (坐标由算子自动通过 scenario.assets 匹配)")
    # 如果是不在固定要地的移动巡逻艇等，用这个字段记录它的当前坐标 [x, y]。
    current_pos: Optional[List[float]] = Field(
        None, description="装备当前经纬度或笛卡尔坐标 [x, y]"
    )
    max_speed: Optional[float] = Field(None, description="最大航速/机动速度")
    magazine: int = Field(1, description="装备最大可用弹药/器材库存量")


class CapabilitySpec(_StrictModel):
    """能力-目标匹配矩阵"""

    unit_uid: str = Field(..., description="关联防御单元 uid")
    capability_name: str = Field(..., description="能力名称 (如 'VHF安全通告', '中程防空拦截')")
    engages: List[str] = Field(..., description="适配打击/管制的物理目标类型列表")
    pk: float = Field(..., ge=0.0, le=1.0, description="基准处置成功率/单发杀伤概率 Pk")
    soft: bool = Field(True, description="是否为软杀伤/非致命通信手段")
    # （防御层级 / 纵深梯次防御）：现代防御绝不是一锤子买卖，而是层层设卡
    layer: Literal["outer", "middle", "inner", "terminal"] = Field(
        ..., description="防御处置层级 (远界/中界/近界/末端)"
    )


class FeatureRule(_StrictModel):
    """特征消减与工况衰减规则"""

    condition: str = Field(..., description="触发条件表达式 (如 'rcs < 0.1', 'wave_height > 1.5')")
    degrade_factor: float = Field(..., ge=0.0, le=1.0, description="能力成功率/航速衰减系数")
    affected_capability: str = Field(..., description="受影响的能力名称")


class IntentPolicy(_StrictModel):
    """意图-处置行动策略规则"""

    intent_type: str = Field(..., description="意图枚举 (如 'benign', 'recon', 'attack')")
    policy_description: str = Field(..., description="处置策略策略指导原则说明")
    allowed_max_force: str = Field(..., description="允许采取的最大武力/处置等级")


class DefenseKnowledge(_StrictModel):
    """防御知识图谱 JSON 直传对象"""

    units: List[DefenseUnit] = Field(..., description="我方防御实体装备阵列")
    capabilities: List[CapabilitySpec] = Field(..., description="装备作战能力矩阵")
    feature_rules: List[FeatureRule] = Field(default_factory=list, description="战场工况衰减规则")
    intent_policies: List[IntentPolicy] = Field(default_factory=list, description="意图处置行动策略映射")


# ============ 内置常量（默认数据；文件模式可覆盖）============

DEFAULT_SCENARIO: dict = {
    "center": [0.0, 0.0],
    "name": "东海指挥区海防想定",
    "border_label": "领海基线",
    "enemy_side": "east",
    "assets": [
        {"name": "指挥中心", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "海底光缆禁锚区", "x": -6.0, "y": 9.0, "importance": 0.8, "alert_radius": 8.0},
        {"name": "港口", "x": 8.0, "y": -6.0, "importance": 0.6, "alert_radius": 8.0},
    ],
    "border": [
        [-20.0, -10.0], [-8.0, -7.0], [0.0, -6.0], [8.0, -7.0], [20.0, -10.0],
    ],
    "zones": [
        {"name": "核心禁区", "center": [0.0, 0.0], "radius": 10.0},
        {"name": "外围警戒带", "baseline": [[-22.0, 6.0], [22.0, 6.0]], "band_width": 5.0},
    ],
}

DEFAULT_DEFENSE_KNOWLEDGE: dict = {
    "units": [
        {"uid": "UNIT-CG-3102", "name": "海巡3102执法艇", "kind": "执法艇",
         "asset": "港口", "max_speed": 18.0, "magazine": 2},
        {"uid": "UNIT-CG-3108", "name": "海巡3108执法艇", "kind": "执法艇",
         "asset": "港口", "max_speed": 18.0, "magazine": 2},
        {"uid": "UNIT-UAV-01", "name": "侦察无人机分队", "kind": "无人机",
         "asset": "指挥中心", "max_speed": 30.0, "magazine": 6},
        {"uid": "UNIT-EW-01", "name": "电子干扰分队", "kind": "电子对抗",
         "asset": "指挥中心", "magazine": 4},
        {"uid": "UNIT-HQ9", "name": "红旗-9防空连", "kind": "防空单元",
         "asset": "指挥中心", "magazine": 8},
    ],
    "capabilities": [
        {"unit_uid": "UNIT-CG-3102", "capability_name": "VHF安全通告",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship"],
         "pk": 0.5, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-CG-3108", "capability_name": "舰艇抵近查证",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship"],
         "pk": 0.75, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-UAV-01", "capability_name": "光电侦察取证",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship",
                     "uav", "fighter", "aircraft", "missile", "submarine", "unknown"],
         "pk": 0.7, "soft": True, "layer": "outer"},
        {"unit_uid": "UNIT-EW-01", "capability_name": "电子干扰压制",
         "engages": ["uav", "fighter", "aircraft", "missile"],
         "pk": 0.65, "soft": True, "layer": "outer"},
        {"unit_uid": "UNIT-HQ9", "capability_name": "中程防空拦截",
         "engages": ["uav", "fighter", "aircraft", "missile"],
         "pk": 0.9, "soft": False, "layer": "outer"},
        {"unit_uid": "UNIT-HQ9", "capability_name": "近程防空拦截",
         "engages": ["uav", "fighter", "aircraft", "missile", "missile_boat"],
         "pk": 0.8, "soft": False, "layer": "middle"},
    ],
    "feature_rules": [
        {"condition": "rcs < 0.1", "degrade_factor": 0.8,
         "affected_capability": "中程防空拦截"},
        {"condition": "rcs < 0.1", "degrade_factor": 0.85,
         "affected_capability": "近程防空拦截"},
        {"condition": "wave_height > 1.5", "degrade_factor": 0.85,
         "affected_capability": "舰艇抵近查证"},
    ],
    "intent_policies": [
        {"intent_type": "benign", "policy_description": "保持例行跟踪监视，不做处置",
         "allowed_max_force": "跟踪监视"},
        {"intent_type": "recon", "policy_description": "先软杀伤警告驱离，视情升级查证",
         "allowed_max_force": "警告驱离"},
        {"intent_type": "feint", "policy_description": "保持戒备，预留拦截窗口不轻易开火",
         "allowed_max_force": "火力锁定"},
        {"intent_type": "attack", "policy_description": "全梯次拦截处置，软硬杀伤协同",
         "allowed_max_force": "硬杀伤"},
    ],
}

_ModelT = TypeVar("_ModelT", bound=BaseModel)


def _load_file_as_dict(path_str: str, model_cls: type[_ModelT], label: str) -> dict:
    """文件模式加载：.json / .yml / .yaml 按扩展名解析 → pydantic 校验 → dict。

    任何失败（文件缺失/IO 错/格式错/校验错）一律 RuntimeError——启动期
    fail-fast，绝不带病提供旧常量静默顶替（那会让运维误以为新配置已生效）。
    """
    path = Path(path_str)
    if not path.is_file():
        raise RuntimeError(f"{label} 数据文件不存在: {path.resolve()}")
    try:
        text = path.read_text(encoding="utf-8")
        raw: Any = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 —— 解析错误统一转启动失败
        raise RuntimeError(f"{label} 数据文件解析失败 ({path}): {e}") from e
    try:
        model = model_cls.model_validate(raw)
    except Exception as e:  # noqa: BLE001 —— pydantic 校验错误细节原样透出便于排障
        raise RuntimeError(f"{label} 数据文件校验失败 ({path}): {e}") from e
    logger.info("%s 数据文件加载成功: %s", label, path)
    return model.model_dump()


def _finalize(raw: dict, model_cls: type[_ModelT], label: str) -> dict:
    """常量/文件统一出口：pydantic 校验（常量漂移也在启动期暴露）→ dict 定稿。"""
    return model_cls.model_validate(raw).model_dump()


# ============ 模块加载即定稿（fail-fast：坏数据在 import 期爆，不带病上线）============

if settings.simulation_scenario_file:
    _scenario: dict = _load_file_as_dict(
        settings.simulation_scenario_file, Scenario, "想定"
    )
else:
    _scenario = _finalize(DEFAULT_SCENARIO, Scenario, "想定")

if settings.simulation_knowledge_file:
    _knowledge: dict = _load_file_as_dict(
        settings.simulation_knowledge_file, DefenseKnowledge, "知识库"
    )
else:
    _knowledge = _finalize(DEFAULT_DEFENSE_KNOWLEDGE, DefenseKnowledge, "知识库")


def get_scenario() -> dict:
    """当前生效想定（dict 深拷贝：调用方污染不影响真相源）。"""
    return copy.deepcopy(_scenario)


def get_knowledge() -> dict:
    """当前生效知识库（dict 深拷贝）。"""
    return copy.deepcopy(_knowledge)
