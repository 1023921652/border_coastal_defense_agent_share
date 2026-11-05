"""威胁评估算子（evaluate_threat）——AHP 准则权重 + 梯形隶属度模糊综合评判。

C1 目标能力 / C2 意图威胁 / C3 时空紧迫（air·surface 分域尺度）/
C4 要地价值 → AHP 权重加权平均算子 M(·,⊕) → 四档梯形隶属度模糊关系 R
→ 等级质心加权和 → 线性归一 [0,1] → 四级等级（0.32/0.55/0.75 阈值）。

AHP 判断矩阵常量在模块加载时特征值法求权 + CR 复核，CR ≥ 0.1
启动期抛错 fail-fast（防常量被误改后静默产出非法权重）。
"""
from __future__ import annotations

from app.operators.features import clamp01, extract_features, nearest_asset
from app.operators.intent import fuse_intent
from app.schemas import (
    EvaluateThreatInput,
    EvaluateThreatOutput,
    FeaturesSummary,
    IntentResult,
    Scenario,
    THREAT_THRESHOLDS,
    ThreatCriteria,
    ThreatLevelEnum,
    ThreatResult,
    TargetSchema,
    THREAT_LEVEL_LABELS,
)

# ==============================================================================
# AHP 权重（C1 目标能力 / C2 意图威胁 / C3 时空紧迫 / C4 要地价值）
# ==============================================================================

# 判断矩阵（1~9 标度，行/列序 C1,C2,C3,C4；设计一致性 CR < 0.1）
_AHP_MATRIX = [
    [1.0, 1 / 3, 1 / 2, 2.0],
    [3.0, 1.0, 2.0, 4.0],
    [2.0, 1 / 2, 1.0, 3.0],
    [0.5, 1 / 4, 1 / 3, 1.0],
]
_RI_TABLE = {1: 0.0, 2: 0.0, 3: 0.58, 4: 0.90, 5: 1.12}  # 随机一致性指标


def _principal_eigen(matrix: list[list[float]]) -> tuple[list[float], float]:
    """幂迭代求主特征向量与主特征值（纯 Python，4×4 收敛极快）。"""
    n = len(matrix)
    v = [1.0 / n] * n
    for _ in range(200):
        w = [sum(matrix[i][j] * v[j] for j in range(n)) for i in range(n)]
        norm = sum(w)
        if norm <= 1e-12:
            break
        v = [x / norm for x in w]
    lam = sum(
        sum(matrix[i][j] * v[j] for j in range(n)) / v[i] if v[i] > 1e-12 else 0.0
        for i in range(n)
    ) / n
    total = sum(v)
    weights = [x / total for x in v] if total > 1e-12 else [1.0 / n] * n
    return weights, lam


def _ahp_weights(matrix: list[list[float]]) -> list[float]:
    n = len(matrix)
    weights, lam_max = _principal_eigen(matrix)
    ci = (lam_max - n) / (n - 1) if n > 1 else 0.0
    ri = _RI_TABLE.get(n, 1.32)
    cr = ci / ri if ri > 0 else 0.0
    if cr >= 0.1:
        raise RuntimeError(
            f"AHP 判断矩阵一致性不足: CR={cr:.4f} ≥ 0.1（常量被误改，启动期 fail-fast）"
        )
    s = sum(weights)
    return [w / s for w in weights]  # 归一保证 Σ=1


# 模块加载期求权 + CR 复核（fail-fast）
AHP_WEIGHTS = _ahp_weights(_AHP_MATRIX)  # (C1, C2, C3, C4)
AHP_CR = (
    (_principal_eigen(_AHP_MATRIX)[1] - 4) / 3 / 0.90
)  # 供测试断言 CR < 0.1

# ==============================================================================
# C1~C4 准则打分
# ==============================================================================

