"""统一业务异常：算子内部主动抛出 → main.py handler 转 HTTP 统一错误体。"""

from __future__ import annotations


class OperatorHttpError(Exception):
    """算子层业务错误（携带 HTTP 状态码 + 错误码 + 中文消息）。"""

    def __init__(self, status_code: int, code: str, message: str, operator: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.operator = operator
