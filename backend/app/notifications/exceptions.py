"""通知业务异常基类（子包内部 + routes 层 HTTP 翻译）。

设计参照 app/chat/history/exceptions.py：每个业务子包自定义异常基类，
不依赖跨包 DomainException（项目无此约定）。
"""
from __future__ import annotations


class NotificationError(Exception):
    """通知子包业务异常基类。"""

    def __init__(self, message: str = "", *, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.cause = cause


class NotificationNotFound(NotificationError):
    """通知不存在 / 跨租户访问（业务上等同不存在，404 不泄露存在性）。"""


class NotificationForbidden(NotificationError):
    """跨用户访问他人通知（403）。

    与 NotFound 区分：当 caller 已明确知道资源存在但属于他人时用此异常；
    单条查询时优先用 NotFound（不泄露存在性）。
    """


class NotificationValidationError(NotificationError):
    """业务参数校验失败（→ HTTP 422）。"""
