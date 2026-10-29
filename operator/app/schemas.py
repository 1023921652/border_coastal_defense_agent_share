"""四算子请求/响应契约（backend ↔ operator 的 HTTP 边界 schema）。

全部 extra="forbid"：字段拼错立刻 422 暴露，不静默吞。
坐标系约定：局部笛卡尔平面（km，指挥所为原点）、速度 m/s、时间 s——
战术计算中几十/几百公里范围内平面直角坐标（勾股定理/相遇时间）远快于
经纬度球面运算；上游 UpstreamEventStream 的 position 同时携带 x/y 与
lon/lat，本服务一律消费 x/y（lon/lat 仅透传给展示层）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ==============================================================================
# 一、通用基础数据模型 (Common Models)
# ==============================================================================


class TrackPoint(StrictModel):
    """时空航迹点"""
    # 二维平面笛卡尔坐标。战术计算中通常以指挥所为原点建立直角坐标系，不用经纬度是因为在几十/几百公里范围内，平面直角坐标计算距离（勾股定理）和相遇时间极快。
    t: int = Field(..., description="时间戳或仿真相对秒 (s)")
    x: float = Field(..., description="局部笛卡尔横坐标 (km)")
    y: float = Field(..., description="局部笛卡尔纵坐标 (km)")
    # 如果是飞机/导弹，就是飞行高度；如果是水面舰艇则为 0.0；如果是潜艇则是负的潜深。
    alt: float = Field(0.0, description="飞行高度/航行深度 (m)")
    speed: float = Field(..., ge=0.0, description="目标航速 (m/s)")


class TargetSchema(StrictModel):
    """目标基础底座模型 (TARGET_SCHEMA)"""
    id: str = Field(..., description="目标全局唯一批号 (如 'T01')")
    name: str = Field(..., description="目标型号或船舶名称")
    type: str = Field(..., description="目标类型")
    iff: Literal["friendly", "hostile", "unknown"] = Field(..., description="敌我识别属性")
    rcs: float = Field(..., gt=0.0, description="雷达散射截面积 (m²)")
    track: List[TrackPoint] = Field(..., min_length=2, description="时间升序轨迹点序列 (点数 >= 2)")


class Asset(StrictModel):
    """防护要地/核心保卫资产"""
    name: str = Field(..., description="要地名称 (如 '指挥中心', '海底光缆禁锚区')")
    x: float = Field(..., description="要地 X 坐标 (km)")
    y: float = Field(..., description="要地 Y 坐标 (km)")
    importance: float = Field(..., ge=0.0, le=1.0, description="战略重要度权重 [0, 1]")
    alert_radius: float = Field(..., gt=0.0, description="防空/海防警戒触发半径 (km)")


class Zone(StrictModel):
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
        都缺无法判定归属、都全无法取舍——422 当场暴露。"""
        circle = self.center is not None and self.radius is not None
        band = self.baseline is not None and self.band_width is not None
        if circle == band:  # 同真（都给）或同假（都缺/半给）
            raise ValueError(
                f"区域 {self.name!r} 形状参数须二选一：圆(center+radius) / 带(baseline+band_width)"
            )
        return self


class Scenario(StrictModel):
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


