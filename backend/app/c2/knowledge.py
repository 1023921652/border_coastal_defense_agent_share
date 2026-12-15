"""海防想定与防御知识库本地兜底数据（``app/c2`` 永久资产，不随 ``app/simulation`` 删除）。

模拟期经 ``GET /api/v1/c2/scenario|knowledge`` 分发给 ``app.c2.client``
拉取层；真实指控系统上线后 ``c2_base_url`` 改向真实系统，本模块转为指控系统
故障时的降级数据源（``aget_*`` 失败回退）。坐标/数据模式/历史说明段保留。

坐标系（接口文档 V1.0 1.1 全局约定）：**经纬度（度）**——assets/zones 一律
多边形顶点集（≥3 点）、border 折线 ≥2 点；单位：距离 m、速度 m/s。旧局部
km 笛卡尔平面已退役；内置常量由 km 平面基准（原点指挥所 121.62/31.20）
确定性换算生成，换算基准与 ``app/simulation/script.py`` 的 ORIGIN_LON/LAT
保持一致（同一投影常数）。

数据契约对齐接口文档 V1.0（operator app/schemas.py 镜像）：
- Scenario 带 name/enemySide(north|south)/borderLabel/border；Asset 多边形
  ``assetsCoordinates``（x/y/alert_radius 删——警戒圈语义由 zones(alert)
  承接）；Zone 多边形 ``zonesCoordinates``（kind 6 枚举，圆/带二分退役）；
- 知识库 units（kind hard|soft + domain air|surface + capabilities 引用字典键 +
  range(m)/reaction(s)/interceptSpeed(m/s)/magazine(-1 不限)/simultaneous）+
  capabilities 字典（engages 收窄 uav/boat 两值）+ featureRules（特征名→
  能力衰减映射）+ intentPolicies（意图 8 类→{intercept,soft,monitor,note}）。

与 operator 内置知识库（``operator/data/knowledge/``）同源：三装备数值/
capabilities/featureRules/intentPolicies 逐字段一致——真实指控故障回退
本地兜底时算子行为不漂移。

数据模式：
- 常量模式（默认）：DEFAULT_* 内嵌常量，启动零外部依赖；
- 文件模式：SIMULATION_SCENARIO_FILE / SIMULATION_KNOWLEDGE_FILE 非空时
  启动期加载 YAML/JSON 文件，pydantic 校验失败 RuntimeError 拒绝启动
  （fail-fast，防带病上线）；成功打 INFO（版本 + 路径）。
  （配置项历史命名，由本模块消费；改名涉及 .env 迁移，保留。）

历史：真相源原在 operator（GET /v1/operators/scenario|knowledge 分发，backend
经 HTTP 拉取层消费）；后迁入 backend ``app/simulation/knowledge.py``；现随 c2
接口层永久化迁入本包——``app/simulation`` 整体下线时本模块保留。
战术库（COA_TACTICS T01~T12）已随 V1.0 契约整体退役（coa-result 直推算子
方案原文，LLM 润色链与战术关联校验删除），勿在此复活。

消费契约：算子（operator generate_defense_plan）仍收 scenario/knowledge 参数——
无状态设计不变，数据由调用方（graph / coa 工具）从本模块取后传入。
"""
from __future__ import annotations

import copy
import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import settings

logger = logging.getLogger(__name__)

# 数据版本（人工递增；GET 分发信封与日志观测对齐用）
SCENARIO_VERSION = "2026.11.20-1"
KNOWLEDGE_VERSION = "2026.11.20-1"


# ============ 数据契约模型（extra=forbid，自 operator schemas 平移）============


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_lonlat_points(points: List[List[float]], label: str) -> None:
    """经纬度点集共性校验：每点恰为 [longitude, latitude] 且数值域合规。"""
    for i, pt in enumerate(points):
        if len(pt) != 2:
            raise ValueError(f"{label} 第 {i} 个点须为 [longitude, latitude] 二元数组")
        lon, lat = pt[0], pt[1]
        if not (-180.0 <= lon <= 180.0):
            raise ValueError(f"{label} 第 {i} 个点经度越界（±180）: {lon}")
        if not (-90.0 <= lat <= 90.0):
            raise ValueError(f"{label} 第 {i} 个点纬度越界（±90）: {lat}")


