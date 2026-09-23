"""全局异常处理：按路径前缀分流错误格式。

/v1/chat/* 与 /v1/rag/* 与 /v1/contextual_rag/* → OpenAI 错误格式 {"error": {...}}
/v1/auth/* 与其余路径 → FastAPI 默认 {"detail": ...}（保留 dict 结构，便于客户端按 code 分支）
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.chat.schemas import ErrorBody, ErrorResponse
from app.notifications.ops_alert import fire_unhandled_alert

logger = logging.getLogger(__name__)


_OPENAI_PREFIXES = ("/v1/chat", "/v1/models", "/v1/rag", "/v1/contextual_rag")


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
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        # FastAPI 的 HTTPException 是 StarletteHTTPException 的子类，一并覆盖
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=exc.status_code,
                message=str(exc.detail),
                etype="api_error" if exc.status_code != 404 else "not_found",
                code=str(exc.status_code),
            )
        # 非 /v1/ 路径走 FastAPI 默认格式 {"detail": ...}
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        clean_errors = _sanitize_validation_errors(exc.errors())
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=422,
                message=f"Invalid request body: {clean_errors}",
                etype="invalid_request_error",
                code="invalid_request",
            )
        # 非 /v1/ 走 FastAPI 默认 422 格式
        return JSONResponse(status_code=422, content={"detail": clean_errors})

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
        if _is_openai_path(request.url.path):
            return _openai_error(
                status=500,
                message="Internal server error",
                etype="internal_error",
                code="internal_error",
            )
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