# 类型能力先验（突防/打击能力量级）
_TYPE_CAPABILITY: dict[str, float] = {
    "cruise_missile": 0.95,
    "anti_ship_missile": 0.95,
    "fighter": 0.85,
    "bomber": 0.85,
    "destroyer": 0.75,
    "missile_boat": 0.70,
    "uav": 0.55,
    "unknown": 0.50,
    "recon": 0.50,
    "helicopter": 0.45,
    "armed_fishing": 0.45,
    "survey_ship": 0.30,
    "merchant": 0.20,
    "civil": 0.15,
}

# C2 意图攻击性（betp 加权用）
_INTENT_DANGER: dict[str, float] = {
    "confrontation": 1.00,
    "approach": 0.85,
    "suspicious": 0.65,
    "shadowing": 0.50,
    "evading": 0.45,
    "recon": 0.40,
    "patrol": 0.15,
    "normal_transit": 0.05,
}

# C3 分域紧迫尺度：距离档 (km) 与时间档 (s) —— 空中速度尺度大时间窗短
_C3_RANGE_BANDS = {"air": (15.0, 30.0, 60.0), "surface": (5.0, 10.0, 20.0)}
_C3_TCPA_BANDS = {"air": (300.0, 900.0, 1800.0), "surface": (600.0, 1800.0, 3600.0)}


def _c1_capability(target: TargetSchema, feat: dict) -> float:
    s = _TYPE_CAPABILITY.get(target.type.value, 0.5)
    if target.rcs < 0.1:
        s += 0.15  # 强隐身 → 突防能力增强
    elif target.rcs > 10.0:
        s -= 0.05  # 大截面 → 易被发现
    return clamp01(s)


def _c2_intent(betp: dict[str, float], iff: str) -> float:
    base = sum(_INTENT_DANGER.get(k, 0.3) * v for k, v in betp.items())
    if iff == "hostile":
        base = base * 1.15 + 0.05
    elif iff == "friendly":
        base *= 0.3
    return clamp01(base)


def _band_score(x: float, bands: tuple[float, float, float]) -> float:
    """四档阶梯打分：越界近档分越高（1.0/0.7/0.4/0.1）。"""
    b1, b2, b3 = bands
    if x < b1:
        return 1.0
    if x < b2:
        return 0.7
    if x < b3:
        return 0.4
    return 0.1


def _c3_urgency(feat: dict) -> float:
    domain = feat["domain"]
    pa = feat["primary_asset"]
    range_km, tcpa, closing = pa["range_km"], pa["tcpa_s"], pa["closing"]

    d_score = _band_score(range_km, _C3_RANGE_BANDS[domain])
    if closing and tcpa > 0:
        t_score = _band_score(tcpa, _C3_TCPA_BANDS[domain])
    else:
        t_score = 0.1  # 远离 → 时间紧迫归最低档
    return clamp01(0.45 * d_score + 0.45 * t_score + 0.10 * (1.0 if closing else 0.0))


def _c4_asset_value(feat: dict, scenario: Scenario) -> tuple[float, str]:
    """要地价值：首要受威胁要地 importance（警戒圈内直取，圈外距离衰减）。

    返回 (分值, 要地名)。"""
    pa = feat["primary_asset"]
    name = pa["name"]
    asset = next((a for a in scenario.assets if a.name == name), None)
    if asset is None:  # 空想定退化的虚拟要地
        return clamp01(0.5), name
    if pa["range_km"] <= asset.alert_radius:
        v = asset.importance
    else:
        v = asset.importance * max(0.0, 1.0 - (pa["range_km"] - asset.alert_radius) / 30.0)
    return clamp01(v), name


# ==============================================================================
# 模糊综合评判
# ==============================================================================

# 四档梯形隶属度参数 (a,b,c,d)：升边 (a,b)、平台 [b,c]、降边 (c,d)；相邻档互补
_TRAPEZOIDS = (
    (-0.10, -0.05, 0.20, 0.35),  # 低
    (0.20, 0.35, 0.55, 0.70),    # 中
    (0.55, 0.70, 0.80, 0.90),    # 高
    (0.80, 0.90, 1.05, 1.10),    # 严重
)
# 等级质心（去模糊化权重）
_LEVEL_CENTROIDS = (0.10, 0.40, 0.65, 0.90)