class Asset(_StrictModel):
    """防护要地/核心保卫资产（多边形边界）"""

    name: str = Field(..., min_length=1, description="要地名称 (如 '值班警戒锚地')，全局唯一")
    assetsCoordinates: List[List[float]] = Field(
        ..., min_length=3, description="要地多边形边界顶点集 [[lon, lat], ...]（≥3 点）"
    )
    importance: float = Field(..., ge=0.0, le=1.0, description="战略重要度权重 [0, 1]")

    @model_validator(mode="after")
    def _points_valid(self) -> "Asset":
        _check_lonlat_points(self.assetsCoordinates, f"要地 {self.name!r} assetsCoordinates")
        return self


class Zone(_StrictModel):
    """防空/海防管控区域（多边形边界；kind 决定深度优先级，几何统一多边形）"""

    name: str = Field(..., min_length=1, description="区域名称 (如 '领海禁航区', '海上巡逻警戒带')")
    kind: Literal[
        "early_warning", "identification", "alert",
        "territorial_sea", "contiguous_zone", "eez",
    ] = Field(..., description="区域类别枚举（6 种）")
    zonesCoordinates: List[List[float]] = Field(
        ..., min_length=3, description="区域多边形边界顶点集 [[lon, lat], ...]（≥3 点）"
    )

    @model_validator(mode="after")
    def _points_valid(self) -> "Zone":
        _check_lonlat_points(self.zonesCoordinates, f"区域 {self.name!r} zonesCoordinates")
        return self


class Scenario(_StrictModel):
    """全局想定上下文环境（经纬度多边形；投影原点由算子从 assets 质心推导）"""

    name: str = Field("海防想定", description="想定名称，缺省「海防想定」")
    enemySide: Literal["north", "south"] = Field(
        "north", description="敌方威胁来向（向心/背离基线方向修正用）"
    )
    borderLabel: str = Field("领海基线", description="基线/国界名称")
    border: List[List[float]] = Field(
        ..., description="边境线/领海基线折线点集 [[lon, lat], ...]（空=无基线；非空时 ≥2 点）"
    )
    assets: List[Asset] = Field(..., description="防护要地列表（name 全局唯一）")
    zones: List[Zone] = Field(default_factory=list, description="防空/海防管控区域列表")

    @model_validator(mode="after")
    def _border_and_assets(self) -> "Scenario":
        # 空 [] 放行（「指控端未提供基线」合法语义，与 operator 侧契约镜像）
        if 0 < len(self.border) < 2:
            raise ValueError("border 基线折线非空时至少 2 个点")
        _check_lonlat_points(self.border, "border")
        names = [a.name for a in self.assets]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"assets 要地名称须唯一，重复: {sorted(dup)}")
        return self


class DefenseUnit(_StrictModel):
    """防御装备实体（知识图谱 unit 节点；range 单位 m，域 air|surface）"""

    uid: str = Field(..., min_length=1, description="装备唯一编号 (如 'UNIT-CG-01')")
    name: str = Field(..., min_length=1, description="装备名称 (如 '海警执法艇')")
    kind: Literal["hard", "soft"] = Field(..., description="硬杀伤 / 软杀伤")
    domain: Literal["air", "surface"] = Field(..., description="适战域（air/surface）")
    asset: str = Field(..., description="驻扎/依托要地名称（坐标经 scenario.assets 匹配）")
    capabilities: List[str] = Field(..., min_length=1, description="具备的能力名列表（引 capabilities 字典键）")
    range: float = Field(..., gt=0.0, description="交战范围 (m)")
    reaction: float = Field(..., ge=0.0, description="反应时间 (s)")
    interceptSpeed: float = Field(
        ..., ge=0.0, description="拦截弹/处置器平均速度 (m/s)；软杀伤恒 0（瞬时作用）"
    )
    magazine: int = Field(..., ge=-1, description="弹药/器材库存；-1 表示不限")
    simultaneous: int = Field(..., ge=1, description="同时交战通道数")


class CapabilitySpec(_StrictModel):
    """能力规格（capabilities 字典值：能力-目标匹配 + 杀伤概率 + 防御层级）"""

    label: str = Field(..., min_length=1, description="能力中文标签")
    engages: List[Literal["uav", "boat"]] = Field(
        ..., description="适配打击/管制的目标类型列表（uav/boat 两值）"
    )
    pk: float = Field(..., gt=0.0, le=1.0, description="基准单发杀伤/处置概率 Pk")
    soft: bool = Field(..., description="是否为软杀伤/非致命手段")
    layer: int = Field(..., ge=0, le=3, description="防御层级（0 软杀伤先导 / 1 远程 / 2 中程 / 3 末端）")


