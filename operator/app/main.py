"""算子服务入口：FastAPI app + 四算子端点 + 想定/知识库分发端点（全部确定性，无外部依赖）。

端点契约（算子全部 POST，schema 校验失败 422；分发端点 GET）：
- POST /v1/operators/assess-intent     意图研判（D-S 证据融合）
- POST /v1/operators/evaluate-threat   威胁评估（C1-C4 多准则加权）
- POST /v1/operators/assess-situation  态势生成（多目标聚合 + 主攻方向聚类）
- POST /v1/operators/plan-generation   防御筹划（知识图谱分层梯次方案）
- GET  /v1/operators/scenario          海防想定分发（真相源在 app/knowledge.py）
- GET  /v1/operators/knowledge         防御知识库分发（同上）
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app import knowledge
from app.config import settings
from app.operators import (
    assess_intent,
    assess_situation,
    evaluate_threat,
    plan_generation,
)
from app.operators.plan import RuleSyntaxError
from app.schemas import (
    AssessIntentInput,
    AssessIntentOutput,
    AssessSituationInput,
    AssessSituationOutput,
    EvaluateThreatInput,
    EvaluateThreatOutput,
    KnowledgeOut,
    PlanGenerationInput,
    PlanGenerationOutput,
    ScenarioOut,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("operator")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "算子服务启动：deterministic-v2（四算子新契约，无 LLM 依赖；"
        "scenario=%s knowledge=%s）",
        knowledge.SCENARIO_VERSION, knowledge.KNOWLEDGE_VERSION,
    )
    yield
    logger.info("算子服务关闭")


app = FastAPI(title="边海防算子服务", version="0.4.0", lifespan=lifespan)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """全局兜底：未捕获异常统一 500 结构 + 全栈日志（局部 HTTPException 之外的最后防线）。

    注意返回 JSONResponse 而非 raise——exception handler 内再抛会退回
    Starlette 默认纯文本 500。
    """
    logger.exception("未处理异常 %s %s: %r", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={"detail": {"code": "internal_error", "message": "operator internal error"}},
    )


@app.get("/health")
async def health() -> dict:
    # model 字段保留：探测方（backend /health 联动脚本）依赖字段存在；
    # *_version 便于运维对齐当前生效数据版本（常量 vs 文件模式）
    return {
        "status": "ok",
        "model": "deterministic-v2",
        "scenario_version": knowledge.SCENARIO_VERSION,
        "knowledge_version": knowledge.KNOWLEDGE_VERSION,
    }


@app.post("/v1/operators/assess-intent", response_model=AssessIntentOutput)
async def assess_intent_endpoint(req: AssessIntentInput) -> AssessIntentOutput:
    return await assess_intent(req)


@app.post("/v1/operators/evaluate-threat", response_model=EvaluateThreatOutput)
async def evaluate_threat_endpoint(req: EvaluateThreatInput) -> EvaluateThreatOutput:
    return await evaluate_threat(req)


@app.post("/v1/operators/assess-situation", response_model=AssessSituationOutput)
async def assess_situation_endpoint(req: AssessSituationInput) -> AssessSituationOutput:
    return await assess_situation(req)


@app.post("/v1/operators/plan-generation", response_model=PlanGenerationOutput)
async def plan_generation_endpoint(req: PlanGenerationInput) -> PlanGenerationOutput:
    try:
        return await plan_generation(req)
    except RuleSyntaxError as e:
        # 知识库条件表达式含白名单外节点/字段——调用方数据错误
        raise HTTPException(status_code=422, detail=str(e)) from e
    except ValueError as e:
        # 知识库缺失 / 目录非法——调用方契约错误
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/v1/operators/scenario", response_model=ScenarioOut)
async def get_scenario_endpoint() -> ScenarioOut:
    """海防想定分发（真相源 app/knowledge.py）。

    响应序列化天然深拷贝（原 backend to_operator_scenario 的防污染语义），
    算子端点仍收 scenario 参数——无状态设计不变，仅数据来源改为拉取。
    """
    return ScenarioOut(version=knowledge.SCENARIO_VERSION, data=knowledge.get_scenario())


@app.get("/v1/operators/knowledge", response_model=KnowledgeOut)
async def get_knowledge_endpoint() -> KnowledgeOut:
    """防御知识库分发（真相源 app/knowledge.py），语义同 scenario 端点。"""
    return KnowledgeOut(version=knowledge.KNOWLEDGE_VERSION, data=knowledge.get_knowledge())
