"""天气查询业务异常。

属性：
- error_code: 稳定错误码
- user_msg: 用户可读消息
- detail: 上下文细节
- cause: 原始异常
"""
from __future__ import annotations

from typing import Optional


class WeatherError(Exception):
    """天气查询业务异常基类。"""

    error_code: str = "W_UNKNOWN"
    user_msg: str = "天气查询失败"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class WeatherAgentBuildError(WeatherError):
    """内层 agent 构建失败。"""

    error_code = "W_AGENT_BUILD"
    user_msg = "内层 agent 构建失败"


class NoWeatherRequestError(WeatherError):
    """request 参数为空。"""

    error_code = "W_NO_REQUEST"
    user_msg = "未提供天气查询内容"


class WeatherInvokeTimeoutError(WeatherError):
    """内层 agent 调用超时。"""

    error_code = "W_TIMEOUT"
    user_msg = "天气查询超时"


class WeatherResultParseError(WeatherError):
    """内层 agent 返回结构异常。"""

    error_code = "W_RESULT_PARSE"
    user_msg = "天气查询结果解析失败"
