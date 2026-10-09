"""海防研判子图异常体系（沿用 6 文件范式）。"""

from __future__ import annotations

from typing import Optional

from app.agent.tool._shared.exceptions import ToolSharedError


class MaritimeError(ToolSharedError):
    """海防研判错误基类。"""

    error_code = "M_ERROR"
    user_msg = "海防研判失败"


class MaritimeNoDataError(MaritimeError):
    """时间窗内无任何目标航迹。"""

    error_code = "M_NO_DATA"
    user_msg = "时间窗内无目标航迹"


class MaritimeTimeoutError(MaritimeError):
    """整图执行超过墙钟（maritime_graph_timeout_sec）。"""

    error_code = "M_TIMEOUT"
    user_msg = "海防研判超时"


class MaritimeUnknownError(MaritimeError):
    """未分类异常。"""

    error_code = "M_UNKNOWN"
    user_msg = "海防研判未知异常"


def wrap_unknown(exc: Exception) -> MaritimeUnknownError:
    """未知异常 → MaritimeUnknownError（保留 cause）。"""
    return MaritimeUnknownError(f"{type(exc).__name__}: {exc}", cause=exc)
