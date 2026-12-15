"""全局异常处理：按路径前缀分流错误格式。

/api/v1/c2/* 与 /api/v1/agent/* → 统一信封 {"code": <5位业务码>, "msg": ..., "data": null}
/v1/chat/* 与 /v1/rag/* 与 /v1/contextual_rag/* → OpenAI 错误格式 {"error": {...}}
/v1/auth/* 与其余路径 → FastAPI 默认 {"detail": ...}（保留 dict 结构，便于客户端按 code 分支）
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.envelope import (
    CODE_UNMAPPED,
    STATUS_TO_CODE,
    is_envelope_path,
)
from app.chat.schemas import ErrorBody, ErrorResponse
from app.notifications.ops_alert import fire_unhandled_alert

logger = logging.getLogger(__name__)


_OPENAI_PREFIXES = ("/v1/chat", "/v1/models", "/v1/rag", "/v1/contextual_rag")


def _envelope_error(status_code: int, code: int, message: str, data=None) -> JSONResponse:
    """信封错误体（失败仍返真实 4xx/5xx 状态码，前端 catch 链路依赖状态码）。

    键名 ``msg`` 与真实指控信封（``{"code":200,"msg":"操作成功！","data":{}}``）
    对齐；message 形参名保留（错误文案本源）。
    """
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "msg": message, "data": data},
    )


def _envelope_code_and_message(status_code: int, detail) -> tuple[int, str]:
    """HTTPException detail → (业务码, 中文 message)。

    detail 为 dict（含 "code"）时端点显式细分码优先（逃生舱，供未来细分场景）；
    否则按 HTTP 状态码中央映射，message 取 str(detail)。

    detail["code"] 必须是 5 位 int 业务码（约定见 docs/api-envelope.md）；
    塞了非数字值（字符串枚举等）时回退状态码中央映射 + WARN——handler
    绝不因 detail 结构意外而自身 500（曾致 401 被吞成 500 的事故）。
    """
    if isinstance(detail, dict) and "code" in detail:
        message = str(detail.get("message", "请求失败"))
        raw = detail["code"]
        try:
            return int(raw), message
        except (TypeError, ValueError):
            logger.warning(
                "信封 detail.code 非数字业务码，回退状态码映射：%r", raw
            )
            return STATUS_TO_CODE.get(status_code, CODE_UNMAPPED), message
    return STATUS_TO_CODE.get(status_code, CODE_UNMAPPED), str(detail)


def _first_validation_summary(clean_errors: list[dict]) -> str:
    """校验错误首条的人话摘要：`loc 路径 + msg`（loc 可能含 int 下标）。"""
    if not clean_errors:
        return "未知"
    first = clean_errors[0]
    loc = ".".join(str(x) for x in first.get("loc", [])) or "body"
    return f"{loc} {first.get('msg', '非法')}"


def _is_openai_path(path: str) -> bool:
    return any(path.startswith(p) for p in _OPENAI_PREFIXES)


def _openai_error(status: int, message: str, etype: str, code: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=ErrorResponse(error=ErrorBody(message=message, type=etype, code=code)).model_dump(),
    )


def _sanitize_validation_errors(errors: list[dict]) -> list[dict]:
    """把 Pydantic 校验错误里的不可 JSON 序列化对象（如 ValueError）转字符串。

    Pydantic v2 的 `exc.errors()` 在 `ctx.error` 字段会保留原始异常对象
    （典型场景：密码策略字段校验器抛 `ValueError("password must be ...")`），
    导致 `json.dumps` 二次抛 `TypeError: Object of type ValueError is not JSON serializable`，
    掩盖真正的 422 响应。这里递归把 ctx 内的对象降级为 str。
    """
    def _clean(obj):
        if isinstance(obj, dict):
            return {k: _clean(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_clean(v) for v in obj]
        if isinstance(obj, BaseException):
            return f"{type(obj).__name__}: {obj}"
        if isinstance(obj, (str, int, float, bool)) or obj is None:
            return obj
        return str(obj)
    return [_clean(e) for e in errors]


def register_exception_handlers(app: FastAPI) -> None:
    # 显式抛出的 HTTP 异常
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        # FastAPI 的 HTTPException 是 StarletteHTTPException 的子类，一并覆盖
        if is_envelope_path(request.url.path):
            code, message = _envelope_code_and_message(exc.status_code, exc.detail)
            return _envelope_error(exc.status_code, code, message)
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=exc.status_code,
                message=str(exc.detail),
                etype="api_error" if exc.status_code != 404 else "not_found",
                code=str(exc.status_code),
            )
        # 非 /v1/ 路径走 FastAPI 默认格式 {"detail": ...}
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    # 参数校验失败（422）
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        clean_errors = _sanitize_validation_errors(exc.errors())
        # 指控发来的原始请求体，调试使用
        body = exc.body
        if is_envelope_path(request.url.path):
            return _envelope_error(
                422,
                STATUS_TO_CODE[422],
                f"参数校验失败：{_first_validation_summary(clean_errors)}",
                data={"errors": clean_errors},
            )
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=422,
                message=f"Invalid request body: {clean_errors}",
                etype="invalid_request_error",
                code="invalid_request",
            )
        # 非 /v1/ 走 FastAPI 默认 422 格式
        return JSONResponse(status_code=422, content={"detail": clean_errors})
    # 未捕获异常兜底（500）
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("unhandled exception on %s", request.url.path)
        # 运维通知（ops category）：未捕获异常推送消息中心「运维」tab。
        # 此处 contextvar 已不可见（with_tenant_context finally 先 reset +
        # BaseHTTPMiddleware 子 task 不回传），身份在 fire_unhandled_alert
        # 内经 Authorization header 解析；create_task 后台执行（身份解析含
        # Redis 查询，不阻塞 500 响应），fire 自身永不抛
        fire_unhandled_alert(
            request.headers.get("authorization", ""),
            request.method,
            request.url.path,
            exc,
        )
        if is_envelope_path(request.url.path):
            return _envelope_error(500, STATUS_TO_CODE[500], "服务器内部错误，请稍后重试")
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=500,
                message="Internal server error",
                etype="internal_error",
                code="internal_error",
            )
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
