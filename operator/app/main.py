"""算子服务入口：FastAPI app + lifespan（LLM client 单例）+ 四算子端点。

端点契约（全部 POST，失败统一 502 + detail）：
- POST /v1/operators/intent              意图识别（真实 LLM）
- POST /v1/operators/threat              威胁评估（真实 LLM）
- POST /v1/operators/situation-synthesis 态势综合（真实 LLM）
- POST /v1/operators/coa                 方案生成（规则模板）
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app.config import settings
from app.llm import OperatorLLMError, close_llm_client, init_llm_client
from app.operators import assess_intent, assess_threat, build_coa, synthesize_situation
from app.schemas import (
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
    init_llm_client()  # 缺 key 直接 RuntimeError，宁可起不来也不静默失败
    logger.info("算子服务启动：model=%s base_url=%s", settings.llm_model, settings.llm_base_url)
    yield
    await close_llm_client()
    logger.info("算子服务关闭")


app = FastAPI(title="边海防算子服务", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "model": settings.llm_model}


def _to_502(e: OperatorLLMError) -> HTTPException:
    return HTTPException(status_code=502, detail=f"算子 LLM 调用失败：{e}")


@app.post("/v1/operators/intent", response_model=IntentResponse)
async def intent_endpoint(req: IntentRequest) -> IntentResponse:
    try:
        return await assess_intent(req)
    except OperatorLLMError as e:
        raise _to_502(e) from e


@app.post("/v1/operators/threat", response_model=ThreatResponse)
async def threat_endpoint(req: ThreatRequest) -> ThreatResponse:
    try:
        return await assess_threat(req)
    except OperatorLLMError as e:
        raise _to_502(e) from e


@app.post("/v1/operators/situation-synthesis", response_model=SynthesisResponse)
async def synthesis_endpoint(req: SynthesisRequest) -> SynthesisResponse:
    try:
        return await synthesize_situation(req)
    except OperatorLLMError as e:
        raise _to_502(e) from e


@app.post("/v1/operators/coa", response_model=CoaResponse)
async def coa_endpoint(req: CoaRequest) -> CoaResponse:
    return build_coa(req)  # 纯规则模板，不会失败