class FeatureRule(_StrictModel):
    """特征消减规则（featureRules 字典值）"""

    label: str = Field(..., min_length=1, description="特征中文标签 (如 '低空掠海')")
    degrade: Dict[str, float] = Field(..., description="能力名 → 衰减系数映射 (0, 1]")


class IntentPolicy(_StrictModel):
    """意图-处置策略（intentPolicies 字典值）"""

    intercept: bool = Field(..., description="是否允许硬杀伤拦截")
    soft: bool = Field(..., description="是否实施软杀伤（电磁压制/通告驱离等）")
    monitor: bool = Field(..., description="是否跟踪监视")
    note: str = Field(..., description="策略指导说明")


class DefenseKnowledge(_StrictModel):
    """防御知识图谱 JSON 直传对象（operator generate_defense_plan knowledge 参数）"""

    units: List[DefenseUnit] = Field(..., description="我方防御装备实体阵列")
    capabilities: Dict[str, CapabilitySpec] = Field(..., description="能力规格字典 {能力名: 规格}")
    featureRules: Dict[str, FeatureRule] = Field(default_factory=dict, description="特征消减规则字典")
    intentPolicies: Dict[str, IntentPolicy] = Field(
        default_factory=dict, description="意图处置策略字典 {意图8类: 策略}"
    )

    @model_validator(mode="after")
    def _refs_consistent(self) -> "DefenseKnowledge":
        for u in self.units:
            for cap in u.capabilities:
                if cap not in self.capabilities:
                    raise ValueError(f"装备 {u.uid!r} 能力 {cap!r} 未在 capabilities 字典中定义")
        return self


# ============ 内置常量（默认数据；文件模式可覆盖）============

# ---- km 平面 → 经纬度确定性换算（与 app/simulation/script.py 同一投影常数）----

_ORIGIN_LON = 121.62
_ORIGIN_LAT = 31.20
_M_PER_DEG = 111320.0                       # 纬度每度米数
_COS_LAT = math.cos(math.radians(31.20))    # 本纬度圈经度收缩系数


def _km_to_lonlat(x_km: float, y_km: float) -> list[float]:
    """局部平面（x 东 y 北 km）→ [longitude, latitude]（6 位小数）。"""
    lon = _ORIGIN_LON + x_km * 1000.0 / (_M_PER_DEG * _COS_LAT)
    lat = _ORIGIN_LAT + y_km * 1000.0 / _M_PER_DEG
    return [round(lon, 6), round(lat, 6)]