def _trapezoid_membership(x: float, a: float, b: float, c: float, d: float) -> float:
    if x <= a or x >= d:
        return 0.0
    if b <= x <= c:
        return 1.0
    if x < b:
        return (x - a) / (b - a)
    return (d - x) / (d - c)


def fuzzy_evaluate(scores: tuple[float, float, float, float]) -> float:
    """加权平均算子 M(·,⊕) 模糊综合评判 → [0,1] 威胁指数。

    R[i][j] = 准则 i 对等级 j 的梯形隶属度；B = W·R 归一；
    指数 = 等级质心加权和线性归一到 [0,1]（质心域 [0.1,0.9] → (raw-0.1)/0.8）。
    """
    r_matrix = [
        [_trapezoid_membership(s, *params) for params in _TRAPEZOIDS]
        for s in scores
    ]
    b_vec = [
        sum(AHP_WEIGHTS[i] * r_matrix[i][j] for i in range(4)) for j in range(4)
    ]
    total = sum(b_vec)
    if total <= 1e-9:  # 数值边界（理论不可达）：均匀分布兜底
        b_vec = [0.25] * 4
        total = 1.0
    b_vec = [v / total for v in b_vec]
    raw = sum(b * c for b, c in zip(b_vec, _LEVEL_CENTROIDS))
    return clamp01((raw - _LEVEL_CENTROIDS[0]) / (_LEVEL_CENTROIDS[-1] - _LEVEL_CENTROIDS[0]))


def level_of(index: float) -> ThreatLevelEnum:
    """四级等级（左闭右开阈值 0.32/0.55/0.75）。"""
    if index >= THREAT_THRESHOLDS[2]:
        return ThreatLevelEnum.severe
    if index >= THREAT_THRESHOLDS[1]:
        return ThreatLevelEnum.high
    if index >= THREAT_THRESHOLDS[0]:
        return ThreatLevelEnum.moderate
    return ThreatLevelEnum.low


# ==============================================================================
# 算子核心
# ==============================================================================


def evaluate_threat_core(
    target: TargetSchema,
    scenario: Scenario,
    intent_result: IntentResult | None = None,
) -> tuple[ThreatResult, IntentResult, dict]:
    """威胁核心：返回 (ThreatResult, IntentResult, features dict)。

    intent_result 回灌有效则跳过内部意图计算（链式语义）。"""
    if intent_result is None:
        intent_result, feat = fuse_intent(target, scenario)
    else:
        feat = extract_features(target, scenario)

    c1 = _c1_capability(target, feat)
    c2 = _c2_intent(intent_result.betp, target.iff)
    c3 = _c3_urgency(feat)
    c4, primary_asset = _c4_asset_value(feat, scenario)

    index = fuzzy_evaluate((c1, c2, c3, c4))
    level = level_of(index)

    threat = ThreatResult(
        threat_index=round(index, 4),
        threat_level=level,
        level_label=THREAT_LEVEL_LABELS[level.value],
        criteria=ThreatCriteria(
            **{
                "目标能力": round(c1, 4),
                "意图威胁": round(c2, 4),
                "时空紧迫": round(c3, 4),
                "要地价值": round(c4, 4),
            }
        ),
        primary_asset=primary_asset,
    )
    return threat, intent_result, feat


async def evaluate_threat(req: EvaluateThreatInput) -> EvaluateThreatOutput:
    threat, intent, feat = evaluate_threat_core(
        req.target, req.scenario, req.intent_result
    )
    return EvaluateThreatOutput(
        tid=req.target.id,
        name=req.target.name or req.target.id,
        threat=threat,
        intent=intent,
        features_summary=FeaturesSummary.model_validate(feat),
    )
