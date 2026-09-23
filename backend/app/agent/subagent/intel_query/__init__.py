"""情报查询子代理（内层 LLM agent）。

对外暴露：
- route_to_intel_query: LangChain @tool，主 agent 调用入口

内部组件：
- agent.py: 内层 agent 工厂 + 单例（INTEL_QUERY_TOOLS 12 个查询工具）
- service.py: 编排（参数校验 → inner agent.ainvoke → 取最终 content）
- tools.py: route_to_intel_query @tool
- prompts.py: 内层 system_prompt
- exceptions.py: 业务异常
"""
from app.agent.subagent.intel_query.exceptions import (
    IntelAgentBuildError,
    IntelInvokeTimeoutError,
    IntelQueryError,
    IntelResultParseError,
    NoQueryError,
)
from app.agent.subagent.intel_query.tools import route_to_intel_query

__all__ = [
    "route_to_intel_query",
    "IntelQueryError",
    "IntelAgentBuildError",
    "NoQueryError",
    "IntelInvokeTimeoutError",
    "IntelResultParseError",
]