def _circle_vertices(center_xy: tuple[float, float], radius_km: float, n: int = 32) -> list[list[float]]:
    """圆 → n 顶点多边形（旧圆形态 zone 的多边形化基准，32 顶点足够平滑）。"""
    cx, cy = center_xy
    return [
        _km_to_lonlat(cx + radius_km * math.cos(2 * math.pi * i / n),
                      cy + radius_km * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def _band_vertices(baseline_xy: list[list[float]], width_km: float) -> list[list[float]]:
    """带 → 矩形多边形（旧带形态 zone 的多边形化基准：baseline 两侧各 width/2）。

    仅支持旧契约的两点直线 baseline（内置常量全部如此；文件模式的多边形
    数据直接给顶点不经本函数）。
    """
    (x1, y1), (x2, y2) = baseline_xy
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    # 单位法向量（垂直于 baseline 方向）
    nx, ny = -dy / length, dx / length
    half = width_km / 2.0
    return [
        _km_to_lonlat(x1 + nx * half, y1 + ny * half),
        _km_to_lonlat(x2 + nx * half, y2 + ny * half),
        _km_to_lonlat(x2 - nx * half, y2 - ny * half),
        _km_to_lonlat(x1 - nx * half, y1 - ny * half),
    ]


# 场景依据《无人装备跨域协同典型场景与年底演示方案》：南海重点管辖海域，
# 海警「1+1+1」编成（执法艇指挥母船 + M300 UAV + L30 USV）凌晨查缉无 AIS
# 走私快艇。时空压缩声明：文档初距 20km/流程 45min → 画布 ±20km/300 拍，
# 目标初距压缩至 ~8km、UAV 前出 ~10km（文档 15km）。
DEFAULT_SCENARIO: dict = {
    "name": "南海重点管辖海域·无人装备跨域协同想定",
    # 走私快艇自南侧外侧向内侧（北）突防的叙事基准
    "enemySide": "south",
    "borderLabel": "领海线",
    # 要地多边形：点要地 → 小圆多边形（16 顶点代表要地范围，中心/半径为
    # 旧 km 平面点位；importance 承接旧权重）
    "assets": [
        {"name": "值班警戒锚地",
         "assetsCoordinates": _circle_vertices((0.0, 0.0), 1.5, 16),
         "importance": 1.0},
        {"name": "海上油气平台",
         "assetsCoordinates": _circle_vertices((-7.0, 8.0), 1.0, 16),
         "importance": 0.8},
        {"name": "重点管辖航路枢纽",
         "assetsCoordinates": _circle_vertices((9.0, 5.0), 1.2, 16),
         "importance": 0.6},
    ],
    # 领海线置于画布南缘（旧 km 折线逐点换算）
    "border": [
        _km_to_lonlat(-20.0, -10.0), _km_to_lonlat(-8.0, -7.0),
        _km_to_lonlat(0.0, -6.0), _km_to_lonlat(8.0, -7.0),
        _km_to_lonlat(20.0, -10.0),
    ],
    "zones": [
        # 领海禁航区（旧圆 center(0,4) r9 → 32 顶点多边形）：覆盖要地群与
        # 锚地，目标航线穿越其南缘——kind=alert 命中 E3 海域剖面证据核心
        # 禁区档（闯区攻击证据）
        {"name": "领海禁航区", "kind": "alert",
         "zonesCoordinates": _circle_vertices((0.0, 4.0), 9.0)},
        # 海上巡逻警戒带（旧带 baseline y=-4 宽 4 → 矩形）：在禁航区南侧，
        # 目标航迹先穿带再入区，证据递进
        {"name": "海上巡逻警戒带", "kind": "contiguous_zone",
         "zonesCoordinates": _band_vertices([[-22.0, -4.0], [22.0, -4.0]], 4.0)},
    ],
}

# 「1+1+1」编成三装备（对齐文档平台编成表；与 operator/data/knowledge/
# units.json 同源——range 单位 m）：执法艇=指挥/通告/登检，UAV=红外搜索/
# 成像查证/照明取证，USV=警告驱离/封堵/压缩/引导停船。
# magazine 语义为「处置批次额度」（海上执法禁用武力，无弹药概念；
# 硬杀伤=直接处置行动：物理封堵/压缩/登检）。layer 执法化映射：
# 软手段（侦察/通告/警告）=0 软杀伤先导；封堵/压缩=2 中程；停船管控/
# 登临检查=3 末端（执法场景无远程火力，layer 1 空）。
DEFAULT_DEFENSE_KNOWLEDGE: dict = {
    "units": [
        # 海警执法艇（指挥母船）：23kn≈12m/s，登检/通告处置批次 4
        {"uid": "UNIT-CG-01", "name": "海警执法艇", "kind": "hard", "domain": "surface",
         "asset": "值班警戒锚地", "capabilities": ["VHF双语通告", "抵近引导", "登临检查"],
         "range": 12000.0, "reaction": 120.0, "interceptSpeed": 12.0,
         "magazine": 4, "simultaneous": 2},
        # 舰载侦察无人机（大疆 M300 RTK·H20T 吊舱）：~82km/h≈23m/s，软杀伤瞬时
        {"uid": "UNIT-UAV-01", "name": "舰载侦察无人机", "kind": "soft", "domain": "air",
         "asset": "值班警戒锚地", "capabilities": ["红外广域搜索", "抵近成像侦察", "LED照明警告"],
         "range": 15000.0, "reaction": 30.0, "interceptSpeed": 0.0,
         "magazine": 6, "simultaneous": 2},
        # 无人拦截艇（云洲 L30·光电转塔+声光警告器）：30kn≈15m/s
        {"uid": "UNIT-USV-01", "name": "无人拦截艇", "kind": "hard", "domain": "surface",
         "asset": "值班警戒锚地",
         "capabilities": ["声光警告驱离", "航线封堵拦截", "S形航线压缩截停", "引导停船管控"],
         "range": 8000.0, "reaction": 60.0, "interceptSpeed": 15.0,
         "magazine": 4, "simultaneous": 2},
    ],
    "capabilities": {
        # ---- 软杀伤（警告/查证/侦察，layer 0 先导）----
        "红外广域搜索": {
            "label": "红外广域搜索",
            "engages": ["uav", "boat"],
            "pk": 0.70, "soft": True, "layer": 0},
        "抵近成像侦察": {
            "label": "抵近成像侦察",
            "engages": ["uav", "boat"],
            "pk": 0.80, "soft": True, "layer": 0},
        "LED照明警告": {
            "label": "LED照明警告",
            "engages": ["boat"],
            "pk": 0.60, "soft": True, "layer": 0},
        "声光警告驱离": {
            "label": "声光警告驱离",
            "engages": ["boat"],
            "pk": 0.55, "soft": True, "layer": 0},
        "VHF双语通告": {
            "label": "VHF双语通告",
            "engages": ["boat"],
            "pk": 0.50, "soft": True, "layer": 0},
        "抵近引导": {
            "label": "抵近引导",
            "engages": ["boat"],
            "pk": 0.70, "soft": True, "layer": 0},
        # ---- 硬杀伤=直接处置行动（物理封堵/压缩/登检，扣批次额度）----
        "航线封堵拦截": {
            "label": "航线封堵拦截",
            "engages": ["boat"],
            "pk": 0.85, "soft": False, "layer": 2},
        "S形航线压缩截停": {
            "label": "S形航线压缩截停",
            "engages": ["boat"],
            "pk": 0.75, "soft": False, "layer": 2},
        "引导停船管控": {
            "label": "引导停船管控",
            "engages": ["boat"],
            "pk": 0.80, "soft": False, "layer": 3},
        "登临检查": {
            "label": "登临检查",
            "engages": ["boat"],
            "pk": 0.90, "soft": False, "layer": 3},
    },
    # 特征衰减：键名对齐 operator 特征判定（超低空突防/低空掠海/蛇形机动/
    # 高速突防/隐身目标 5 种；系数与 operator 内置库一致）
    "featureRules": {
        "低空掠海": {
            "label": "低空掠海高速突击",
            "degrade": {"航线封堵拦截": 0.8, "S形航线压缩截停": 0.85}},
        "高速突防": {
            "label": "高速突防",
            "degrade": {"航线封堵拦截": 0.7}},
        "蛇形机动": {
            "label": "蛇形机动规避",
            "degrade": {"航线封堵拦截": 0.85}},
        "隐身目标": {
            "label": "小雷达截面目标",
            "degrade": {"红外广域搜索": 0.9}},
    },
    # 意图处置策略 8 类（ROE 对齐文档：仅侦察警告、禁用武力、USV 保持 50m
    # 安全距离——禁武语义由 note 文案承接）
    "intentPolicies": {
        "normal_transit": {"intercept": False, "soft": False, "monitor": True,
                           "note": "正常通行目标：持续监视取证，不升级处置"},
        "patrol": {"intercept": False, "soft": False, "monitor": True,
                   "note": "例行巡逻目标：仅监视，不暴露处置编队"},
        "recon": {"intercept": False, "soft": True, "monitor": True,
                  "note": "侦察征候：VHF 通告查证+声光警告，全程禁用武力"},
        "approach": {"intercept": True, "soft": True, "monitor": True,
                     "note": "持续逼近要地：警告驱离+前置封堵，保持 50m 安全距离"},
        "shadowing": {"intercept": False, "soft": True, "monitor": True,
                      "note": "跟踪监视征候：取证监视+VHF 通告查证"},
        "evading": {"intercept": True, "soft": True, "monitor": True,
                    "note": "规避逃逸：航线压缩截停，严禁碰撞"},
        "suspicious": {"intercept": True, "soft": True, "monitor": True,
                       "note": "可疑活动（疑似走私）：封堵拦截+引导停船检查"},
        "confrontation": {"intercept": True, "soft": True, "monitor": True,
                          "note": "对抗活动：全面拦截+登临检查+通知增援，全程严禁使用武力"},
    },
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
