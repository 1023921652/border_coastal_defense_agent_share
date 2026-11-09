"""海防想定与防御知识库本地兜底数据（``app/c2`` 永久资产，不随 ``app/simulation`` 删除）。

模拟期经 ``GET /api/v1/c2/scenario|knowledge`` 分发给 ``app.c2.client``
拉取层；真实指控系统上线后 ``c2_base_url`` 改向真实系统，本模块转为指控系统
故障时的降级数据源（``aget_*`` 失败回退）。坐标/数据模式/历史说明段保留。

坐标系：以指挥所 (lon 121.62, lat 31.20) 为原点的局部笛卡尔平面，
x 向东、y 向北，单位 km；经纬度仅前端展示层使用，算子侧一律
消费 x/y。模拟器 x/y 换算基准（app/simulation/script.py 的 ORIGIN_LON/LAT）
须与本模块数据保持一致。

数据契约对齐 2026-11 规范 v2（operator app/schemas.py 镜像）：
- Zone 带 kind 6 枚举（圆：early_warning/identification/alert；带：
  territorial_sea/contiguous_zone/eez），几何形态由 kind 决定；
- Scenario 带 enemy_side（north/south）/border_label/name 缺省值；
- 知识库 units（kind hard|soft + domain + capabilities 引用字典键 +
  range_km/reaction_s/intercept_speed_mps/magazine/simultaneous）+
  capabilities 字典 + feature_rules（特征名→能力衰减映射）+
  intent_policies（意图 8 类→{intercept,soft,monitor,note}）。

数据模式：
- 常量模式（默认）：DEFAULT_* 内嵌常量，启动零外部依赖；
- 文件模式：SIMULATION_SCENARIO_FILE / SIMULATION_KNOWLEDGE_FILE 非空时
  启动期加载 YAML/JSON 文件，pydantic 校验失败 RuntimeError 拒绝启动
  （fail-fast，防带病上线）；成功打 INFO（版本 + 路径）。
  （配置项历史命名，由本模块消费；改名涉及 .env 迁移，保留。）

历史：真相源原在 operator（GET /v1/operators/scenario|knowledge 分发，backend
经 HTTP 拉取层消费）；后迁入 backend ``app/simulation/knowledge.py``；现随 c2
接口层永久化迁入本包——``app/simulation`` 整体下线时本模块保留。

消费契约：算子（operator generate_defense_plan）仍收 scenario/knowledge 参数——
无状态设计不变，数据由调用方（graph / coa 工具）从本模块取后传入。
"""
from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import settings

logger = logging.getLogger(__name__)

# 数据版本（人工递增；GET 分发信封与日志观测对齐用）
SCENARIO_VERSION = "2026.11.05-1"
KNOWLEDGE_VERSION = "2026.11.05-1"
TACTICS_VERSION = "2026.11.09-1"


# ============ 数据契约模型（extra=forbid，自 operator schemas 平移）============


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Asset(_StrictModel):
    """防护要地/核心保卫资产"""

    name: str = Field(..., description="要地名称 (如 '值班警戒锚地', '海上油气平台')，全局唯一")
    x: float = Field(..., description="要地 X 坐标 (km)")
    y: float = Field(..., description="要地 Y 坐标 (km)")
    importance: float = Field(..., ge=0.0, le=1.0, description="战略重要度权重 [0, 1]")
    alert_radius: float = Field(..., gt=0.0, description="防空/海防警戒触发半径 (km)")


# kind → (形态 circle|band, 中文标签)
_ZONE_KIND_INFO: Dict[str, tuple[str, str]] = {
    "early_warning": ("circle", "预警区"),
    "identification": ("circle", "识别区"),
    "alert": ("circle", "告警圈"),
    "territorial_sea": ("band", "领海"),
    "contiguous_zone": ("band", "毗连区"),
    "eez": ("band", "专属经济区"),
}