class FeaturesSummary(StrictModel):
    """运动特征摘要提炼"""
    domain: Literal["air", "surface"] = Field("surface", description="作战域别 (空情/海情)")
    position: List[float] = Field(..., min_length=2, max_length=2, description="最新估算坐标 [x, y]")
    altitude: float = Field(0.0, description="当前高度/深度 (m)")
    speed: float = Field(..., ge=0.0, description="当前合速度 (m/s)")
    heading: float = Field(..., ge=0.0, le=360.0, description="当前航向角 (0~360度)")
    maneuver: str = Field(..., description="机动/运动模式识别文本 (如 '直线突防', '平行巡航')")
    # 列出该目标到我方每一个要地的实时直线距离
    distance_to_assets: Dict[str, float] = Field(..., description="距离主要要地的几何直线距离 (km)")
    # 假设目标保持当前航向航速不变，它未来距离我方要地最近的那一瞬间有多近。
    cpa: float = Field(..., description="最近相遇距离 (Closest Point of Approach, km)")
    # 距离它达到 CPA 那个时刻还剩多少秒。
    tcpa: float = Field(..., description="最近相遇时间 (Time to CPA, s)")
    zone: str = Field(..., description="目标当前所处管制区")
    is_parallel_border: bool = Field(..., description="是否沿领海基线/防线平行航行")
    # 站在我方要地看过去，目标在我们的几点钟方向。
    bearing: float = Field(..., ge=0.0, le=360.0, description="相对于要地或基准点的方位角 (度)")


class EvidenceItem(StrictModel):
    """D-S 证据理论单条证据体"""
    # 为了推导出最终的主意图与置信度，算子从目标物理属性、时空运动航迹及地理防区环境中，独立提取并构建了 6 类证据体
    propositions: List[str] = Field(..., description="证据支持的意图命题子集 (如 ['attack', 'feint'])")
    mass: float = Field(..., ge=0.0, le=1.0, description="分配的基本概率质量 (m)")


IntentType = Literal["benign", "recon", "feint", "attack"]
ALL_INTENTS: tuple[str, ...] = ("benign", "recon", "feint", "attack")


class IntentResult(StrictModel):
    """意图研判结果模型"""
    # 综合所有证据后得出的最可能意图
    primary_intent: IntentType = Field(..., description="主意图枚举")
    primary_label: str = Field(..., description="主意图中文标签 (意图待定时为 '意图待定')")
    confidence: float = Field(..., ge=0.0, le=1.0, description="主意图决策置信概率 (BetP)")
    margin: float = Field(..., description="最优与次优意图的概率裕度差")
    uncertainty: float = Field(..., ge=0.0, le=1.0, description="证据融合全集不确定度 m(Θ)")
    # 是否意图待定，布尔值
    ambiguous: bool = Field(..., description="是否意图待定 (裕度不足或不确定度过大时为 True)")
    # 4种意图各自的分数表（如攻击 0.70、佯攻 0.15、侦察 0.10、良性 0.05）
    betp: Dict[str, float] = Field(..., description="4类意图的决策概率分布字典")
    # 证据之间的"打架/矛盾程度"序列
    conflicts: List[float] = Field(default_factory=list, description="逐次融合冲突因子 K 序列")
    evidence: List[EvidenceItem] = Field(default_factory=list, description="6类输入证据体明细")


class ThreatCriteria(StrictModel):
    """C1-C4 准则层打分字典，多准则综合评价体系，解释危险分数的来源："""
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    target_capability: float = Field(
        ..., ge=0.0, le=1.0, alias="目标能力", description="C1: 吨位/突防/挂载能力"
    )
    intent_threat: float = Field(
        ..., ge=0.0, le=1.0, alias="意图威胁", description="C2: 作战意图危险加权"
    )
    temporal_urgency: float = Field(
        ..., ge=0.0, le=1.0, alias="时空紧迫", description="C3: 距离/接近率/CPA紧迫度"
    )
    asset_value: float = Field(
        ..., ge=0.0, le=1.0, alias="要地价值", description="C4: 受威胁要地战略价值"
    )


class ThreatResult(StrictModel):
    """威胁评估结果模型"""
    # （综合威胁指数，0~1）：量化出的危险总分。
    threat_index: float = Field(..., ge=0.0, le=1.0, description="综合威胁/安全风险指数 [0, 1]")
    threat_level: Literal["low", "moderate", "high", "severe"] = Field(
        ...,
        description="四级威胁等级 (低 <0.32 <= 一般 <0.55 <= 重要 <0.75 <= 严重)",
    )
    level_label: str = Field(..., description="威胁等级中文标签 ('低', '一般', '重要', '严重')")
    criteria: ThreatCriteria = Field(..., description="C1-C4 准则层得分字典")
    primary_asset: str = Field(..., description="首要受威胁要地名称")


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
        description="预计算意图结果载荷 (assess_intent 返回的 intent 字典)；提供后跳过内部计算",
    )


