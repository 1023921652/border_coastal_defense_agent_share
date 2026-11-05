"""意图研判算子（assess_intent）——E1~E6 六证据 BPA + Dempster 逐级融合 + BetP 决策。

从物理属性（类型/敌我）、时空运动（逼近/高度/机动/速度）、地理防区
（海域剖面/边境平行）独立构建 6 类证据体（8 类意图命题域），Dempster
逐级组合（记录 E2~E6 共 5 个冲突因子 K，K>0.95 冲突退化不崩），
BetP 决策概率（m(A) + m(Θ)/8 均摊）给出主意图/置信度/裕度。
确定性纯函数，无随机源。
"""
from __future__ import annotations

from app.operators.features import (
    angle_between_deg,
    extract_features,
    heading_deg,
    locate_zone_deepest,
    min_angle_to_border,
    recent_track,
)
from app.schemas import (
    ALL_INTENTS,
    AMBIGUOUS_LABEL,
    CONFIDENCE_MIN,
    EVIDENCE_KEYS,
    MARGIN_MIN,
    UNCERTAINTY_MAX,
    AssessIntentInput,
    AssessIntentOutput,
    EvidenceItem,
    FeaturesSummary,
    IntentResult,
    INTENT_LABELS,
    Scenario,
    TargetSchema,
)

# 敌侧半区中心方位（enemy_side → 方位角：north=0°，south=180°）
_ENEMY_SIDE_BEARING = {"north": 0.0, "south": 180.0}

# E2/E3 分域时间窗（s）：空中窗口短、水面尺度缓
_APPROACH_TCPA_S = {"air": 600.0, "surface": 1800.0}
_LOW_ALT_KM = 0.3
_HIGH_ALT_KM = 5.0

# E5 匀高速分域阈值（km/s）：air ≈720km/h、surface ≈54km/h（29节级快艇）
_HIGH_SPEED_KMS = {"air": 0.20, "surface": 0.015}
_ACCEL_RATIO = 1.3
_DECEL_RATIO = 0.7


# ---- E1 类型敌我（type × iff 查表） ----

_E1_HOSTILE = {
    "fighter": ({"confrontation", "approach"}, 0.75),
    "bomber": ({"confrontation", "approach"}, 0.75),
    "cruise_missile": ({"confrontation", "approach"}, 0.75),
    "anti_ship_missile": ({"confrontation", "approach"}, 0.75),
    "destroyer": ({"confrontation", "approach"}, 0.65),
    "missile_boat": ({"confrontation", "approach"}, 0.65),
    "armed_fishing": ({"suspicious", "confrontation"}, 0.60),
    "uav": ({"suspicious", "recon"}, 0.55),
    "unknown": ({"suspicious", "recon"}, 0.55),
}
_E1_HOSTILE_DEFAULT = ({"approach", "confrontation"}, 0.45)
_E1_FRIENDLY = {
    "merchant": ({"normal_transit"}, 0.80),
    "civil": ({"normal_transit"}, 0.80),
}
_E1_FRIENDLY_DEFAULT = ({"patrol", "normal_transit"}, 0.70)
_E1_UNKNOWN = {
    "recon": ({"recon", "shadowing"}, 0.50),
    "survey_ship": ({"recon", "shadowing"}, 0.50),
    "uav": ({"suspicious", "recon"}, 0.45),
    "unknown": ({"suspicious", "recon"}, 0.45),
    "armed_fishing": ({"suspicious", "evading"}, 0.40),
}
_E1_UNKNOWN_DEFAULT = ({"normal_transit", "recon"}, 0.30)


def _e1(target: TargetSchema) -> list[EvidenceItem]:
    t = target.type.value
    if target.iff == "hostile":
        props, mass = _E1_HOSTILE.get(t, _E1_HOSTILE_DEFAULT)
    elif target.iff == "friendly":
        props, mass = _E1_FRIENDLY.get(t, _E1_FRIENDLY_DEFAULT)
    else:
        props, mass = _E1_UNKNOWN.get(t, _E1_UNKNOWN_DEFAULT)
    items = [EvidenceItem(propositions=sorted(props), mass=mass)]
    # 次命题：主证据外保留少量侦察/常规解释，避免单证据过度自信
    if mass >= 0.55:
        items.append(EvidenceItem(propositions=["recon"], mass=0.15))
    return items


# ---- E2 逼近态势（CPA/TCPA/closing + enemy_side 向心修正） ----


def _is_from_enemy_side(target: TargetSchema, scenario: Scenario) -> bool:
    """目标是否处于敌侧半区（向心修正：敌侧来向的逼近更可疑）。"""
    enemy_bearing = _ENEMY_SIDE_BEARING.get(scenario.enemy_side, 0.0)
    last = target.track[-1]
    to_target = heading_deg(
        last.x - scenario.center[0], last.y - scenario.center[1]
    )
    return angle_between_deg(to_target, enemy_bearing) < 90.0


