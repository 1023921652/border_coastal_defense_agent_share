"""算子服务入口：FastAPI app + 四算子端点（全部确定性，无外部依赖）。

端点契约（算子接口规范 V1.0，全 camelCase）：
- GET  /api/v1/operators                      算子清单
- GET  /api/v1/health                         健康检查 {"status":"ok"}
- POST /api/v1/operators/assess_intent        意图研判（E1~E6 BPA + D-S 融合 + BetP）
- POST /api/v1/operators/evaluate_threat      威胁评估（AHP 权重 + 模糊综合评判）
- POST /api/v1/operators/assess_situation     态势生成（多目标聚合 + 主攻方向聚类）
- POST /api/v1/operators/generate_defense_plan 防御方案生成（包线时序 + 软硬杀伤分层）

统一错误体 {"error":{code,message,operator}}：400 INVALID_JSON/MISSING_FIELD/
INVALID_ENUM/INVALID_VALUE、404 OPERATOR_NOT_FOUND、405 METHOD_NOT_ALLOWED、
413 PAYLOAD_TOO_LARGE、500 INTERNAL_ERROR（替换 FastAPI 默认 422）。

想定/知识库真相源在 backend（app/c2/knowledge.py，GET /api/v1/c2/
scenario|knowledge 分发）；算子无状态参数化——knowledge 三级加载：
请求直传 > knowledgeDir 目录（units.json + tactics.json）>
内置 operator/data/knowledge/（与前两者同构的静态导出副本）。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.errors import OperatorHttpError
from app.operators import (
    assess_intent,
    assess_situation,
    evaluate_threat,
    generate_defense_plan,
)
from app.schemas import (
    AssessIntentInput,
    AssessIntentOutput,
    AssessSituationInput,
    AssessSituationOutput,
    EvaluateThreatInput,
    EvaluateThreatOutput,
    PlanGenerationInput,
    PlanGenerationOutput,
    normalize_numbers,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("operator")

# 请求体上限（10MB：多目标航迹 + 知识图谱直传的合理余量）
MAX_BODY_BYTES = 10 * 1024 * 1024

# 算子清单（GET /api/v1/operators 返回体）
OPERATOR_CATALOG: list[dict[str, str]] = [
    {
        "name": "assess_intent",
        "path": "/api/v1/operators/assess_intent",
        "method": "POST",
        "description": "意图研判：E1~E6 六证据 BPA 构造 + Dempster 逐级融合 + BetP 决策（8 类意图域）",
    },
    {
        "name": "evaluate_threat",
        "path": "/api/v1/operators/evaluate_threat",
        "method": "POST",
        "description": "威胁评估：AHP 准则权重 + 梯形隶属度模糊综合评判，输出 [0,1] 威胁指数与四级等级",
    },
    {
        "name": "assess_situation",
        "path": "/api/v1/operators/assess_situation",
        "method": "POST",
        "description": "态势生成：多目标综合研判聚合，全局定级 / 主攻方向聚类 / 要地威胁映射 / 分级告警",
    },
    {
        "name": "generate_defense_plan",
        "path": "/api/v1/operators/generate_defense_plan",
        "method": "POST",
        "description": "防御方案生成：知识图谱查询 + 包线时序可行性 + 软硬杀伤分层梯次分配",
    },
]

# pydantic 错误类型 → 错误码映射（未列出的类型兜底 INVALID_VALUE）
_ERROR_TYPE_CODE: dict[str, str] = {
    "missing": "MISSING_FIELD",
    "enum": "INVALID_ENUM",
    "literal_error": "INVALID_ENUM",
    "json_invalid": "INVALID_JSON",
}


def _error_body(code: str, message: str, operator: str | None = None) -> dict:
    return {"error": {"code": code, "message": message, "operator": operator}}


def _operator_from_path(path: str) -> str | None:
    """从请求路径尾段提取算子名（错误体 operator 字段）。"""
    tail = path.rsplit("/", 1)[-1]
    if tail in {op["name"] for op in OPERATOR_CATALOG}:
        return tail
    return None


def _loc_path(loc: tuple) -> str:
    """pydantic 错误 loc 元组 → 中文可读字段路径（去掉首段 body/query）。"""
    parts = [str(p) for p in loc]
    if parts and parts[0] in ("body", "query", "path"):
        parts = parts[1:]
    return ".".join(parts) if parts else "(根)"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("算子服务启动：deterministic-v4（算子接口规范 V1.0 契约，无 LLM 依赖）")
    yield
    logger.info("算子服务关闭")


app = FastAPI(title="边海防算子服务", version="0.6.0", lifespan=lifespan)


# ============ 请求体上限（413） ============


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit():
            if int(content_length) > MAX_BODY_BYTES:
                op = _operator_from_path(request.url.path)
                return JSONResponse(
                    status_code=413,
                    content=_error_body(
                        "PAYLOAD_TOO_LARGE",
                        f"请求体超过上限 {MAX_BODY_BYTES // (1024 * 1024)}MB",
                        op,
                    ),
                )
        return await call_next(request)


app.add_middleware(BodySizeLimitMiddleware)


# ============ 统一异常处理（错误体单一真相源） ============


@app.exception_handler(OperatorHttpError)
async def operator_error_handler(request: Request, exc: OperatorHttpError) -> JSONResponse:
    """算子层主动业务错误（如知识库文件损坏 500 / knowledgeDir 不存在 400）。"""
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body(exc.code, exc.message, exc.operator),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """pydantic 校验失败 → 400 统一错误体（替换 FastAPI 默认 422）。

    错误码映射：missing→MISSING_FIELD、enum/literal_error→INVALID_ENUM、
    json_invalid→INVALID_JSON、其余（数值/类型/长度/extra 等）→INVALID_VALUE。
    """
    op = _operator_from_path(request.url.path)
    errors = exc.errors()
    code = _ERROR_TYPE_CODE.get(errors[0]["type"], "INVALID_VALUE") if errors else "INVALID_VALUE"
    parts: list[str] = []
    for err in errors[:5]:  # 最多列 5 条防错误体膨胀
        path = _loc_path(err.get("loc", ()))
        msg = str(err.get("msg", "取值非法"))
        parts.append(f"{path}: {msg}")
    message = "请求参数校验失败 → " + "；".join(parts) if parts else "请求参数校验失败"
    return JSONResponse(status_code=400, content=_error_body(code, message, op))


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """框架 404/405 → 统一错误体；其余 HTTP 异常透传状态码与 detail。"""
    if exc.status_code == 404:
        return JSONResponse(
            status_code=404,
            content=_error_body(
                "OPERATOR_NOT_FOUND", f"未知算子路径: {request.url.path}", None
            ),
        )
    if exc.status_code == 405:
        return JSONResponse(
            status_code=405,
            content=_error_body(
                "METHOD_NOT_ALLOWED", f"方法不被允许: {request.method} {request.url.path}", None
            ),
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """全局兜底：未捕获异常统一 500 结构 + 全栈日志。

    注意返回 JSONResponse 而非 raise——exception handler 内再抛会退回
    Starlette 默认纯文本 500。
    """
    op = _operator_from_path(request.url.path)
    logger.exception("未处理异常 %s %s: %r", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content=_error_body("INTERNAL_ERROR", f"算子内部错误: {exc.__class__.__name__}", op),
    )


# ============ 基础端点 ============


@app.get("/api/v1/health")
async def health_v1() -> dict:
    return {"status": "ok"}


@app.get("/health")
async def health_legacy() -> dict:
    # 旧探测端点保留（backend /health 联动脚本依赖字段存在）
    return {"status": "ok", "model": "deterministic-v3"}


@app.get("/api/v1/operators")
async def operators_catalog() -> dict:
    return {"operators": OPERATOR_CATALOG}


# ============ 四算子端点（出口统一过 normalize_numbers 分层精度） ============


def _respond(model) -> JSONResponse:
    """模型 → JSON 响应：mode=json 序列化（枚举转值）+ 分层精度 + Infinity/NaN→null。"""
    return JSONResponse(content=normalize_numbers(model.model_dump(mode="json")))


@app.post("/api/v1/operators/assess_intent")
async def assess_intent_endpoint(req: AssessIntentInput) -> JSONResponse:
    out: AssessIntentOutput = await assess_intent(req)
    return _respond(out)


@app.post("/api/v1/operators/evaluate_threat")
async def evaluate_threat_endpoint(req: EvaluateThreatInput) -> JSONResponse:
    out: EvaluateThreatOutput = await evaluate_threat(req)
    return _respond(out)


@app.post("/api/v1/operators/assess_situation")
async def assess_situation_endpoint(req: AssessSituationInput) -> JSONResponse:
    out: AssessSituationOutput = await assess_situation(req)
    return _respond(out)


@app.post("/api/v1/operators/generate_defense_plan")
async def generate_defense_plan_endpoint(req: PlanGenerationInput) -> JSONResponse:
    out: PlanGenerationOutput = await generate_defense_plan(req)
    return _respond(out)
