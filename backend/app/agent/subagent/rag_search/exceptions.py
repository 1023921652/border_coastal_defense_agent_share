"""文档检索业务异常。

属性：
- error_code: 稳定错误码（用于日志聚合 + tool 返回字符串）
- user_msg: 用户可读消息
- detail: 上下文细节
- cause: 原始异常
"""
from __future__ import annotations

from typing import Optional


class RagSearchError(Exception):
    """文档检索业务异常基类。"""

    error_code: str = "RS_UNKNOWN"
    user_msg: str = "文档检索失败"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class RagAgentBuildError(RagSearchError):
    """内层 agent 构建失败。"""

    error_code = "RS_AGENT_BUILD"
    user_msg = "内层 agent 构建失败"


class NoQuestionError(RagSearchError):
    """question 参数为空。"""

    error_code = "RS_NO_QUESTION"
    user_msg = "未提供检索问题"


class RagInvokeTimeoutError(RagSearchError):
    """内层 agent 调用超时。"""

    error_code = "RS_TIMEOUT"
    user_msg = "检索超时"


class RagResultParseError(RagSearchError):
    """内层 agent 返回结构异常。"""

    error_code = "RS_RESULT_PARSE"
    user_msg = "检索结果解析失败"
