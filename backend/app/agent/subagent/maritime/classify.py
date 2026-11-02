"""分级兜底（Fallback Classifier）——智能体 LLM 失败/校验不过时的纯阈值规则。

海防 graph 每轮必推，P0/P1/P2 分级主路径是海防智能体（LLM 凭 maritime-auto
thread 历史推送态势记忆判定，输出 JSON 的 priority 字段）；本模块只在
智能体降级（构建/LLM/超时/校验不过 → None）时兜底——纯阈值规则无状态、
确定性、毫秒级，抖动也只影响一轮（下一拍 LLM 恢复即接管）。

规则（任一命中取最高，威胁指数 0-1 制对齐 operator ThreatResult）：
- P0：任一目标越核心禁区（zone 文本命中禁区关键词）/ hostile 且威胁指数 ≥0.75
- P1：任一目标威胁指数 ≥0.60 / 机动模式含「突防/急转/加速」/ TCPA < 300s
- P2：以上皆未命中（常态巡拭——指控中央卡不显示，只进研判流水与数据面）

阈值归属铁律：算法阈值（0.75/0.60/300s）是本文件业务常量；运行参数（定时器
周期）在 config.py Settings。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ============ 算法阈值（业务常量，不进 Settings） ============
P0_INDEX = 0.75   # 威胁指数达此线且敌性 → P0（operator severe 档）
P1_INDEX = 0.60   # 威胁指数达此线 → P1（operator high 档）
P1_TCPA_S = 300.0  # 会遇剩余时间低于此线 → P1（紧迫抵近）

# 核心禁区关键词（与 operator intent._CORE_ZONE_KEYWORDS 同语义；「领海」
# 对齐领海禁航区/领海线命名）
_CORE_ZONE_KEYWORDS = ("核心", "禁区", "禁飞", "禁航", "领海")
# P1 级机动模式关键词（operator classify_maneuver 输出子串）
_MOTION_WARN_KEYWORDS = ("突防", "急转", "加速", "逃逸")


@dataclass
class TargetSnapshot:
    """单目标本轮研判快照（graph matrix 构建元素；dict 形状与 vars(s) 对齐）。

    字段面对齐 operator 新契约：意图 IntentResult / 威胁 ThreatResult /
    特征 FeaturesSummary 的关键子集。
    """

    target_id: str
    name: str = "不明目标"
    type: str = "unknown"
    type_label: str = "不明目标"
    iff: str = "unknown"
    intent_label: str = "意图待定"
    primary_intent: str = "unknown"
    confidence: float = 0.0
    ambiguous: bool = False
    threat_index: float = 0.0
    threat_level: str = "low"
    threat_level_label: str = "低"
    primary_asset: str = ""
    zone: str = "公海/无管制区"
    maneuver: str = "常规巡航"
    cpa: float = 0.0
    tcpa: float = 0.0
    domain: str = "surface"
    status: str = "ok"   # ok / failed（算子降级）


def classify_priority(matrix: dict[str, dict]) -> tuple[str, str]:
    """规则兜底分级：matrix（TargetSnapshot.vars 形状的 dict，对齐
    assembly.build_matrix 输出）→ (priority, reason)。无状态纯函数。

    算子降级（status=failed）目标不参与判定（结论不可信，宁可不升级）。
    """
    p0_reasons: list[str] = []
    p1_reasons: list[str] = []

    for tid, s in matrix.items():
        if s.get("status") != "ok":
            continue
        zone = s.get("zone") or ""
        if any(k in zone for k in _CORE_ZONE_KEYWORDS):
            p0_reasons.append(f"{tid} 已越入{zone}")
        index = float(s.get("threat_index") or 0.0)
        if s.get("iff") == "hostile" and index >= P0_INDEX:
            p0_reasons.append(f"{tid} 敌性目标威胁指数 {index:.2f}")
        elif index >= P1_INDEX:
            p1_reasons.append(f"{tid} 威胁指数 {index:.2f}")
        maneuver = s.get("maneuver") or ""
        if any(k in maneuver for k in _MOTION_WARN_KEYWORDS):
            p1_reasons.append(f"{tid} 机动异常（{maneuver}）")
        tcpa = float(s.get("tcpa") or 0.0)
        if 0 < tcpa < P1_TCPA_S:
            p1_reasons.append(f"{tid} {int(tcpa)}s 后抵近要地")

    if p0_reasons:
        return "P0", "；".join(p0_reasons)
    if p1_reasons:
        return "P1", "；".join(p1_reasons)
    return "P2", "常态巡拭（规则兜底分级）"
