"""算子服务入口：FastAPI app + 四算子端点（全部确定性规则，无外部依赖）。

端点契约（全部 POST，schema 校验失败 422）：
- POST /v1/operators/assess-intent     意图研判（D-S 证据融合）
- POST /v1/operators/evaluate-threat   威胁评估（C1-C4 多准则加权）
- POST /v1/operators/assess-situation  态势生成（多目标聚合 + 主攻方向聚类）
- POST /v1/operators/plan-generation   防御筹划（知识图谱分层梯次方案）
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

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
    PlanGenerationInput,
    PlanGenerationOutput,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("operator")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("算子服务启动：deterministic-v2（四算子新契约，无 LLM 依赖）")
    yield
    logger.info("算子服务关闭")


app = FastAPI(title="边海防算子服务", version="0.3.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    # model 字段保留：探测方（backend /health 联动脚本）依赖字段存在
    return {"status": "ok", "model": "deterministic-v2"}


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
