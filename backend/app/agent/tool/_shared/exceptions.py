"""通用异常基类（所有子代理共享）。

设计：
- DataAccessError：DB 异常包装（保留 cause）
- NotFoundError：记录未找到

子代理业务异常（如 ThreatAssessmentError）可以继承 NotFoundError 表达"未找到"语义，
方便上层用 isinstance 做粗粒度分支。
"""
from __future__ import annotations

from typing import Optional


class ToolSharedError(Exception):
    """所有共享层异常的基类。"""

    error_code: str = "SHARED_UNKNOWN"
    user_msg: str = "共享层错误"

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        super().__init__(detail or self.user_msg)
        self.detail = detail
        self.cause = cause


class DataAccessError(ToolSharedError):
    """数据库访问异常（SQLAlchemyError 包装）。"""

    error_code = "SHARED_DATA_ACCESS"
    user_msg = "数据访问异常"


class NotFoundError(ToolSharedError):
    """记录未找到。"""

    error_code = "SHARED_NOT_FOUND"
    user_msg = "记录未找到"


class TenantContextMissingError(DataAccessError):
    """repository 被调用但 tenant_id_ctx_var 未 set。

    视为系统级 bug（status=500），@tool 的 try/except **不应吞掉**这个异常
    （应在 @tool 中 `except TenantContextMissingError: raise`）。

    典型触发：
    - service 层在 with_tenant_context 块外调 repository
    - 子代理跨 asyncio task 调用且未通过 propagate_tenant_context 重建 contextvar
    - 测试 / 脚本忘记包 with_tenant_context
    """

    error_code = "TA_TENANT_CTX_MISSING"
    user_msg = "tenant context not set (system bug)"


class InsufficientScopeError(ToolSharedError):
    """当前请求缺少必要 scope。

    在 @tool 内显式校验 scope 失败时抛；
    子代理 service 不抛（不在 HTTP 上下文），改为返字符串给 LLM + audit log。
    """

    error_code = "TA_INSUFFICIENT_SCOPE"
    user_msg = "权限不足"

    def __init__(
        self,
        required_scope: str,
        detail: Optional[str] = None,
        *,
        cause: Optional[Exception] = None,
    ):
        self.required_scope = required_scope
        msg = detail or f"missing required scope: {required_scope}"
        super().__init__(msg, cause=cause)


# ==========================================
# 和风天气 QWeather 异常体系
# ==========================================
# 鉴权走 X-QW-Api-Key header；上游错误用顶层 code 字段（'200' = ok）
# @tool 层永远 try/except QWeatherError → 返字符串「⚠️ ...」让 agent 降级


class QWeatherError(ToolSharedError):
    """和风 API 错误基类。

    所有 QWeather* 异常在 @tool 层被捕获并降级为字符串返回（agent 看到「⚠️ ...」
    就知道天气段缺失，但可继续基于业务 tool 回复）。

    属性：
    - code: 稳定错误码，用于 REST 层 detail.code 与日志检索
    - status: 对应 HTTP 状态码（REST 层用）
    """

    error_code = "QW_ERROR"
    user_msg = "天气查询失败"
    # 兼容字段（计划文档用 code/status 命名）：映射到 error_code / HTTP status
    code = "QW_ERROR"
    status: int = 502


class QWeatherAuthError(QWeatherError):
    """401/403 - API key 错或权限不足（系统级配置 bug）。"""

    error_code = "QW_AUTH"
    code = "QW_AUTH"
    user_msg = "天气服务配置错误"
    status = 500


class QWeatherQuotaError(QWeatherError):
    """402/429 - 配额 / QPS 超限。"""

    error_code = "QW_QUOTA"
    code = "QW_QUOTA"
    user_msg = "天气服务繁忙"
    status = 429


class QWeatherNotFoundError(QWeatherError):
    """404 - 位置无数据 / 经纬度越界。"""

    error_code = "QW_NOT_FOUND"
    code = "QW_NOT_FOUND"
    user_msg = "该位置无气象数据"
    status = 404


class QWeatherClientError(QWeatherError):
    """400 - 参数错（代码 bug）。"""

    error_code = "QW_CLIENT"
    code = "QW_CLIENT"
    user_msg = "天气查询参数错误"
    status = 400


class QWeatherServerError(QWeatherError):
    """5xx - 上游故障。"""

    error_code = "QW_SERVER"
    code = "QW_SERVER"
    user_msg = "天气服务暂不可用"
    status = 502


class QWeatherTimeoutError(QWeatherError):
    """httpx 网络异常重试耗尽。"""

    error_code = "QW_TIMEOUT"
    code = "QW_TIMEOUT"
    user_msg = "天气服务超时"
    status = 504


# ==========================================
# 算子服务（operator :8005）异常体系
# ==========================================
# 算子是独立 HTTP 服务（意图识别 / 威胁评估 / 态势综合 / 方案生成）。
# 海防研判子图的算子节点捕获 OperatorError → 单目标降级 {status: failed}，不阻断整图；
# @tool 层（op_* 四工具）捕获后返回 ⚠️ 字符串。


class OperatorError(ToolSharedError):
    """算子调用错误基类。"""

    error_code = "OP_ERROR"
    user_msg = "算子调用失败"


class OperatorTimeoutError(OperatorError):
    """网络超时 / 重试耗尽。"""

    error_code = "OP_TIMEOUT"
    user_msg = "算子服务超时"


class OperatorHTTPError(OperatorError):
    """算子返回非 2xx（含 502 LLM 失败透传）。"""

    error_code = "OP_HTTP"
    user_msg = "算子服务响应异常"

    def __init__(self, detail=None, *, cause=None, status_code: int = 0):
        super().__init__(detail, cause=cause)
        self.status_code = status_code


class OperatorParseError(OperatorError):
    """算子响应 JSON 解析 / 结构不符。"""

    error_code = "OP_PARSE"
    user_msg = "算子响应解析失败"