class Zone(_StrictModel):
    """防空/海防管控区域：kind 决定几何形态（圆/带二选一）"""

    name: str = Field(..., description="区域名称 (如 '领海禁航区', '海上巡逻警戒带')")
    kind: Literal[
        "early_warning", "identification", "alert",
        "territorial_sea", "contiguous_zone", "eez",
    ] = Field(..., description="区域类别枚举（6 种）")
    center: Optional[List[float]] = Field(
        None, min_length=2, max_length=2, description="圆形区域圆心 [x, y]"
    )
    radius: Optional[float] = Field(None, gt=0.0, description="圆形区域半径 (km)")
    baseline: Optional[List[List[float]]] = Field(
        None, min_length=2, description="带状区域基准线折线点集"
    )
    band_width: Optional[float] = Field(None, gt=0.0, description="带状区域缓冲带宽 (km)")

    @model_validator(mode="after")
    def _shape_match_kind(self) -> "Zone":
        """几何形态与 kind 匹配：圆 kind 须 center+radius 禁带参数、带 kind 反之。"""
        shape = _ZONE_KIND_INFO[self.kind][0]
        circle = self.center is not None and self.radius is not None
        band = self.baseline is not None and self.band_width is not None
        if shape == "circle" and not circle:
            raise ValueError(f"区域 {self.name!r} kind={self.kind} 为圆形区域，须提供 center+radius")
        if shape == "circle" and band:
            raise ValueError(f"区域 {self.name!r} kind={self.kind} 为圆形区域，不应提供 baseline/band_width")
        if shape == "band" and not band:
            raise ValueError(f"区域 {self.name!r} kind={self.kind} 为带状区域，须提供 baseline+band_width")
        if shape == "band" and circle:
            raise ValueError(f"区域 {self.name!r} kind={self.kind} 为带状区域，不应提供 center/radius")
        return self


class Scenario(_StrictModel):
    """全局想定上下文环境"""

    center: List[float] = Field(
        ..., min_length=2, max_length=2, description="坐标系原点 [x, y] (km)"
    )
    assets: List[Asset] = Field(..., description="防护要地列表（name 全局唯一）")
    border: List[List[float]] = Field(..., description="边境线/领海基线折线点集 [[x, y], ...]")
    zones: List[Zone] = Field(default_factory=list, description="防空/海防管控区域列表")
    name: str = Field("LLM 算子想定", description="想定名称")
    enemy_side: Literal["north", "south"] = Field(
        "north", description="敌方威胁来向（向心/背离基线方向修正用）"
    )
    border_label: str = Field("边境线（敌侧）", description="基线/国界名称")

    @model_validator(mode="after")
    def _border_and_assets(self) -> "Scenario":
        if len(self.border) < 2:
            raise ValueError("border 基线折线至少 2 个点")
        names = [a.name for a in self.assets]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"assets 要地名称须唯一，重复: {sorted(dup)}")
        return self


class DefenseUnit(_StrictModel):
    """防御装备实体（知识图谱 unit 节点）"""

    uid: str = Field(..., description="装备唯一编号 (如 'UNIT-CG-01')")
    name: str = Field(..., description="装备名称 (如 '海警执法艇', '无人拦截艇')")
    kind: Literal["hard", "soft"] = Field(..., description="硬杀伤 / 软杀伤")
    domain: Literal["air", "surface"] = Field(..., description="适战域（air/surface）")
    asset: str = Field(..., description="驻扎/依托要地名称（坐标经 scenario.assets 匹配）")
    capabilities: List[str] = Field(
        ..., min_length=1, description="具备的能力名列表（引 capabilities 字典键）"
    )
    range_km: float = Field(..., gt=0.0, description="作战半径 (km)")
    reaction_s: float = Field(..., ge=0.0, description="反应时间 (s)")
    intercept_speed_mps: float = Field(
        ..., ge=0.0, description="拦截弹/处置器平均速度 (m/s)；软杀伤恒 0（瞬时作用）"
    )
    magazine: int = Field(..., ge=-1, description="弹药/器材库存；-1 表示不限")
    simultaneous: int = Field(..., ge=1, description="同时交战通道数")


class CapabilitySpec(_StrictModel):
    """能力规格（capabilities 字典值：能力-目标匹配 + 杀伤概率 + 防御层级）"""

    label: str = Field(..., description="能力中文标签")
    engages: List[str] = Field(..., description="适配打击/管制的目标类型列表（14 枚举）")
    pk: float = Field(..., gt=0.0, le=1.0, description="基准单发杀伤/处置概率 Pk")
    soft: bool = Field(..., description="是否为软杀伤/非致命手段")
    layer: int = Field(..., ge=0, le=3, description="防御层级（0 软杀伤先导 / 1 远程 / 2 中程 / 3 末端）")


