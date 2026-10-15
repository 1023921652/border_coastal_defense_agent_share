"""意图研判算子（assess_intent）——D-S 证据理论实现。

从物理属性 / 时空航迹 / 地理防区独立构建 6 类证据体，Dempster 逐对
组合（记录冲突因子 K），BetP 决策概率给出主意图与置信度。
确定性纯函数，无随机源。
"""
from __future__ import annotations

from app.operators.features import extract_features
from app.schemas import (
    ALL_INTENTS,
    AssessIntentInput,
    AssessIntentOutput,
    EvidenceItem,
    FeaturesSummary,
    IntentResult,
    Scenario,
    TargetSchema,
)

# 意图中文标签
INTENT_LABELS: dict[str, str] = {
    "benign": "良性活动",
    "recon": "侦察活动",
    "feint": "佯动欺骗",
    "attack": "攻击突防",
}
AMBIGUOUS_LABEL = "意图待定"

# 决策阈值：裕度不足或不确定度过大 → 意图待定
_MIN_MARGIN = 0.15
_MAX_UNCERTAINTY = 0.45

# 区域严格度关键词（zone 文本命中即视为核心禁区）
_CORE_ZONE_KEYWORDS = ("核心", "禁区", "禁飞", "禁航")


def _is_core_zone(zone_text: str) -> bool:
    return any(k in zone_text for k in _CORE_ZONE_KEYWORDS)


# ---- 证据构建（Σ 每条 mass ≤ 1，余量为 m(Θ)） ----


def build_evidence(target: TargetSchema, feat: dict) -> list[EvidenceItem]:
    """6 类证据体：能力 / 敌我 / 区域 / 接近 / 机动 / 趋势。"""
    ev: list[EvidenceItem] = []

    # ① 能力证据：隐身（rcs 小）+ 无人平台 → 侦察/佯动属性强
    if target.rcs < 0.1:
        ev.append(EvidenceItem(propositions=["recon", "feint"], mass=0.55))
    elif target.rcs > 5.0:
        ev.append(EvidenceItem(propositions=["attack"], mass=0.45))

    # ② 敌我证据：hostile 直接偏向攻击；friendly 强 benign
    if target.iff == "hostile":
        ev.append(EvidenceItem(propositions=["attack", "feint"], mass=0.65))
    elif target.iff == "friendly":
        ev.append(EvidenceItem(propositions=["benign"], mass=0.85))
    else:  # unknown：轻微侦察嫌疑
        ev.append(EvidenceItem(propositions=["recon", "benign"], mass=0.30))

    # ③ 区域证据：越核心禁区 → 攻击；外围监控带 → 侦察
    if _is_core_zone(feat["zone"]):
        ev.append(EvidenceItem(propositions=["attack"], mass=0.60))
    elif feat["zone"] != "公海/无管制区":
        ev.append(EvidenceItem(propositions=["recon"], mass=0.40))

    # ④ 接近证据：CPA 小 + TCPA 短 → 攻击迫近；CPA 大 → 良性
    if feat["cpa"] < 5.0 and 0 < feat["tcpa"] < 900:
        ev.append(EvidenceItem(propositions=["attack"], mass=0.50))
    elif feat["cpa"] > 20.0:
        ev.append(EvidenceItem(propositions=["benign"], mass=0.45))

    # ⑤ 机动证据：运动模式直判
    m = feat["maneuver"]
    if m == "直线突防":
        ev.append(EvidenceItem(propositions=["attack"], mass=0.55))
    elif m in ("低速徘徊侦察", "平行基线巡航"):
        ev.append(EvidenceItem(propositions=["recon"], mass=0.50))
    elif m == "多次急转规避":
        ev.append(EvidenceItem(propositions=["feint", "recon"], mass=0.45))
    elif m == "加速机动":
        ev.append(EvidenceItem(propositions=["attack", "feint"], mass=0.40))

    # ⑥ 趋势证据：近期是否持续接近要地
    dists = feat["distance_to_assets"]
    if dists:
        nearest_d = min(dists.values())
        if nearest_d < 15.0 and 0 < feat["tcpa"] < 1800:
            ev.append(EvidenceItem(propositions=["attack", "recon"], mass=0.35))
        elif nearest_d > 40.0:
            ev.append(EvidenceItem(propositions=["benign"], mass=0.30))

    # 每条 mass 已 ≤ 0.85，证据间独立；不足 6 类时按已有证据融合
    return ev


