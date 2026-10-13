"""算子服务入口：FastAPI app + 算子端点（全部确定性规则，无外部依赖）。

端点契约（全部 POST，schema 校验失败 422）：
- POST /v1/operators/intent              意图识别（有序决策表）
- POST /v1/operators/threat              威胁评估（五因子加权）
- POST /v1/operators/situation-synthesis 态势综合（统计聚合 + 模板文案）
- POST /v1/operators/coa                 方案生成（单目标规则模板）
- POST /v1/operators/coa-card            方案生成（态势级：全局+分目标）
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.operators import (
    assess_intent,
    assess_threat,
    build_coa,
    build_coa_card,
    synthesize_situation,
)
from app.schemas import (
    CoaCardRequest,
    CoaCardResponse,
    CoaRequest,
    CoaResponse,
    IntentRequest,
    IntentResponse,
    SynthesisRequest,
    SynthesisResponse,
    ThreatRequest,
    ThreatResponse,
)

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("operator")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("算子服务启动：deterministic-v1（纯规则，无 LLM 依赖）")
    yield
    logger.info("算子服务关闭")


app = FastAPI(title="边海防算子服务", version="0.2.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    # model 字段保留：探测方（backend /health 联动脚本）依赖字段存在
    return {"status": "ok", "model": "deterministic-v1"}


@app.post("/v1/operators/intent", response_model=IntentResponse)
async def intent_endpoint(req: IntentRequest) -> IntentResponse:
    return await assess_intent(req)


@app.post("/v1/operators/threat", response_model=ThreatResponse)
async def threat_endpoint(req: ThreatRequest) -> ThreatResponse:
    return await assess_threat(req)


@app.post("/v1/operators/situation-synthesis", response_model=SynthesisResponse)
async def synthesis_endpoint(req: SynthesisRequest) -> SynthesisResponse:
    return await synthesize_situation(req)


@app.post("/v1/operators/coa", response_model=CoaResponse)
async def coa_endpoint(req: CoaRequest) -> CoaResponse:
    return build_coa(req)


@app.post("/v1/operators/coa-card", response_model=CoaCardResponse)
async def coa_card_endpoint(req: CoaCardRequest) -> CoaCardResponse:
    return build_coa_card(req)
