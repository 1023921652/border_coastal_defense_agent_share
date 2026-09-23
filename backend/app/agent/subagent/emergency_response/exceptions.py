"""应急响应业务异常。

不做多重继承 _shared.exceptions（内层 agent 已吞底层异常转字符串，
service 层不再需要区分 NotFound/DataAccess）。

属性：
- error_code: 稳定错误码（用于日志聚合 + tool 返回字符串）
- user_msg: 用户可读消息
- detail: 上下文细节（载体参数、缺失原因等）
- cause: 原始异常（保留链路）
"""
from __future__ import annotations

from typing import Optional


class EmergencyResponseError(Exception):
    """应急响应业务异常基类。"""

    error_code: str = "ER_UNKNOWN"
    user_msg: str = "应急响应失败"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class EmergencyAgentBuildError(EmergencyResponseError):
    """内层 agent 构建失败（create_agent 抛异常）。"""

    error_code = "ER_AGENT_BUILD"
    user_msg = "内层 agent 构建失败"


class NoContextError(EmergencyResponseError):
    """未提供任何威胁上下文载体（target_ids/zone_codes/assessment_id 全空）。"""

    error_code = "ER_NO_CONTEXT"
    user_msg = "未提供任何威胁上下文载体"
