"""文档检索子代理（内层 LLM agent）。

对外暴露：
- route_to_rag_search: LangChain @tool，主 agent 调用入口

内部组件：
- agent.py: 内层 agent 工厂 + 单例（RAG_SEARCH_TOOLS 3 个 mineru 工具）
- service.py: 编排（参数校验 → inner agent.ainvoke → 取最终 content）
- tools.py: route_to_rag_search @tool
- prompts.py: 内层 system_prompt
- exceptions.py: 业务异常
"""
from app.agent.subagent.rag_search.exceptions import (
    NoQuestionError,
    RagAgentBuildError,
    RagInvokeTimeoutError,
    RagResultParseError,
    RagSearchError,
)
from app.agent.subagent.rag_search.tools import route_to_rag_search

__all__ = [
    "route_to_rag_search",
    "RagSearchError",
    "RagAgentBuildError",
    "NoQuestionError",
    "RagInvokeTimeoutError",
    "RagResultParseError",
]