# ---- Dempster 组合 ----


def _combine2(m1: dict[frozenset, float], m2: dict[frozenset, float]) -> tuple[dict[frozenset, float], float]:
    """两批 mass 函数 Dempster 正交组合。返回 (合并后 mass, 冲突因子 K)。

    命题用 frozenset 表示（含空集 Θ=全集）；交集为空即冲突，质量归入
    归一化分母 (1-K)。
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


def _to_mass_funcs(evidence: list[EvidenceItem]) -> list[dict[frozenset, float]]:
    """证据体列表 → mass 函数列表：子集命题 + 余量 m(Θ)。"""
    theta = frozenset(ALL_INTENTS)
    out: list[dict[frozenset, float]] = []
    for e in evidence:
        f: dict[frozenset, float] = {frozenset(e.propositions): e.mass}
        rest = 1.0 - e.mass
        if rest > 1e-9:
            f[theta] = rest
        out.append(f)
    return out


def _betp(m: dict[frozenset, float]) -> dict[str, float]:
    """决策概率（pignistic 变换）：BetP(A) = Σ_{B: A∈B} m(B)/|B| / (1-m(Θ))。

    复合命题的质量均摊给其每个单例，保证 Σ BetP = 1。"""
    theta = frozenset(ALL_INTENTS)
    m_theta = m.get(theta, 0.0)
    denom = 1.0 - m_theta
    if denom <= 1e-9:
        return {i: 0.25 for i in ALL_INTENTS}  # 全不确定 → 均匀分布
    out = {i: 0.0 for i in ALL_INTENTS}
    for props, mass in m.items():
        if props == theta or not props:  # 值比较：frozenset 不驻留，is 会漏判
            continue
        share = mass / len(props)
        for i in props:
            out[i] += share
    return {i: v / denom for i, v in out.items()}


def fuse_intent(target: TargetSchema, scenario: Scenario) -> tuple[IntentResult, dict]:
    """意图融合主函数：返回 (IntentResult, features dict)。"""
    feat = extract_features(target, scenario)
    evidence = build_evidence(target, feat)

    theta = frozenset(ALL_INTENTS)
    if not evidence:  # 无任何证据（理论不可达，防御性兜底）
        combined, conflicts = {theta: 1.0}, []
    else:
        mass_funcs = _to_mass_funcs(evidence)
        combined = mass_funcs[0]
        conflicts: list[float] = []
        for mf in mass_funcs[1:]:
            combined, k = _combine2(combined, mf)
            conflicts.append(k)

    betp = _betp(combined)
    ranked = sorted(betp.items(), key=lambda kv: kv[1], reverse=True)
    primary, conf = ranked[0]
    margin = ranked[0][1] - ranked[1][1]
    uncertainty = combined.get(theta, 0.0)
    ambiguous = margin < _MIN_MARGIN or uncertainty > _MAX_UNCERTAINTY

    result = IntentResult(
        primary_intent=primary,
        primary_label=AMBIGUOUS_LABEL if ambiguous else INTENT_LABELS[primary],
        confidence=round(conf, 4),
        margin=round(margin, 4),
        uncertainty=round(uncertainty, 4),
        ambiguous=ambiguous,
        betp={i: round(v, 4) for i, v in betp.items()},
        conflicts=conflicts,
        evidence=evidence,
    )
    return result, feat


async def assess_intent(req: AssessIntentInput) -> AssessIntentOutput:
    intent, feat = fuse_intent(req.target, req.scenario)
    return AssessIntentOutput(
        tid=req.target.id,
        name=req.target.name,
        intent=intent,
        features_summary=FeaturesSummary.model_validate(feat),
    )
