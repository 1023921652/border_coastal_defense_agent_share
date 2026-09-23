"""威胁评估业务异常。

继承关系（关键）：
- TargetNotFoundError / ZoneNotFoundError 同时继承 NotFoundError
  → service 层可统一捕获 NotFoundError 表达"未找到"语义
- 业务异常都继承 ThreatAssessmentError
  → tool 层可统一捕获并转为字符串

属性：
- error_code: 稳定错误码，便于日志聚合与监控告警
- user_msg: 用户可读消息（最终拼到 tool 返回的 ⚠️ 字符串里）
- detail: 上下文细节（target_id、zone_code 等）
- cause: 原始异常（保留链路）
"""
from __future__ import annotations

from typing import Optional

from app.agent.tool._shared.exceptions import NotFoundError


class ThreatAssessmentError(Exception):
    """威胁评估业务异常基类。"""

    error_code: str = "TA_UNKNOWN"
    user_msg: str = "威胁评估失败"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class TargetNotFoundError(NotFoundError, ThreatAssessmentError):
    """目标不存在或已软删除。"""

    error_code = "TA_TARGET_NOT_FOUND"
    user_msg = "未找到指定目标"


class ZoneNotFoundError(NotFoundError, ThreatAssessmentError):
    """目标未关联防区或防区不存在。"""

    error_code = "TA_ZONE_NOT_FOUND"
    user_msg = "目标未关联防区或防区不存在"


class InvalidCoordsError(ThreatAssessmentError):
    """经纬度非法（超出 [-180,180]/[-90,90]）。"""

    error_code = "TA_COORDS_INVALID"
    user_msg = "经纬度坐标非法"


class AssessmentPersistError(ThreatAssessmentError):
    """评估结果落库失败。"""

    error_code = "TA_PERSIST_FAILED"
    user_msg = "评估结果落库失败"
