"""业务异常基类（chat history 子包内部 + routes 层 HTTP 翻译）。"""
from __future__ import annotations


class HistoryError(Exception):
    """chat history 业务异常基类。"""

    def __init__(self, message: str = "", *, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.cause = cause


class NotFoundError(HistoryError):
    """会话/消息不存在，或跨租户访问（业务上等同不存在）。"""


class PersistenceError(HistoryError):
    """持久化失败（MySQL / 文件）。caller 决定是否阻塞主流程。"""


class CircuitOpenError(PersistenceError):
    """文件熔断开启中，跳过文件写入（仅写 MySQL）。"""


class ValidationError(HistoryError):
    """业务参数校验失败（→ HTTP 422）。"""


# ============ Asset 相关（Phase 2）============
class AssetError(HistoryError):
    """chat asset 业务异常基类。"""


class AssetNotFoundError(AssetError, NotFoundError):
    """资产不存在 / 跨租户访问（404，不泄露存在性）。"""


class AssetValidationError(AssetError, ValidationError):
    """资产校验失败：mime 非白名单 / 大小超限 / magic bytes 不符 / sha 不匹配。"""


class QuotaExceededError(AssetError):
    """用户存储配额超限（→ HTTP 413 + code=quota_exceeded）。"""


class StorageError(AssetError, PersistenceError):
    """底层存储 IO 失败（磁盘满 / 权限 / 路径）。"""
