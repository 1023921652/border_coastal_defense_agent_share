"""研判矩阵元素（TargetSnapshot）——graph matrix 构建单一真相源。

旧 P0/P1/P2 定级映射（classify_priority）已随 V1.0 契约 situation 载荷删
priority 字段整体退役：全局威胁等级由态势综合算子 globalThreatLevel
（low/moderate/high/severe）直接承载，卡片/方案/前端全链不再消费 P0/P1/P2。

TargetSnapshot 字段面对齐 operator 算子规范 V1.0（camelCase）：
意图 IntentResult / 威胁 ThreatResult / 特征 FeaturesSummary 的关键子集；
cpa/tcpa 单位 m/s（与算子出参一致）。
"""

from __future__ import annotations

from dataclasses import dataclass

# type 两值 → 中文标签（与 operator TYPE_INFO 口径一致；降级路径兜底用）
TYPE_LABELS = {"uav": "无人机", "boat": "船"}


@dataclass
class TargetSnapshot:
    """单目标本轮研判快照（graph matrix 构建元素；dict 形状与 vars(s) 对齐）。"""

    uuid: str
    type: str = "unknown"
    typeLabel: str = "不明目标"
    iff: str = "unknown"
    intentLabel: str = "意图待定"
    primaryIntent: str = "unknown"
    confidence: float = 0.0
    ambiguous: bool = False
    threatIndex: float = 0.0
    threatLevel: str = "low"
    threatLevelLabel: str = "低"
    primaryAsset: str = ""
    zone: str = "远域（预警区外）"
    maneuver: str = "常规航行"
    cpa: float = 0.0    # m（首要要地最近预计距离）
    tcpa: float = 0.0   # s（≤0 表示正在远离）
    domain: str = "surface"
    status: str = "ok"  # ok / failed（算子降级）
