"""应急响应子代理（内层 LLM agent）。

对外暴露：
- route_to_emergency_response: LangChain @tool，主 agent 调用入口

内部组件：
- agent.py: 内层 agent 工厂 + 单例（含 ALL_COMMON_TOOLS + mineru 3 件套）
- service.py: 编排（载体校验 → 上下文预注入 → agent.ainvoke → 取最终 content）
- context.py: 上下文预注入（批量拉目标/防区/评估详情）
- config.py: 内层 system_prompt
- exceptions.py: 业务异常
- schemas.py: DTO（如未来需要结构化输出再扩）
"""
from app.agent.subagent.emergency_response.exceptions import (
    EmergencyAgentBuildError,
    EmergencyResponseError,
    NoContextError,
)
from app.agent.subagent.emergency_response.tools import route_to_emergency_response

__all__ = [
    "route_to_emergency_response",
    "EmergencyResponseError",
    "EmergencyAgentBuildError",
    "NoContextError",
]