def _e2(target: TargetSchema, scenario: Scenario, feat: dict) -> list[EvidenceItem]:
    pa = feat["primary_asset"]
    domain = feat["domain"]
    tcpa, closing = pa["tcpa_s"], pa["closing"]
    window = _APPROACH_TCPA_S[domain]

    if closing and 0 < tcpa < window:
        if _is_from_enemy_side(target, scenario):
            return [
                EvidenceItem(propositions=["approach", "confrontation"], mass=0.60),
                EvidenceItem(propositions=["recon"], mass=0.10),
            ]
        return [EvidenceItem(propositions=["approach", "confrontation"], mass=0.45)]
    if closing:
        return [EvidenceItem(propositions=["patrol", "normal_transit"], mass=0.25)]
    return [EvidenceItem(propositions=["evading", "normal_transit"], mass=0.40)]


# ---- E3 高度/海域剖面（air/surface 分域规则） ----


def _e3(target: TargetSchema, scenario: Scenario, feat: dict) -> list[EvidenceItem]:
    if feat["domain"] == "air":
        alt = feat["altitude_km"]
        if alt < _LOW_ALT_KM:
            return [EvidenceItem(propositions=["approach", "evading"], mass=0.45)]
        if alt > _HIGH_ALT_KM:
            return [EvidenceItem(propositions=["recon", "patrol"], mass=0.40)]
        return [EvidenceItem(propositions=["patrol", "shadowing"], mass=0.20)]

    # surface：按所处区域 kind 定剖面
    last = target.track[-1]
    z = locate_zone_deepest(last.x, last.y, scenario.zones)
    kind = z.kind.value if z is not None else "far"
    if kind in ("alert", "territorial_sea"):
        return [EvidenceItem(propositions=["approach", "confrontation"], mass=0.45)]
    if kind in ("identification", "contiguous_zone"):
        return [EvidenceItem(propositions=["suspicious", "recon"], mass=0.35)]
    if kind in ("early_warning", "eez"):
        return [EvidenceItem(propositions=["recon", "shadowing"], mass=0.25)]
    return [EvidenceItem(propositions=["normal_transit"], mass=0.20)]


# ---- E4 机动模式（5 枚举直判） ----

_E4 = {
    "loiter": ({"recon", "shadowing"}, 0.50),
    "snake": ({"suspicious", "evading"}, 0.50),
    "erratic": ({"suspicious", "evading"}, 0.50),
    "dive": ({"approach", "confrontation"}, 0.55),
    "straight": ({"normal_transit", "patrol"}, 0.25),
}


def _e4(feat: dict) -> list[EvidenceItem]:
    props, mass = _E4[feat["maneuver"].value]
    return [EvidenceItem(propositions=sorted(props), mass=mass)]


# ---- E5 速度剖面（末端运动学） ----


def _e5(target: TargetSchema, feat: dict) -> list[EvidenceItem]:
    domain = feat["domain"]
    speeds = [p.speed for p in recent_track(target.track)]  # km/s
    if len(speeds) < 2:
        return [EvidenceItem(propositions=[], mass=1.0)]  # 无剖面 → 全 Θ
    head, tail = speeds[0], speeds[-1]

    if tail > head * _ACCEL_RATIO and tail > 0:
        return [EvidenceItem(propositions=["approach", "confrontation"], mass=0.45)]
    if head > 0 and tail < head * _DECEL_RATIO:
        return [EvidenceItem(propositions=["patrol", "recon"], mass=0.30)]
    avg = sum(speeds) / len(speeds)
    if avg >= _HIGH_SPEED_KMS[domain]:
        return [EvidenceItem(propositions=["evading", "shadowing"], mass=0.35)]
    return [EvidenceItem(propositions=["normal_transit"], mass=0.15)]


# ---- E6 边境平行 ----


def _e6(target: TargetSchema, scenario: Scenario, feat: dict) -> list[EvidenceItem]:
    if feat["border_parallel"] and target.iff != "friendly":
        return [EvidenceItem(propositions=["shadowing", "suspicious"], mass=0.50)]
    # 垂直穿越且正在逼近 → 突防/闯入语义
    heading = feat["heading_deg"]
    if (
        feat["primary_asset"]["closing"]
        and min_angle_to_border(heading, scenario.border) > 65.0
    ):
        return [EvidenceItem(propositions=["approach", "normal_transit"], mass=0.30)]
    return [EvidenceItem(propositions=[], mass=1.0)]  # 与基线无关 → 全 Θ


# ---- 证据总装（六键恒存在，键序固定） ----


def build_evidence(
    target: TargetSchema, scenario: Scenario, feat: dict
) -> dict[str, list[EvidenceItem]]:
    builders = {
        "E1类型敌我": _e1(target),
        "E2逼近态势": _e2(target, scenario, feat),
        "E3高度/海域剖面": _e3(target, scenario, feat),
        "E4机动模式": _e4(feat),
        "E5速度剖面": _e5(target, feat),
        "E6边境平行": _e6(target, scenario, feat),
    }
    evidence = {key: builders[key] for key in EVIDENCE_KEYS}
    # 防御性校验：每键 Σmass ≤ 1（余量即 m(Θ)）
    for key, items in evidence.items():
        total = sum(i.mass for i in items)
        if total > 1.0 + 1e-6:
            raise ValueError(f"证据 {key} 质量总和超限: {total}")
    return evidence