class FeatureRule(_StrictModel):
    """特征消减规则（feature_rules 字典值）"""

    label: str = Field(..., description="特征中文标签 (如 '低空掠海')")
    degrade: Dict[str, float] = Field(..., description="能力名 → 衰减系数映射 (0, 1]")


class IntentPolicy(_StrictModel):
    """意图-处置策略（intent_policies 字典值）"""

    intercept: bool = Field(..., description="是否允许硬杀伤拦截")
    soft: bool = Field(..., description="是否实施软杀伤（电磁压制/通告驱离等）")
    monitor: bool = Field(..., description="是否跟踪监视")
    note: str = Field(..., description="策略指导说明")


class DefenseKnowledge(_StrictModel):
    """防御知识图谱 JSON 直传对象"""

    units: List[DefenseUnit] = Field(..., description="我方防御装备实体阵列")
    capabilities: Dict[str, CapabilitySpec] = Field(..., description="能力规格字典 {能力名: 规格}")
    feature_rules: Dict[str, FeatureRule] = Field(default_factory=dict, description="特征消减规则字典")
    intent_policies: Dict[str, IntentPolicy] = Field(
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

# 场景依据《无人装备跨域协同典型场景与年底演示方案》：南海重点管辖海域，
# 海警「1+1+1」编成（执法艇指挥母船 + M300 UAV + L30 USV）凌晨查缉无 AIS
# 走私快艇。时空压缩声明：文档初距 20km/流程 45min → 画布 ±20km/300 拍，
# 目标初距压缩至 ~8km、UAV 前出 ~10km（文档 15km）。
DEFAULT_SCENARIO: dict = {
    "center": [0.0, 0.0],
    "name": "南海重点管辖海域·无人装备跨域协同想定",
    "border_label": "领海线",
    # 领海线置于画布南缘：走私快艇自南侧外侧向内侧（北）突防的叙事基准
    "enemy_side": "south",
    "assets": [
        # 执法艇指挥位/被保护核心——「1+1+1」编成的指挥母船锚泊点
        {"name": "值班警戒锚地", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "海上油气平台", "x": -7.0, "y": 8.0, "importance": 0.8, "alert_radius": 8.0},
        {"name": "重点管辖航路枢纽", "x": 9.0, "y": 5.0, "importance": 0.6, "alert_radius": 8.0},
    ],
    "border": [
        [-20.0, -10.0], [-8.0, -7.0], [0.0, -6.0], [8.0, -7.0], [20.0, -10.0],
    ],
    "zones": [
        # 领海禁航区（告警圈）：覆盖要地群与锚地，目标航线穿越其南缘——
        # kind=alert 命中 E3 海域剖面证据核心禁区档（闯区攻击证据）
        {"name": "领海禁航区", "kind": "alert", "center": [0.0, 4.0], "radius": 9.0},
        # 海上巡逻警戒带（毗连区）在禁航区南侧：目标航迹先穿带再入区，证据递进
        {"name": "海上巡逻警戒带", "kind": "contiguous_zone",
         "baseline": [[-22.0, -4.0], [22.0, -4.0]], "band_width": 4.0},
    ],
}

# 「1+1+1」编成三装备（对齐文档平台编成表）：执法艇=指挥/通告/登检，
# UAV=红外搜索/成像查证/照明取证，USV=警告驱离/封堵/压缩/引导停船。
# magazine 语义为「处置批次额度」（海上执法禁用武力，无弹药概念；
# 硬杀伤=直接处置行动：物理封堵/压缩/登检）。layer 执法化映射：
# 软手段（侦察/通告/警告）=0 软杀伤先导；封堵/压缩=2 中程；停船管控/
# 登临检查=3 末端（执法场景无远程火力，layer 1 空）。
DEFAULT_DEFENSE_KNOWLEDGE: dict = {
    "units": [
        # 海警执法艇（指挥母船）：23kn≈12m/s，登检/通告处置批次 4
        {"uid": "UNIT-CG-01", "name": "海警执法艇", "kind": "hard", "domain": "surface",
         "asset": "值班警戒锚地", "capabilities": ["VHF双语通告", "抵近引导", "登临检查"],
         "range_km": 12.0, "reaction_s": 120.0, "intercept_speed_mps": 12.0,
         "magazine": 4, "simultaneous": 2},
        # 舰载侦察无人机（大疆 M300 RTK·H20T 吊舱）：~82km/h≈23m/s，软杀伤瞬时
        {"uid": "UNIT-UAV-01", "name": "舰载侦察无人机", "kind": "soft", "domain": "air",
         "asset": "值班警戒锚地", "capabilities": ["红外广域搜索", "抵近成像侦察", "LED照明警告"],
         "range_km": 15.0, "reaction_s": 30.0, "intercept_speed_mps": 0.0,
         "magazine": 6, "simultaneous": 2},
        # 无人拦截艇（云洲 L30·光电转塔+声光警告器）：30kn≈15m/s
        {"uid": "UNIT-USV-01", "name": "无人拦截艇", "kind": "hard", "domain": "surface",
         "asset": "值班警戒锚地",
         "capabilities": ["声光警告驱离", "航线封堵拦截", "S形航线压缩截停", "引导停船管控"],
         "range_km": 8.0, "reaction_s": 60.0, "intercept_speed_mps": 15.0,
         "magazine": 4, "simultaneous": 2},
    ],
    "capabilities": {
        # ---- 软杀伤（警告/查证/侦察，layer 0 先导）----
        "红外广域搜索": {
            "label": "红外广域搜索",
            "engages": ["armed_fishing", "merchant", "missile_boat", "destroyer", "survey_ship"],
            "pk": 0.70, "soft": True, "layer": 0},
        "抵近成像侦察": {
            "label": "抵近成像侦察",
            "engages": ["armed_fishing", "merchant", "destroyer", "survey_ship"],
            "pk": 0.80, "soft": True, "layer": 0},
        "LED照明警告": {
            "label": "LED照明警告",
            "engages": ["armed_fishing", "merchant"],
            "pk": 0.60, "soft": True, "layer": 0},
        "声光警告驱离": {
            "label": "声光警告驱离",
            "engages": ["armed_fishing", "merchant", "missile_boat", "destroyer", "survey_ship"],
            "pk": 0.55, "soft": True, "layer": 0},
        "VHF双语通告": {
            "label": "VHF双语通告",
            "engages": ["armed_fishing", "merchant", "missile_boat", "destroyer", "survey_ship"],
            "pk": 0.50, "soft": True, "layer": 0},
        "抵近引导": {
            "label": "抵近引导",
            "engages": ["armed_fishing", "merchant"],
            "pk": 0.70, "soft": True, "layer": 0},
        # ---- 硬杀伤=直接处置行动（物理封堵/压缩/登检，扣批次额度）----
        "航线封堵拦截": {
            "label": "航线封堵拦截",
            "engages": ["armed_fishing", "missile_boat", "merchant"],
            "pk": 0.85, "soft": False, "layer": 2},
        "S形航线压缩截停": {
            "label": "S形航线压缩截停",
            "engages": ["armed_fishing", "merchant"],
            "pk": 0.75, "soft": False, "layer": 2},
        "引导停船管控": {
            "label": "引导停船管控",
            "engages": ["armed_fishing", "merchant"],
            "pk": 0.80, "soft": False, "layer": 3},
        "登临检查": {
            "label": "登临检查",
            "engages": ["armed_fishing", "merchant"],
            "pk": 0.90, "soft": False, "layer": 3},
    },
    # 特征衰减：键名对齐 operator 特征判定（低空掠海=surface 速度>40km/h、
    # 隐身目标=rcs<0.1、蛇形机动=snake/erratic、高速突防=surface>60km/h）
    "feature_rules": {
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
    # 安全距离——禁武语义由 note 文案与 coa 智能体 prompt 在 LLM 层承接）
    "intent_policies": {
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

# ============ 战术库（处置指令战术关联目录，独立于 DefenseKnowledge）============

# 战术条目带稳定 tactic_id（T01~T12，插入/删除条目时新增 id 不复用旧号——
# 落库的 tactic_ids 与历史数据稳定性依赖它）。原真相源在
# coa_agent/tactics.py，2026-11 迁入本模块统一分发（GET /api/v1/c2/tactics），
# coa_agent 经本地 get_tactics() 引用。刻意不并入 DefenseKnowledge /
# get_knowledge()：该字典随请求直传 operator generate_defense_plan
# （extra=forbid），混入 tactics 键会被算子 422 拒绝。
#
# 评审联动：知识库装备/能力升级（KNOWLEDGE_VERSION 递增）时本库须同步
# 评审——detail 中的 Pk/衰减系数/engages 与 knowledge 数据保持事实一致。
COA_TACTICS: List[dict[str, str]] = [
    {
        "tactic_id": "T01",
        "title": "红外广域搜索确认",
        "detail": (
            "舰载侦察无人机（M300 RTK·H20T 吊舱，作用距离15km、反应30s）"
            "在预警区执行红外广域搜索（软杀伤·Pk0.70；rcs<0.1 隐身小目标"
            "衰减×0.9→0.63）。对无AIS、雷达难发现的武装渔船/导弹快艇等海面"
            "小目标：凌晨/夜间以H20T红外通道约4km远距发现热源，先敌发现、"
            "补盲舰载雷达；输出目标初始位置与航向，引导编成转入抵近查证"
            "（衔接T02）。"
        ),
    },
    {
        "tactic_id": "T02",
        "title": "抵近成像查证",
        "detail": (
            "舰载侦察无人机（M300 RTK·H20T 吊舱，反应30s、作用距离15km）执行"
            "抵近成像侦察（软杀伤·Pk0.80），适用武装渔船/商船等海面可疑船只。"
            "对广域搜索（T01）发现的目标：下降至100~150m航高、抵近至约500m，"
            "EO可见光+激光测距成像，固定船号/外形/搭载物证据并输出查证结论；"
            "查证结论是后续拦截与登临检查的执法前提（衔接T06/T09）。"
        ),
    },
    {
        "tactic_id": "T03",
        "title": "LED照明警告",
        "detail": (
            "舰载侦察无人机（M300 RTK·H20T 吊舱，反应30s）执行LED照明警告"
            "（软杀伤·Pk0.60，适用武装渔船/商船）。对夜间拒不停船目标：LED"
            "补光照射船头实施警示，同时空中持续取证固定拒不停船事实；与无人"
            "拦截艇声光警告（T05）构成空海双层警告，警告未果转入硬拦截（T06）。"
        ),
    },
    {
        "tactic_id": "T04",
        "title": "VHF双语通告",
        "detail": (
            "海警执法艇（23节≈12m/s、反应120s、作用距离12km）执行VHF双语通告"
            "（软杀伤·Pk0.50，适用全部海面目标类型）。对查证/拦截中目标：VHF 16"
            "频道中英双语通告「中国海警，立即停船接受检查」，宣示管辖并留存"
            "通告记录；作为拦截处置链的法定告知程序，与声光警告（T05）共同"
            "构成停船要求的完整证据链。"
        ),
    },
    {
        "tactic_id": "T05",
        "title": "声光警告驱离",
        "detail": (
            "无人拦截艇（云洲L30·声光警告器，30节≈15m/s、反应60s）执行声光"
            "警告驱离（软杀伤·Pk0.55，适用武装渔船/导弹快艇等海面目标）。对"
            "VHF通告（T04）后仍未停船的目标：高音喇叭+警示灯警告重复3次、每次"
            "间隔30s，全程录像取证；为软警告末环，警告生效则目标减速待命，"
            "未果转入硬拦截（T06）。"
        ),
    },
    {
        "tactic_id": "T06",
        "title": "航线封堵拦截",
        "detail": (
            "无人拦截艇（云洲L30，30节≈15m/s、反应60s、航程8km）执行航线封堵"
            "拦截（硬杀伤·Pk0.85；目标高速突防>60km/h衰减×0.7→0.60、低空掠海"
            ">40km/h×0.8→0.68、蛇形机动×0.85→0.72）。对逃逸/突防的武装渔船、"
            "导弹快艇：机动至目标航线前方约500m、约30°夹角对向封堵，迫其减速"
            "改向；为拦截处置链硬拦截首环（封堵→压缩→停船→登检），全程保持"
            "50m安全距离（ROE）。"
        ),
    },
    {
        "tactic_id": "T07",
        "title": "S形航线压缩截停",
        "detail": (
            "无人拦截艇（云洲L30，30节≈15m/s、反应60s）执行S形航线压缩截停"
            "（硬杀伤·Pk0.75；目标低空掠海>40km/h衰减×0.85→0.64），适用武装"
            "渔船/商船。对封堵（T06）后仍航行的目标：S形机动逐次压缩航道、每次"
            "约50m，迫其减速转向失去逃逸空间；为拦截处置链第二硬环（封堵→压缩"
            "→停船→登检），全程录像取证并保持50m安全距离（ROE）。"
        ),
    },
    {
        "tactic_id": "T08",
        "title": "引导停船管控",
        "detail": (
            "无人拦截艇（云洲L30，30节≈15m/s）执行引导停船管控（硬杀伤·"
            "Pk0.80，适用武装渔船/商船）。对压缩截停或已减速/停船目标：引导至"
            "指定停船位，保持50m安全距离（ROE）环绕监控待命，防止目标再次启动"
            "逃逸；为拦截处置链第三硬环（封堵→压缩→停船→登检），占位控制为"
            "执法艇登临检查（T09）创造安全条件。"
        ),
    },
    {
        "tactic_id": "T09",
        "title": "登临检查执法",
        "detail": (
            "海警执法艇（23节≈12m/s、反应120s、登检批次4）执行登临检查（硬"
            "杀伤·Pk0.90，适用武装渔船/商船）。对已受控停船目标：抵近靠帮、"
            "执法小组登检核查证件与搭载物、人员回收，无人拦截艇转外围警戒；"
            "为拦截处置链末端环节（封堵→压缩→停船→登检），查证—取证—登检"
            "执法闭环的收口行动。"
        ),
    },
    {
        "tactic_id": "T10",
        "title": "双视角同步取证",
        "detail": (
            "协同战术·全程取证：舰载侦察无人机俯视视角+无人拦截艇光电转塔侧视"
            "视角同步取证（PTP时间对齐<1ms），覆盖查证/警告/拦截/登检各阶段。"
            "行动要领：双平台交叉锁定目标，生成视频+照片+时间线+态势数据四维"
            "证据包并数字签名；产出满足执法证据链完整性要求的成套证据，为登检"
            "处置（T09）与后续司法程序提供支撑。"
        ),
    },
    {
        "tactic_id": "T11",
        "title": "目标逃逸追击封堵",
        "detail": (
            "协同战术·异常分支（目标加速逃逸）：舰载侦察无人机持续跟踪并预测"
            "逃逸路线回传（软·侦察引导）；无人拦截艇加速追击压缩距离（硬·最高"
            "15m/s）；海警执法艇前出协同封堵合围（硬·12m/s、反应120s）。三平台"
            "重规划拦截航线时保持相互50m安全距离（ROE），合围圈由指挥所统一"
            "解算下发。"
        ),
    },
    {
        "tactic_id": "T12",
        "title": "冲撞与威胁升级规避",
        "detail": (
            "协同战术·异常分支合并处置：目标冲撞→无人拦截艇紧急规避、无人机"
            "俯冲警告并记录冲撞证据；目标人员持械→无人机拉高至500m外监视、"
            "无人艇后撤100m外等待增援（严禁主动接触）；目标抛投货物→红外追踪"
            "标记落水点并通知打捞取证。全程严禁使用武力（ROE），威胁升级时由"
            "指挥所上报请求增援。"
        ),
    },
]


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


def get_tactics() -> list[dict]:
    """战术库条目列表（深拷贝；含 tactic_id/title/detail）。

    刻意独立于 get_knowledge()——知识库字典随请求直传 operator
    generate_defense_plan（extra=forbid），战术目录不得混入。
    """
    return copy.deepcopy(COA_TACTICS)
