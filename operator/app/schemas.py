"""四算子请求/响应契约（backend ↔ operator 的 HTTP 边界 schema）——2026-11 规范 v2。

全部 extra="forbid"：字段拼错立刻 400 暴露，不静默吞。
坐标系约定：局部笛卡尔平面（x 东 km、y 北 km，指挥所/想定中心为原点）；
track 点单位——t(s 相对想定起始)、alt(km)、speed(km/s)；出参速度统一
speed_kmh（km/s × 3600）。方位角罗盘制：北 0°、东 90°、顺时针；方位文字
十六方位中文格式「北(2°)」。
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ==============================================================================
# 0、枚举与硬表（type→域/标签、意图 8 类、威胁 4 级、区域 kind、机动 5 类）
# ==============================================================================


class TargetTypeEnum(str, Enum):
    """目标类型 14 种（域由 type 硬表判定：air 9 种 / surface 5 种）"""

    civil = "civil"
    recon = "recon"
    fighter = "fighter"
    bomber = "bomber"
    helicopter = "helicopter"
    cruise_missile = "cruise_missile"
    anti_ship_missile = "anti_ship_missile"
    uav = "uav"
    unknown = "unknown"
    destroyer = "destroyer"
    missile_boat = "missile_boat"
    armed_fishing = "armed_fishing"
    survey_ship = "survey_ship"
    merchant = "merchant"


# type → (作战域, 中文标签) 硬表：分域判决的唯一真相源（禁中文关键词猜测）
TYPE_INFO: Dict[str, tuple[str, str]] = {
    "civil": ("air", "民用航空器"),
    "recon": ("air", "侦察机"),
    "fighter": ("air", "战斗机"),
    "bomber": ("air", "轰炸机"),
    "helicopter": ("air", "直升机"),
    "cruise_missile": ("air", "巡航导弹"),
    "anti_ship_missile": ("air", "反舰导弹"),
    "uav": ("air", "无人机"),
    "unknown": ("air", "不明飞行目标"),
    "destroyer": ("surface", "驱逐舰"),
    "missile_boat": ("surface", "导弹艇"),
    "armed_fishing": ("surface", "武装渔船"),
    "survey_ship": ("surface", "测量船"),
    "merchant": ("surface", "商船"),
}


class IntentEnum(str, Enum):
    """意图 8 类命题域（D-S 证据融合的辨识框架 Θ）"""

    normal_transit = "normal_transit"
    patrol = "patrol"
    recon = "recon"
    approach = "approach"
    shadowing = "shadowing"
    evading = "evading"
    suspicious = "suspicious"
    confrontation = "confrontation"


ALL_INTENTS: tuple[str, ...] = tuple(i.value for i in IntentEnum)

INTENT_LABELS: Dict[str, str] = {
    "normal_transit": "正常通行",
    "patrol": "巡察巡逻",
    "recon": "观察侦察",
    "approach": "接近进入",
    "shadowing": "跟踪监视",
    "evading": "规避逃逸",
    "suspicious": "可疑活动",
    "confrontation": "对抗活动",
}

# 意图待定门限（ambiguous 判据：任一命中即待定）
CONFIDENCE_MIN = 0.30   # 主意图置信 < 0.30
MARGIN_MIN = 0.07       # 主次裕度 < 0.07
UNCERTAINTY_MAX = 0.40  # 不确定度 m(Θ) > 0.40

# 威胁 4 级阈值（左闭右开：[0.32,0.55) moderate / [0.55,0.75) high / ≥0.75 severe）
THREAT_THRESHOLDS = (0.32, 0.55, 0.75)


class ThreatLevelEnum(str, Enum):
    low = "low"
    moderate = "moderate"
    high = "high"
    severe = "severe"


THREAT_LEVEL_LABELS: Dict[str, str] = {
    "low": "低",
    "moderate": "一般",
    "high": "重要",
    "severe": "严重",
}


class ZoneKindEnum(str, Enum):
    """管控区域 6 种：圆（center+radius）/ 带（baseline+band_width）形态由 kind 决定"""

    early_warning = "early_warning"      # 预警区（圆）
    identification = "identification"    # 识别区（圆）
    alert = "alert"                      # 告警圈（圆）
    territorial_sea = "territorial_sea"  # 领海（带）
    contiguous_zone = "contiguous_zone"  # 毗连区（带）
    eez = "eez"                          # 专属经济区（带）


# kind → (形态 circle|band, 中文标签)
ZONE_KIND_INFO: Dict[str, tuple[str, str]] = {
    "early_warning": ("circle", "预警区"),
    "identification": ("circle", "识别区"),
    "alert": ("circle", "告警圈"),
    "territorial_sea": ("band", "领海"),
    "contiguous_zone": ("band", "毗连区"),
    "eez": ("band", "专属经济区"),
}

# 区域深度（重叠取最深：值大者为深）
ZONE_KIND_DEPTH: Dict[str, int] = {
    "eez": 1,
    "early_warning": 1,
    "contiguous_zone": 2,
    "identification": 2,
    "territorial_sea": 3,
    "alert": 3,
}


class ManeuverEnum(str, Enum):
    """机动模式 5 类（近段航迹分类）"""

    straight = "straight"
    loiter = "loiter"
    snake = "snake"
    dive = "dive"
    erratic = "erratic"


# 机动 → 分域中文标签（水面为航行措辞）
MANEUVER_LABELS: Dict[str, Dict[str, str]] = {
    "air": {
        "straight": "直线平飞",
        "loiter": "盘旋滞空",
        "snake": "蛇形机动",
        "dive": "俯冲突防",
        "erratic": "不规则机动",
    },
    "surface": {
        "straight": "直线航行",
        "loiter": "徘徊滞航",
        "snake": "蛇形航行",
        "dive": "急转下潜",
        "erratic": "不规则航行",
    },
}


# 意图待定标签（ambiguous=true 时 primary_label 恒为此值）
AMBIGUOUS_LABEL = "意图待定"


# ==============================================================================
# 一、通用基础数据模型 (Common Models)
# ==============================================================================


class TrackPoint(StrictModel):
    """时空航迹点（单位严格对齐文档：t 秒 / 坐标 km / 高度 km / 速度 km/s）"""

    t: float = Field(..., description="相对想定起始的时间戳 (s)")
    x: float = Field(..., description="东向坐标 (km)")
    y: float = Field(..., description="北向坐标 (km)")
    alt: float = Field(0.0, description="飞行高度 (km)；水面目标恒 0，潜艇为负潜深")
    speed: float = Field(..., ge=0.0, description="当前航速 (km/s)")


class TargetSchema(StrictModel):
    """目标基础底座模型 (TARGET_SCHEMA)"""

    id: str = Field(..., min_length=1, description="目标全局唯一批号 (如 'T01')")
    name: Optional[str] = Field(
        None, description="目标型号或船舶名称；缺省取 id"
    )
    type: TargetTypeEnum = Field(..., description="目标类型（14 种枚举，域由 type 判定）")
    iff: Literal["friendly", "hostile", "unknown"] = Field(..., description="敌我识别属性")
    rcs: float = Field(1.0, gt=0.0, description="雷达散射截面积 (m²)，缺省 1.0")
    track: List[TrackPoint] = Field(..., min_length=2, description="时间升序轨迹点序列 (点数 ≥ 2)")

    @model_validator(mode="after")
    def _defaults_and_track_order(self) -> "TargetSchema":
        # name 缺省取 id
        if self.name is None or self.name == "":
            object.__setattr__(self, "name", self.id)
        # track 时间严格升序（同刻双点无法构成运动学）
        ts = [p.t for p in self.track]
        if any(b <= a for a, b in zip(ts, ts[1:])):
            raise ValueError(f"目标 {self.id!r} track 时间戳须严格升序")
        return self

    @property
    def domain(self) -> str:
        return TYPE_INFO[self.type.value][0]

    @property
    def type_label(self) -> str:
        return TYPE_INFO[self.type.value][1]


class Asset(StrictModel):
    """防护要地/核心保卫资产"""

    name: str = Field(..., min_length=1, description="要地名称 (如 '指挥中心')，全局唯一")
    x: float = Field(..., description="要地 X 坐标 (km)")
    y: float = Field(..., description="要地 Y 坐标 (km)")
    importance: float = Field(..., ge=0.0, le=1.0, description="战略重要度权重 [0, 1]")
    alert_radius: float = Field(..., gt=0.0, description="防空/海防警戒触发半径 (km)")


class Zone(StrictModel):
    """防空/海防管控区域：kind 决定几何形态（圆/带二选一）"""

    name: str = Field(..., min_length=1, description="区域名称 (如 '核心禁区', '领海外缘')")
    kind: ZoneKindEnum = Field(..., description="区域类别枚举（6 种）")
    center: Optional[List[float]] = Field(
        None, min_length=2, max_length=2, description="圆形区域圆心 [x, y] (km)"
    )
    radius: Optional[float] = Field(None, gt=0.0, description="圆形区域半径 (km)")
    baseline: Optional[List[List[float]]] = Field(
        None, min_length=2, description="带状区域基准线折线点集 [[x, y], ...]"
    )
    band_width: Optional[float] = Field(None, gt=0.0, description="带状区域缓冲带宽 (km)")

    @model_validator(mode="after")
    def _shape_match_kind(self) -> "Zone":
        shape = ZONE_KIND_INFO[self.kind.value][0]
        circle = self.center is not None and self.radius is not None
        band = self.baseline is not None and self.band_width is not None
        if shape == "circle" and not circle:
            raise ValueError(
                f"区域 {self.name!r} kind={self.kind.value} 为圆形区域，须提供 center+radius"
            )
        if shape == "circle" and band:
            raise ValueError(
                f"区域 {self.name!r} kind={self.kind.value} 为圆形区域，不应提供 baseline/band_width"
            )
        if shape == "band" and not band:
            raise ValueError(
                f"区域 {self.name!r} kind={self.kind.value} 为带状区域，须提供 baseline+band_width"
            )
        if shape == "band" and circle:
            raise ValueError(
                f"区域 {self.name!r} kind={self.kind.value} 为带状区域，不应提供 center/radius"
            )
        return self


class Scenario(StrictModel):
    """全局想定上下文环境"""

    name: str = Field("LLM 算子想定", description="想定名称，缺省「LLM 算子想定」")
    center: List[float] = Field(
        ..., min_length=2, max_length=2, description="坐标系原点 [x, y] (km)"
    )
    enemy_side: Literal["north", "south"] = Field(
        "north", description="敌方威胁来向（向心/背离基线方向修正用）"
    )
    border_label: str = Field("边境线（敌侧）", description="基线/国界名称")
    border: List[List[float]] = Field(..., description="边境线/领海基线折线点集 [[x, y], ...]")
    assets: List[Asset] = Field(..., description="防护要地列表（name 全局唯一）")
    zones: List[Zone] = Field(default_factory=list, description="防空/海防管控区域列表")

    @model_validator(mode="after")
    def _border_and_assets(self) -> "Scenario":
        if len(self.border) < 2:
            raise ValueError("border 基线折线至少 2 个点")
        names = [a.name for a in self.assets]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"assets 要地名称须唯一，重复: {sorted(dup)}")
        return self


class PrimaryAssetInfo(StrictModel):
    """首要受威胁要地实时关系（features_summary.primary_asset）"""

    name: str = Field(..., description="要地名称")
    range_km: float = Field(..., ge=0.0, description="当前直线距离 (km)")
    cpa_km: float = Field(..., ge=0.0, description="最近相遇距离 CPA (km)")
    tcpa_s: float = Field(..., description="距 CPA 剩余秒数；≤ 0 表示正在远离")
    closing: bool = Field(..., description="是否正在逼近（距离收缩中）")


class FeaturesSummary(StrictModel):
    """运动特征摘要提炼（近段 = 航迹后段 50%）"""

    domain: Literal["air", "surface"] = Field(..., description="作战域别 (空情/海情)")
    position_km: List[float] = Field(
        ..., min_length=2, max_length=2, description="最新估算坐标 [x, y] (km)"
    )
    altitude_km: float = Field(..., description="当前高度/深度 (km)")
    speed_kmh: float = Field(..., ge=0.0, description="当前合速度 (km/h)")
    heading_deg: float = Field(..., ge=0.0, le=360.0, description="当前航向角（罗盘制，北 0° 东 90°）")
    maneuver: ManeuverEnum = Field(..., description="机动模式枚举（5 种）")
    maneuver_label: str = Field(..., description="机动模式中文标签（分域航行措辞）")
    primary_asset: PrimaryAssetInfo = Field(..., description="首要受威胁要地及实时关系")
    zone: str = Field(..., description="当前所处管控区名（最深）；不在任何区=「远域（预警区外）」")
    border_parallel: bool = Field(..., description="近段是否沿边境线/基线平行运动")
    border_dist_mean_km: Optional[float] = Field(
        None, ge=0.0, description="近段距基线平均距离 (km)；不可得为 null"
    )
    bearing_from_center: str = Field(
        ..., description="想定中心看目标的十六方位文字（如「北(2°)」）"
    )


class EvidenceItem(StrictModel):
    """D-S 证据理论单条证据体"""

    propositions: List[str] = Field(
        ..., description="证据支持的意图命题子集（空列表 = 全集 Θ）"
    )
    mass: float = Field(..., ge=0.0, le=1.0, description="分配的基本概率质量 m")


# 六证据精确键名（evidence 字典的固定键序）
EVIDENCE_KEYS: tuple[str, ...] = (
    "E1类型敌我",
    "E2逼近态势",
    "E3高度/海域剖面",
    "E4机动模式",
    "E5速度剖面",
    "E6边境平行",
)


class IntentResult(StrictModel):
    """意图研判结果模型（8 类意图域 D-S 融合 + BetP 决策）"""

    primary_intent: IntentEnum = Field(..., description="主意图枚举（BetP 最大者）")
    primary_label: str = Field(
        ..., description="主意图中文标签；ambiguous=true 时恒为「意图待定」"
    )
    confidence: float = Field(..., ge=0.0, le=1.0, description="主意图决策置信概率 (BetP)")
    margin: float = Field(..., ge=0.0, le=1.0, description="主次意图概率裕度差")
    uncertainty: float = Field(..., ge=0.0, le=1.0, description="证据融合全集不确定度 m(Θ)")
    ambiguous: bool = Field(
        ...,
        description="意图待定：置信 < 0.30 或裕度 < 0.07 或不确定度 > 0.40 任一命中",
    )
    betp: Dict[str, float] = Field(..., description="8 类意图决策概率分布（键和 = 1）")
    conflicts: List[float] = Field(
        default_factory=list,
        description="E2~E6 逐次 Dempster 融合冲突因子 K 序列（长 5）",
    )
    evidence: Dict[str, List[EvidenceItem]] = Field(
        default_factory=dict,
        description="六类证据体明细（键固定：E1类型敌我/E2逼近态势/E3高度·海域剖面/E4机动模式/E5速度剖面/E6边境平行）",
    )


class ThreatCriteria(StrictModel):
    """C1-C4 准则层打分字典（中文键，多准则综合评价的解释面）"""

    model_config = ConfigDict(extra="forbid")

    目标能力: float = Field(..., ge=0.0, le=1.0, description="C1: 类型能力先验 + RCS")
    意图威胁: float = Field(..., ge=0.0, le=1.0, description="C2: 意图攻击性 BetP 加权")
    时空紧迫: float = Field(..., ge=0.0, le=1.0, description="C3: CPA/TCPA/接近率紧迫度（分域尺度）")
    要地价值: float = Field(..., ge=0.0, le=1.0, description="C4: 首要受威胁要地重要度")


class ThreatResult(StrictModel):
    """威胁评估结果模型（AHP 权重 + 模糊综合评判）"""

    threat_index: float = Field(..., ge=0.0, le=1.0, description="综合威胁指数 [0, 1]")
    threat_level: ThreatLevelEnum = Field(
        ..., description="四级威胁等级（<0.32 low / [0.32,0.55) moderate / [0.55,0.75) high / ≥0.75 severe）"
    )
    level_label: str = Field(..., description="威胁等级中文标签（低/一般/重要/严重）")
    criteria: ThreatCriteria = Field(..., description="C1-C4 准则层得分字典（中文键）")
    primary_asset: str = Field(..., description="首要受威胁要地名称（字符串）")


# ==============================================================================
# 二、算子 1：意图研判算子 (assess_intent)
# ==============================================================================


class AssessIntentInput(StrictModel):
    """意图研判算子 输入参数 (Arguments)"""

    target: TargetSchema = Field(..., description="单目标对象 (含航迹点序列)")
    scenario: Scenario = Field(..., description="想定上下文")


class AssessIntentOutput(StrictModel):
    """意图研判算子 输出参数 (Output)"""

    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    intent: IntentResult = Field(..., description="意图研判核心结果")
    features_summary: FeaturesSummary = Field(..., description="运动特征摘要")


# ==============================================================================
# 三、算子 2：威胁评估算子 (evaluate_threat)
# ==============================================================================


class EvaluateThreatInput(StrictModel):
    """威胁评估算子 输入参数 (Arguments)"""

    target: TargetSchema = Field(..., description="单目标对象")
    scenario: Scenario = Field(..., description="想定上下文")
    intent_result: Optional[IntentResult] = Field(
        None,
        description="预计算意图结果（assess_intent 返回的 intent 对象）；回灌后跳过内部计算",
    )


class EvaluateThreatOutput(StrictModel):
    """威胁评估算子 输出参数 (Output)"""

    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    threat: ThreatResult = Field(..., description="威胁评估核心结果")
    intent: IntentResult = Field(..., description="意图研判摘要（输入回灌或内部自算）")
    features_summary: FeaturesSummary = Field(..., description="运动特征摘要")


# ==============================================================================
# 四、算子 3：态势生成算子 (assess_situation)
# ==============================================================================


class AssessSituationInput(StrictModel):
    """态势生成算子 输入参数 (Arguments)"""

    targets: List[TargetSchema] = Field(..., description="战区多目标集合")
    scenario: Scenario = Field(..., description="全局想定上下文")
    intent_results: Optional[Dict[str, IntentResult]] = Field(
        None,
        description="预计算意图结果映射 {目标id: intent 对象}；回灌目标跳过意图计算",
    )
    threat_results: Optional[Dict[str, ThreatResult]] = Field(
        None,
        description="预计算威胁结果映射 {目标id: threat 对象}；回灌目标跳过威胁计算",
    )

    @model_validator(mode="after")
    def _targets_not_empty(self) -> "AssessSituationInput":
        if not self.targets:
            raise ValueError("targets 不能为空")
        return self


class TargetSummaryItem(StrictModel):
    """态势生成逐目标卡片明细"""

    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    type: str = Field(..., description="目标类型代码（14 枚举）")
    type_label: str = Field(..., description="目标类型中文标签")
    iff: str = Field(..., description="敌我属性（friendly/hostile/unknown）")
    intent: IntentResult = Field(..., description="意图研判结果")
    threat: ThreatResult = Field(..., description="威胁评估结果")
    features_summary: FeaturesSummary = Field(..., description="运动特征摘要")
    alerts: List[str] = Field(default_factory=list, description="该目标的单目标告警事件列表")


class AssessSituationOutput(StrictModel):
    """态势生成算子 输出参数 (Output)"""

    global_threat_level: ThreatLevelEnum = Field(..., description="全局威胁等级（计数规则聚合）")
    global_level_label: str = Field(..., description="全局等级中文标签（低/一般/重要/严重）")
    main_attack_text: str = Field(
        ...,
        description="主攻方向文字：单方向带一致性系数 / 多方向威胁列举 / 无显著威胁方向",
    )
    main_attack_bearing: Optional[float] = Field(
        None, description="主攻方向方位角（度）；多方向或无威胁时为 null"
    )
    asset_threats: Dict[str, float] = Field(
        ..., description="各要地承受的最高威胁指数映射 {要地名: 指数}"
    )
    priority_order: List[str] = Field(
        ..., description="处置优先级队列（威胁指数降序，同分 TCPA 升序）"
    )
    alerts: List[str] = Field(
        default_factory=list, description="全局红/橙/黄分级告警 + 空/海域事件 + 持续监视事件文本"
    )
    target_summaries: List[TargetSummaryItem] = Field(..., description="逐目标态势详情摘要数组")


# ==============================================================================
# 五、算子 4：防御方案生成算子 (generate_defense_plan)
# ==============================================================================


class DefenseUnit(StrictModel):
    """防御装备实体（知识图谱 unit 节点）"""

    uid: str = Field(..., min_length=1, description="装备唯一编号 (如 'UNIT-CG-3102')")
    name: str = Field(..., min_length=1, description="装备名称 (如 '海巡3102执法艇')")
    kind: Literal["hard", "soft"] = Field(..., description="硬杀伤 / 软杀伤")
    domain: Literal["air", "surface"] = Field(..., description="适战域（air/surface）")
    asset: str = Field(..., description="驻扎/依托要地名称（坐标经 scenario.assets 匹配）")
    capabilities: List[str] = Field(..., min_length=1, description="具备的能力名列表（引 capabilities 字典键）")
    range_km: float = Field(..., gt=0.0, description="作战半径 (km)")
    reaction_s: float = Field(..., ge=0.0, description="反应时间 (s)")
    intercept_speed_mps: float = Field(
        ..., ge=0.0, description="拦截弹/处置器平均速度 (m/s)；软杀伤恒 0（瞬时作用）"
    )
    magazine: int = Field(..., ge=-1, description="弹药/器材库存；-1 表示不限")
    simultaneous: int = Field(..., ge=1, description="同时交战通道数")


class CapabilitySpec(StrictModel):
    """能力规格（capabilities 字典值：能力-目标匹配 + 杀伤概率 + 防御层级）"""

    label: str = Field(..., min_length=1, description="能力中文标签")
    engages: List[str] = Field(..., description="适配打击/管制的目标类型列表（14 枚举）")
    pk: float = Field(..., gt=0.0, le=1.0, description="基准单发杀伤/处置概率 Pk")
    soft: bool = Field(..., description="是否为软杀伤/非致命手段")
    layer: int = Field(..., ge=0, le=3, description="防御层级（0 软杀伤先导 / 1 远程 / 2 中程 / 3 末端）")


class FeatureRule(StrictModel):
    """特征消减规则（feature_rules 字典值）"""

    label: str = Field(..., min_length=1, description="特征中文标签 (如 '超低空突防')")
    degrade: Dict[str, float] = Field(
        ..., description="能力名 → 衰减系数映射 (0, 1]"
    )


class IntentPolicy(StrictModel):
    """意图-处置策略（intent_policies 字典值）"""

    intercept: bool = Field(..., description="是否允许硬杀伤拦截")
    soft: bool = Field(..., description="是否实施软杀伤（电磁压制/通告驱离等）")
    monitor: bool = Field(..., description="是否跟踪监视")
    note: str = Field(..., description="策略指导说明")


class DefenseKnowledge(StrictModel):
    """防御知识图谱 JSON 直传对象（或经 knowledge_dir 目录加载同构数据）"""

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


class PlanGenerationInput(StrictModel):
    """防御方案生成算子 输入参数 (Arguments)"""

    targets: List[TargetSchema] = Field(..., description="待处置目标列表")
    scenario: Scenario = Field(..., description="想定上下文")
    intent_results: Optional[Dict[str, IntentResult]] = Field(
        None, description="预计算意图映射 {目标id: intent}；未提供的目标内部自算"
    )
    threat_results: Optional[Dict[str, ThreatResult]] = Field(
        None, description="预计算威胁映射 {目标id: threat}；未提供的目标内部自算"
    )
    knowledge: Optional[DefenseKnowledge] = Field(
        None, description="防御知识图谱直传对象（优先级高于 knowledge_dir）"
    )
    knowledge_dir: Optional[str] = Field(
        None, description="知识图谱本地目录路径（units.json + tactics.json 两文件）"
    )


class PlanSummary(StrictModel):
    """全局方案分类统计概要"""

    global_threat_level: str = Field(..., description="全局威胁等级")
    global_level_label: str = Field(..., description="全局威胁等级中文标签")
    n_targets: int = Field(..., description="全局分析目标总数")
    n_intercepted: int = Field(..., description="成功分配硬拦截资源的目标数")
    n_monitored: int = Field(..., description="仅实施跟踪监视的目标数")
    n_constrained: int = Field(..., description="资源/规则受限未能硬拦截的目标数")
    n_skipped: int = Field(..., description="主动跳过不处置的目标数")
    graph_nodes: int = Field(..., description="知识图谱节点总数（units+capabilities+assets+targets）")
    graph_edges: int = Field(..., description="知识图谱引用边总数（unit→capability/unit→asset/capability→engages）")


class InterceptionItem(StrictModel):
    """拦截/软杀伤分配项（soft_kill 与 intercept_layers 数组元素共用结构）"""

    unit_uid: str = Field(..., description="执行装备编号")
    unit_name: str = Field(..., description="执行装备名称")
    unit_kind: str = Field(..., description="装备杀伤类型（hard/soft）")
    unit_asset: str = Field(..., description="装备依托要地")
    capability: str = Field(..., description="调用能力名")
    layer: int = Field(..., ge=0, le=3, description="防御层级（0 软杀伤先导 / 1 远程 / 2 中程 / 3 末端）")
    layer_name: str = Field(..., description="层级中文标签（软杀伤先导/第1层·远程/第2层·中程/第3层·末端）")
    pk_effective: float = Field(..., ge=0.0, le=1.0, description="特征衰减校正后有效杀伤概率")
    distance_km: float = Field(..., ge=0.0, description="发射时刻弹目距离 (km)")
    launch_t_s: float = Field(..., ge=0.0, description="发射时刻偏移（s，≥ 装备反应时间）")
    intercept_t_s: float = Field(..., ge=0.0, description="预计拦截时刻偏移 (s)；软杀伤 = launch_t_s")
    feasible: bool = Field(..., description="时序/弹药/通道是否可行")
    reason: str = Field(..., description="不可行原因（可行 = 空串）")


class TargetPlanItem(StrictModel):
    """逐目标方案项明细"""

    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    intent_label: str = Field(..., description="意图中文标签")
    threat_index: float = Field(..., ge=0.0, le=1.0, description="威胁指数")
    threat_level_label: str = Field(..., description="威胁等级中文标签")
    tcpa_s: float = Field(..., description="相遇剩余秒数 TCPA (s)")
    policy_note: str = Field(..., description="意图策略匹配解释说明")
    monitor_only: bool = Field(..., description="是否仅监视跟踪（不暴露火力单元）")
    assigned: bool = Field(..., description="是否成功分配防御资源")
    skip_reason: Optional[str] = Field(None, description="跳过处置或分配失败的具体原因")
    soft_kill: Optional[InterceptionItem] = Field(None, description="软杀伤分配（可null）")
    intercept_layers: List[InterceptionItem] = Field(default_factory=list, description="分层梯次硬拦截数组")
    cumulative_pk: float = Field(
        0.0, ge=0.0, le=1.0, description="多层累计抗击成功率: 1 − Π(1 − Pkᵢ)"
    )
    actions: List[str] = Field(default_factory=list, description="单目标行动指令文案序列")


class TimelineEvent(StrictModel):
    """全场统一步调行动时间轴（按时刻升序；含监视目标 t=0 事件）"""

    t_offset_s: int = Field(..., ge=0, description="相对起始时刻秒数")
    tid: str = Field(..., description="动作关联的目标批号")
    actor: str = Field(..., description="执行主体装备/体系")
    action: str = Field(..., description="标准战术动作指令文本")


class ResourceUsageItem(StrictModel):
    """防御资源占用审计（仅列出已调用的装备单元）"""

    uid: str = Field(..., description="装备单元编号")
    name: str = Field(..., description="装备单元名称")
    kind: str = Field(..., description="装备杀伤类型（hard/soft）")
    asset: str = Field(..., description="依托部署的防护要地名称")
    used: int = Field(..., ge=1, description="本次方案消耗占用量（弹发/批次）")
    magazine: int = Field(..., ge=-1, description="消耗后剩余库存（-1 不限）")


class PlanGenerationOutput(StrictModel):
    """防御方案生成算子 输出参数 (Output)"""

    summary: PlanSummary = Field(..., description="全局方案统计概要")
    target_plans: List[TargetPlanItem] = Field(..., description="逐目标方案项明细数组")
    timeline: List[TimelineEvent] = Field(..., description="全场统一步调行动时间轴")
    resource_usage: List[ResourceUsageItem] = Field(..., description="防御资源占用明细")
    plan_text: str = Field(..., description="中文决策方案报告全文")


__all__ = [
    "TrackPoint",
    "TargetSchema",
    "Asset",
    "Zone",
    "Scenario",
    "PrimaryAssetInfo",
    "FeaturesSummary",
    "EvidenceItem",
    "IntentResult",
    "ThreatCriteria",
    "ThreatResult",
    "AssessIntentInput",
    "AssessIntentOutput",
    "EvaluateThreatInput",
    "EvaluateThreatOutput",
    "AssessSituationInput",
    "TargetSummaryItem",
    "AssessSituationOutput",
    "DefenseUnit",
    "CapabilitySpec",
    "FeatureRule",
    "IntentPolicy",
    "DefenseKnowledge",
    "PlanGenerationInput",
    "PlanSummary",
    "InterceptionItem",
    "TargetPlanItem",
    "TimelineEvent",
    "ResourceUsageItem",
    "PlanGenerationOutput",
    # 枚举与常量
    "TargetTypeEnum",
    "IntentEnum",
    "ThreatLevelEnum",
    "ZoneKindEnum",
    "ManeuverEnum",
    "ALL_INTENTS",
    "TYPE_INFO",
    "INTENT_LABELS",
    "MANEUVER_LABELS",
    "THREAT_LEVEL_LABELS",
    "THREAT_THRESHOLDS",
    "ZONE_KIND_INFO",
    "ZONE_KIND_DEPTH",
    "EVIDENCE_KEYS",
    "AMBIGUOUS_LABEL",
    "CONFIDENCE_MIN",
    "MARGIN_MIN",
    "UNCERTAINTY_MAX",
]


def normalize_numbers(value: Any, in_pos_distance: bool = False) -> Any:
    """响应数值分层精度后处理（文档通用约定）。

    - 一般浮点 round 4 位；
    - features_summary 位置/距离类字段（文档允许 1~3 位）统一 round 2 位；
    - Infinity / NaN → None。

    位置/距离字段集：position_km（逐元素）/range_km/cpa_km/border_dist_mean_km/distance_km。
    """
    if isinstance(value, float):
        import math

        if math.isinf(value) or math.isnan(value):
            return None
        return round(value, 2 if in_pos_distance else 4)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _POS_DISTANCE_FIELDS:
                if isinstance(v, list):
                    out[k] = [normalize_numbers(x, True) for x in v]
                else:
                    out[k] = normalize_numbers(v, True)
            else:
                out[k] = normalize_numbers(v, in_pos_distance)
        return out
    if isinstance(value, list):
        return [normalize_numbers(v, in_pos_distance) for v in value]
    return value


_POS_DISTANCE_FIELDS: frozenset[str] = frozenset(
    {"position_km", "range_km", "cpa_km", "border_dist_mean_km", "distance_km"}
)