# ---- Dempster 组合 ----


def _combine2(
    m1: dict[frozenset, float], m2: dict[frozenset, float]
) -> tuple[dict[frozenset, float], float]:
    """两批 mass 函数 Dempster 正交组合。返回 (合并后 mass, 冲突因子 K)。

    命题用 frozenset 表示（含空集 = Θ=全集）；交集为空即冲突，
    冲突质量归入归一化分母 (1-K)。
    """
    theta = frozenset(ALL_INTENTS)
    acc: dict[frozenset, float] = {}
    k = 0.0
    for a, ma in m1.items():
        for b, mb in m2.items():
            inter = a & b
            q = ma * mb
            if not inter and a != frozenset() and b != frozenset():
                k += q  # 空交集（双方均非 Θ）→ 冲突质量
                continue
            key = inter if inter else theta  # 任一方为 Θ → 交集为另一方；双 Θ → Θ
            acc[key] = acc.get(key, 0.0) + q
    denom = 1.0 - k
    if denom <= 1e-9:
        # 完全冲突（理论罕见）：放弃组合保留 m1，K 记 0.99 防归一爆炸
        return dict(m1), 0.99
    return {key: v / denom for key, v in acc.items()}, round(k, 4)


def _to_mass_funcs(evidence: dict[str, list[EvidenceItem]]) -> list[dict[frozenset, float]]:
    """六证据键 → mass 函数列表（键序即融合顺序）：每条命题 + 余量 m(Θ)。"""
    theta = frozenset(ALL_INTENTS)
    out: list[dict[frozenset, float]] = []
    for key in EVIDENCE_KEYS:
        f: dict[frozenset, float] = {}
        for e in evidence[key]:
            props = frozenset(e.propositions)
            f[props] = f.get(props, 0.0) + e.mass
        rest = 1.0 - sum(f.values())
        if rest > 1e-9:
            f[theta] = f.get(theta, 0.0) + rest
        out.append(f)
    return out


def _betp(m: dict[frozenset, float]) -> dict[str, float]:
    """pignistic 决策概率：BetP(A) = Σ_{B∋A} m(B)/|B| + m(Θ)/|Θ|。

    全集质量均摊给 8 个单例（不除 1−m(Θ)），保证 Σ BetP = 1。"""
    theta = frozenset(ALL_INTENTS)
    m_theta = m.get(theta, 0.0)
    out = {i: m_theta / len(ALL_INTENTS) for i in ALL_INTENTS}
    for props, mass in m.items():
        if not props or props == theta:  # Θ 已均摊；空集防漏
            continue
        share = mass / len(props)
        for i in props:
            out[i] += share
    return out


# ---- 融合主函数 ----


def fuse_intent(target: TargetSchema, scenario: Scenario) -> tuple[IntentResult, dict]:
    """意图融合主函数：返回 (IntentResult, features dict)。"""
    feat = extract_features(target, scenario)
    evidence = build_evidence(target, scenario, feat)

    theta = frozenset(ALL_INTENTS)
    mass_funcs = _to_mass_funcs(evidence)
    combined = mass_funcs[0]
    conflicts: list[float] = []
    for mf in mass_funcs[1:]:  # E2 ~ E6 逐级融合
        combined, k = _combine2(combined, mf)
        if k > 0.95:
            # 冲突退化：放弃本步融合结果，保留原 combined 并加重 m(Θ)
            bump = 0.5
            degraded = {key: v * (1.0 - bump) for key, v in combined.items()}
            degraded[theta] = degraded.get(theta, 0.0) + bump
            combined = degraded
        conflicts.append(round(k, 4))

    betp = _betp(combined)
    ranked = sorted(betp.items(), key=lambda kv: kv[1], reverse=True)
    primary, conf = ranked[0]
    margin = max(0.0, ranked[0][1] - ranked[1][1])
    uncertainty = combined.get(theta, 0.0)
    ambiguous = (
        conf < CONFIDENCE_MIN or margin < MARGIN_MIN or uncertainty > UNCERTAINTY_MAX
    )

    result = IntentResult(
        primary_intent=primary,
        primary_label=AMBIGUOUS_LABEL if ambiguous else INTENT_LABELS[primary],
        confidence=round(conf, 4),
        margin=round(margin, 4),
        uncertainty=round(uncertainty, 4),
        ambiguous=ambiguous,
        betp={i: round(v, 4) for i, v in betp.items()},
        conflicts=conflicts,
        evidence={key: items for key, items in evidence.items()},
    )
    return result, feat


async def assess_intent(req: AssessIntentInput) -> AssessIntentOutput:
    intent, feat = fuse_intent(req.target, req.scenario)
    return AssessIntentOutput(
        tid=req.target.id,
        name=req.target.name or req.target.id,
        intent=intent,
        features_summary=FeaturesSummary.model_validate(feat),
    )
