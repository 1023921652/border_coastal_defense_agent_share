"""威胁评估子代理（PACT 模型）。

对外暴露：
- route_to_threat_assessment: LangChain @tool，主 agent 调用入口
- aassess_threat: async 函数，供其他子代理或 service 直接调用（绕过 @tool）
- aassess_threat_batch + BatchAssessResult: 批量评估（situation 预评估等场景用）

内部组件：
- pact.py: 4 个评分纯函数
- service.py: 编排（调 app/agent/tool/_shared/repository）
- schemas.py: ThreatReport / PACTBreakdown DTO
- config.py: 阈值表（可调参）
- exceptions.py: 业务异常
"""
from app.agent.subagent.threat_assessment.service import (
    BatchAssessResult,
    aassess_threat,
    aassess_threat_batch,
)
from app.agent.subagent.threat_assessment.schemas import (
    PACTBreakdown,
    ThreatReport,
)
from app.agent.subagent.threat_assessment.tools import route_to_threat_assessment

__all__ = [
    "aassess_threat",
    "aassess_threat_batch",
    "BatchAssessResult",
    "PACTBreakdown",
    "ThreatReport",
    "route_to_threat_assessment",
]
