"""态势定级（Priority Classifier）——P0/P1/P2 唯一定级路径（智能体外部）。

态势分级不由海防智能体（LLM）判定，而由态势综合算子输出的
global_threat_level（low/moderate/high/severe，2026-11 规范 v2 四级）确定性映射：
- severe（严重）→ P0
- high（重要）→ P1
- moderate / low（一般/低）→ P2

纯映射无状态、确定性、毫秒级——LLM 失败/抖动不影响分级；global_threat_level
缺失或未知值 → P2（宁可不升级）。TargetSnapshot 是研判矩阵构建元素
（assembly.build_matrix 消费），与定级逻辑无关，顺带寄居本文件。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# ============ 定级映射（业务常量，不进 Settings） ============
# operator AssessSituationOutput.global_threat_level → priority
_PRIORITY_BY_GLOBAL = {
    "severe": "P0",
    "high": "P1",
    "moderate": "P2",
    "low": "P2",
}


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


def classify_priority(global_threat_level: str | None) -> str:
    """态势综合算子 global_threat_level → priority。

    唯一定级路径（智能体外部确定性映射）：severe→P0 / high→P1 /
    moderate、low→P2；缺失/未知值 → P2（宁可不升级，仅 WARN 不抛）。
    """
    key = (global_threat_level or "").strip().lower()
    priority = _PRIORITY_BY_GLOBAL.get(key)
    if priority is None:
        logger.warning(
            "[maritime] global_threat_level 未知值 %r，按 P2 处置", global_threat_level
        )
        return "P2"
    return priority