class EvaluateThreatOutput(StrictModel):
    """威胁评估算子 输出参数 (Output)"""
    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    threat: ThreatResult = Field(..., description="威胁评估核心结果")
    intent: IntentResult = Field(..., description="意图研判摘要 (输入回灌或内部自算)")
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
        description="预计算意图结果映射字典 {目标id: intent 字典}；提供后对应目标跳过意图计算",
    )
    threat_results: Optional[Dict[str, ThreatResult]] = Field(
        None,
        description="预计算威胁结果映射字典 {目标id: threat 字典}；提供后对应目标跳过威胁评估",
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
    type: str = Field(..., description="目标类型代码")
    type_label: str = Field(..., description="目标类型中文名称")
    iff: str = Field(..., description="敌我属性识别")
    intent: IntentResult = Field(..., description="意图研判结果")
    threat: ThreatResult = Field(..., description="威胁评估结果")
    features_summary: FeaturesSummary = Field(..., description="运动特征摘要")
    alerts: List[str] = Field(default_factory=list, description="该目标的单目标告警事件列表")


class AssessSituationOutput(StrictModel):
    """态势生成算子 输出参数 (Output)"""
    global_threat_level: Literal["low", "normal", "important", "severe"] = Field(
        ..., description="全局最高威胁等级枚举"
    )
    global_level_label: str = Field(
        ..., description="全局等级中文名称 ('低', '普通', '重要', '严重')"
    )
    main_attack_text: str = Field(..., description="主攻方向/主要威胁动态文字描述")
    main_attack_bearing: float = Field(
        ..., ge=0.0, le=360.0, description="主攻方向宏观聚类方位角 (度)"
    )
    # {要地名: 威胁指数}
    asset_threats: Dict[str, float] = Field(
        ..., description="各要地承受的最高威胁指数映射 {要地名: 威胁指数}"
    )
    priority_order: List[str] = Field(
        ..., description="处置优先级队列 (目标批号列表，按威胁降序+TCPA升序)"
    )
    # 全局大屏滚动的红/橙/黄告警文字列表。
    alerts: List[str] = Field(default_factory=list, description="全局红/橙/黄分级告警事件文本列表")
    target_summaries: List[TargetSummaryItem] = Field(..., description="逐目标态势详情摘要数组")


# ==============================================================================
# 五、算子 4：防御筹划与行动方案生成算子 (plan_generation)
# ==============================================================================


class DefenseUnit(StrictModel):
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


class CapabilitySpec(StrictModel):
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


class FeatureRule(StrictModel):
    """特征消减与工况衰减规则"""
    condition: str = Field(..., description="触发条件表达式 (如 'rcs < 0.1', 'wave_height > 1.5')")
    degrade_factor: float = Field(..., ge=0.0, le=1.0, description="能力成功率/航速衰减系数")
    affected_capability: str = Field(..., description="受影响的能力名称")


class IntentPolicy(StrictModel):
    """意图-处置行动策略规则"""
    intent_type: str = Field(..., description="意图枚举 (如 'benign', 'recon', 'attack')")
    policy_description: str = Field(..., description="处置策略策略指导原则说明")
    allowed_max_force: str = Field(..., description="允许采取的最大武力/处置等级")


class DefenseKnowledge(StrictModel):
    """防御知识图谱 JSON 直传对象"""
    units: List[DefenseUnit] = Field(..., description="我方防御实体装备阵列")
    capabilities: List[CapabilitySpec] = Field(..., description="装备作战能力矩阵")
    feature_rules: List[FeatureRule] = Field(default_factory=list, description="战场工况衰减规则")
    intent_policies: List[IntentPolicy] = Field(default_factory=list, description="意图处置行动策略映射")


class ScenarioOut(StrictModel):
    """GET /v1/operators/scenario 响应：版本 + 数据。

    每次响应序列化产出全新对象（深拷贝语义），调用方污染不影响真相源。
    """
    version: str = Field(..., description="想定数据版本（backend 侧观测对齐用）")
    data: Scenario = Field(..., description="想定数据")


class KnowledgeOut(StrictModel):
    """GET /v1/operators/knowledge 响应：版本 + 数据。"""
    version: str = Field(..., description="知识库数据版本（backend 侧观测对齐用）")
    data: DefenseKnowledge = Field(..., description="知识库数据")


class PlanGenerationInput(StrictModel):
    """方案生成算子 输入参数 (Arguments)"""
    targets: List[TargetSchema] = Field(..., description="待处置目标列表 (TARGET_SCHEMA)")
    scenario: Scenario = Field(..., description="想定上下文")
    intent_results: Optional[Dict[str, IntentResult]] = Field(
        None, description="预计算意图映射字典 {目标id: intent 字典}；未提供时内部自算"
    )
    threat_results: Optional[Dict[str, ThreatResult]] = Field(
        None, description="预计算威胁映射字典 {目标id: threat 字典}；未提供时内部自算"
    )
    # 提供知识图谱数据
    knowledge: Optional[DefenseKnowledge] = Field(
        None, description="防御知识图谱直传对象 (优先级高于 knowledge_dir)"
    )
    knowledge_dir: Optional[str] = Field(
        None, description="知识图谱本地目录路径 (含 units.json / tactics.json)"
    )


class PlanSummary(StrictModel):
    """全局方案分类统计概要"""
    global_threat_level: str = Field(..., description="全局威胁等级")
    global_level_label: str = Field(..., description="全局威胁等级中文标签")
    # 全场共发现多少个目标。
    n_targets: int = Field(..., description="全局分析目标总数")
    n_intercepted: int = Field(..., description="成功分配拦截/处置资源的目标数")
    n_monitored: int = Field(..., description="仅实施跟踪监视的目标数")
    n_constrained: int = Field(..., description="因资源消耗或规则受限未能拦截的目标数")
    n_skipped: int = Field(..., description="主动跳过不处置的目标数")
    graph_nodes: int = Field(..., description="知识图谱检索遍历节点总数")
    graph_edges: int = Field(..., description="知识图谱检索遍历关系边总数")


class SoftKillAllocation(StrictModel):
    """软杀伤/非致命处置分配载荷"""
    unit: str = Field(..., description="执行单元编号或名称")
    capability: str = Field(..., description="采用的软杀伤能力名称")
    effective_pk: float = Field(..., ge=0.0, le=1.0, description="实际有效作用成功率")
    # 以当前规划发起时刻为零点，该软杀伤动作启动执行的时间偏移量（秒）。
    execution_time: int = Field(..., description="预定实施的相对时刻秒数")


class InterceptLayerItem(StrictModel):
    """分层硬杀伤拦截明细 (梯次防御层)"""
    layer: Literal["outer", "middle", "inner", "terminal"] = Field(..., description="梯次拦截层级")
    unit: str = Field(..., description="分派的执行武器单元名称")
    capability: str = Field(..., description="调用的拦截能力名称")
    # 从当前时刻算起，火控系统扣动扳机、点火发射的相对秒数
    launch_time_offset: int = Field(..., description="发射/启动时刻偏移 (s)")
    # 从当前时刻算起，交会拦截的时间
    intercept_time_offset: int = Field(..., description="交会拦截/击中时刻偏移 (s)")
    effective_pk: float = Field(
        ..., ge=0.0, le=1.0, description="环境衰减校正后的单发有效杀伤概率"
    )


class SingleTargetAction(StrictModel):
    """单目标微观行动指令"""
    action_id: str = Field(..., description="指令唯一编号")
    time_offset: int = Field(..., description="动作触发相对秒数")
    # 负责接单并亲自执行该战术动作的物理装备
    actor: str = Field(..., description="执行主体单元")
    instruction: str = Field(..., description="具体战术行动指令文本")


class TargetPlanItem(StrictModel):
    """逐目标方案项明细"""
    tid: str = Field(..., description="目标批号")
    name: str = Field(..., description="目标名称")
    intent_label: str = Field(..., description="意图中文标签")
    threat_index: float = Field(..., description="威胁指数")
    threat_level_label: str = Field(..., description="威胁等级中文标签")
    tcpa_s: float = Field(..., description="相遇剩余秒数 TCPA (s)")
    # 告诉指挥官为什么这么办
    policy_note: str = Field(..., description="意图策略匹配解释说明")
    # 是否仅做雷达监视
    monitor_only: bool = Field(..., description="是否仅监视跟踪")
    assigned: bool = Field(..., description="是否成功分配防御资源")
    skip_reason: Optional[str] = Field(None, description="跳过处置或分配失败的具体原因")
    # 软杀伤分配载荷
    soft_kill: Optional[SoftKillAllocation] = Field(None, description="软杀伤/通信规劝方案")
    # 硬杀伤拦截梯次数组
    intercept_layers: List[InterceptLayerItem] = Field(
        default_factory=list, description="分层梯次硬拦截数组"
    )
    cumulative_pk: float = Field(
        0.0, ge=0.0, le=1.0, description="多层累计抗击成功率: 1 - Π(1 - Pk_i)"
    )
    actions: List[SingleTargetAction] = Field(
        default_factory=list, description="单目标行动时间轴动作序列"
    )


class TimelineEvent(StrictModel):
    """全场统一步调行动时间轴 (按时刻升序排列)"""
    t_offset_s: int = Field(..., description="相对起始时刻秒数")
    tid: str = Field(..., description="动作关联的目标批号")
    actor: str = Field(..., description="执行主体装备/单元")
    action: str = Field(..., description="标准战术动作指令文本")


class ResourceUsageItem(StrictModel):
    """防御资源占用审计 (仅列出已调用的装备单元)"""
    uid: str = Field(..., description="装备单元编号")
    name: str = Field(..., description="装备单元名称")
    kind: str = Field(..., description="装备种类")
    asset: str = Field(..., description="依托部署的防护要地名称")
    used: int = Field(..., description="本次方案消耗占用量 (如弹药发数、出动架次)")
    magazine: int = Field(..., description="消耗后剩余库存容量")


class PlanGenerationOutput(StrictModel):
    """方案生成算子 输出参数 (Output)"""
    summary: PlanSummary = Field(..., description="全局方案统计概要")
    target_plans: List[TargetPlanItem] = Field(..., description="逐目标方案项明细数组")
    timeline: List[TimelineEvent] = Field(..., description="全场统一步调时间轴")
    resource_usage: List[ResourceUsageItem] = Field(..., description="防御资源占用明细")
    # 为指挥员生成的一篇格式严整、文风干练的军事中文研判及筹划方案报告
    plan_text: str = Field(..., description="中文决策方案报告全文 (含分层明细、时间线、资源占用)")


__all__ = [
    "TrackPoint",
    "TargetSchema",
    "Asset",
    "Zone",
    "Scenario",
    "FeaturesSummary",
    "EvidenceItem",
    "IntentResult",
    "IntentType",
    "ALL_INTENTS",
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
    "SoftKillAllocation",
    "InterceptLayerItem",
    "SingleTargetAction",
    "TargetPlanItem",
    "TimelineEvent",
    "ResourceUsageItem",
    "PlanGenerationOutput",
]

# 供受限表达式求值白名单使用的字段类型标记（Any 仅为类型检查器友好）
_ALLOWED_EXPR_FIELDS: tuple[str, ...] = (
    "rcs",
    "speed",
    "alt",
    "wave_height",
    "visibility",
)
