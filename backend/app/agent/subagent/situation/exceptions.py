"""态势聚合业务异常。

不做多重继承 _shared.exceptions（内层 agent 已吞底层异常转字符串，
service 层不再需要区分 NotFound/DataAccess）。

属性：
- error_code: 稳定错误码（用于日志聚合 + tool 返回字符串）
- user_msg: 用户可读消息
- detail: 上下文细节（参数、缺失原因等）
- cause: 原始异常（保留链路）
"""
from __future__ import annotations

from typing import Optional


class SituationError(Exception):
    """态势聚合业务异常基类。"""

    error_code: str = "SIT_UNKNOWN"
    user_msg: str = "态势聚合失败"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class SituationAgentBuildError(SituationError):
    """内层 agent 构建失败（create_agent 抛异常）。"""

    error_code = "SIT_AGENT_BUILD"
    user_msg = "内层 agent 构建失败"


class NoSituationQueryError(SituationError):
    """query 参数为空字符串。"""

    error_code = "SIT_NO_QUERY"
    user_msg = "未提供查询内容"


class SituationInvokeTimeoutError(SituationError):
    """内层 agent 调用超时（recursion_limit 或 wall clock）。"""

    error_code = "SIT_TIMEOUT"
    user_msg = "态势聚合超时"


class SituationResultParseError(SituationError):
    """内层 agent 返回结构异常（无 messages / content 非 str）。"""

    error_code = "SIT_RESULT_PARSE"
    user_msg = "态势结果解析失败"
