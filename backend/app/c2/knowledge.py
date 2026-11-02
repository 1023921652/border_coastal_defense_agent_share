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
SCENARIO_VERSION = "2026.11.04-1"
KNOWLEDGE_VERSION = "2026.11.04-1"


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

# 场景依据《无人装备跨域协同典型场景与年底演示方案》：南海重点管辖海域，
# 海警「1+1+1」编成（执法艇指挥母船 + M300 UAV + L30 USV）凌晨查缉无 AIS
# 走私快艇。时空压缩声明：文档初距 20km/流程 45min → 画布 ±20km/300 拍，
# 目标初距压缩至 ~8km、UAV 前出 ~10km（文档 15km）。
DEFAULT_SCENARIO: dict = {
    "center": [0.0, 0.0],
    "name": "南海重点管辖海域·无人装备跨域协同想定",
    "border_label": "领海线",
    # 海上执法场景无固定敌对方（目标是走私/违规船只），威胁方向不预设
    "enemy_side": None,
    "assets": [
        # 执法艇指挥位/被保护核心——「1+1+1」编成的指挥母船锚泊点
        {"name": "值班警戒锚地", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "海上油气平台", "x": -7.0, "y": 8.0, "importance": 0.8, "alert_radius": 8.0},
        {"name": "重点管辖航路枢纽", "x": 9.0, "y": 5.0, "importance": 0.6, "alert_radius": 8.0},
    ],
    # 领海线置于画布南缘：走私快艇自线外侧（南）向内侧（北）突防的叙事基准
    "border": [
        [-20.0, -10.0], [-8.0, -7.0], [0.0, -6.0], [8.0, -7.0], [20.0, -10.0],
    ],
    "zones": [
        # 名称含「禁航」→ 命中意图区域证据核心区关键词（operator 零改动达成
        # 闯区攻击证据）；覆盖要地群与锚地，目标航线穿越其南缘
        {"name": "领海禁航区", "center": [0.0, 4.0], "radius": 9.0},
        # 巡逻警戒带在禁航区南侧：目标航迹先穿带再入区，证据递进
        {"name": "海上巡逻警戒带", "baseline": [[-22.0, -4.0], [22.0, -4.0]], "band_width": 4.0},
    ],
}

# 「1+1+1」编成三装备（对齐文档平台编成表）：执法艇=指挥/通告/登检，
# UAV=红外搜索/成像查证/照明取证，USV=警告驱离/封堵/压缩/引导停船。
# magazine 语义重定义为「处置批次额度」（海上执法禁用武力，无弹药概念；
# 硬杀伤=直接处置行动：物理封堵/压缩/登检）。
DEFAULT_DEFENSE_KNOWLEDGE: dict = {
    "units": [
        # 海警执法艇（指挥母船）：23kn≈12m/s，4 个登检/通告处置批次
        {"uid": "UNIT-CG-01", "name": "海警执法艇", "kind": "执法艇",
         "asset": "值班警戒锚地", "max_speed": 12.0, "magazine": 4},
        # 舰载侦察无人机（大疆 M300 RTK·H20T 吊舱）：~82km/h≈23m/s
        {"uid": "UNIT-UAV-01", "name": "舰载侦察无人机", "kind": "无人机",
         "asset": "值班警戒锚地", "max_speed": 23.0, "magazine": 6},
        # 无人拦截艇（云洲 L30·光电转塔+声光警告器）：30kn≈15m/s
        {"uid": "UNIT-USV-01", "name": "无人拦截艇", "kind": "无人艇",
         "asset": "值班警戒锚地", "max_speed": 15.0, "magazine": 4},
    ],
    "capabilities": [
        # ---- 软杀伤（警告/查证/侦察，不扣批次额度）----
        # layer 语义执法化：outer 预警圈 / middle 处置圈 / inner 拦截圈 / terminal 接触圈
        {"unit_uid": "UNIT-UAV-01", "capability_name": "红外广域搜索",
         "engages": ["fishing", "cargo", "tanker", "patrol", "smuggling_boat"],
         "pk": 0.70, "soft": True, "layer": "outer"},
        {"unit_uid": "UNIT-UAV-01", "capability_name": "抵近成像侦察",
         "engages": ["smuggling_boat", "fishing", "cargo", "tanker", "patrol"],
         "pk": 0.80, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-UAV-01", "capability_name": "LED照明警告",
         "engages": ["smuggling_boat", "fishing"],
         "pk": 0.60, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-USV-01", "capability_name": "声光警告驱离",
         "engages": ["fishing", "cargo", "tanker", "patrol", "smuggling_boat"],
         "pk": 0.55, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-CG-01", "capability_name": "VHF双语通告",
         "engages": ["fishing", "cargo", "tanker", "patrol", "smuggling_boat"],
         "pk": 0.50, "soft": True, "layer": "middle"},
        # ---- 硬杀伤=直接处置行动（物理封堵/压缩/登检，扣批次额度）----
        {"unit_uid": "UNIT-USV-01", "capability_name": "航线封堵拦截",
         "engages": ["smuggling_boat", "fishing", "missile_boat"],
         "pk": 0.85, "soft": False, "layer": "middle"},
        {"unit_uid": "UNIT-USV-01", "capability_name": "S形航线压缩截停",
         "engages": ["smuggling_boat", "fishing"],
         "pk": 0.75, "soft": False, "layer": "inner"},
        {"unit_uid": "UNIT-USV-01", "capability_name": "引导停船管控",
         "engages": ["smuggling_boat", "fishing"],
         "pk": 0.80, "soft": False, "layer": "terminal"},
        {"unit_uid": "UNIT-CG-01", "capability_name": "登临检查",
         "engages": ["smuggling_boat", "fishing", "cargo"],
         "pk": 0.90, "soft": False, "layer": "terminal"},
    ],
    "feature_rules": [
        # 32 节≈16.5m/s 高速目标封堵难；小目标（15m 快艇 rcs 0.3）红外发现难
        {"condition": "speed > 15", "degrade_factor": 0.8,
         "affected_capability": "航线封堵拦截"},
        {"condition": "rcs < 0.5", "degrade_factor": 0.9,
         "affected_capability": "红外广域搜索"},
        {"condition": "speed > 10", "degrade_factor": 0.85,
         "affected_capability": "S形航线压缩截停"},
    ],
    "intent_policies": [
        # ROE 对齐文档：仅侦察警告、禁用武力、USV 保持 50m 安全距离——
        # allowed_max_force 为文案约束（不抑制算子硬处置），禁武语义由战术库
        # 与 coa 智能体 prompt 在 LLM 层承接
        {"intent_type": "benign",
         "policy_description": "跟踪监视取证，不升级处置",
         "allowed_max_force": "仅取证监视"},
        {"intent_type": "recon",
         "policy_description": "抵近查证+警告驱离（VHF 通告/声光警告），视情升级拦截",
         "allowed_max_force": "仅侦察警告"},
        {"intent_type": "feint",
         "policy_description": "航线封堵拦截，USV 保持 50m 安全距离，严禁碰撞",
         "allowed_max_force": "物理处置·禁用武力"},
        {"intent_type": "attack",
         "policy_description": "全面拦截引导停船+登临检查+通知增援，全程严禁使用武力",
         "allowed_max_force": "物理处置·禁用武力"},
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
