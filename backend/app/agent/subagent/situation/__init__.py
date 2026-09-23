"""态势聚合子代理。

对外仅导出 route_to_situation（@tool 入口）+ 业务异常类（供 service 层分类异常）。
"""
from app.agent.subagent.situation.exceptions import (
    NoSituationQueryError,
    SituationAgentBuildError,
    SituationError,
    SituationInvokeTimeoutError,
    SituationResultParseError,
)
from app.agent.subagent.situation.tools import route_to_situation

__all__ = [
    "route_to_situation",
    "SituationError",
    "SituationAgentBuildError",
    "NoSituationQueryError",
    "SituationInvokeTimeoutError",
    "SituationResultParseError",
]
