"""FastAPI 应用入口。

暴露 OpenAI 标准 /v1/chat/completions（流式 + 非流式）和 /v1/models 路由，
同时挂载 RBAC / MinerU RAG REST 接口。
"""
# 第三方库（LangSmith/Tavily/langchain-*）直接读 os.environ，BaseSettings 不回写；
# 保留 load_dotenv 把 .env 中的这些变量灌入 os.environ，业务配置全部走 Settings。
# override=False（默认）：os.environ 已存在的 key（k8s/ConfigMap 注入）保留。
from dotenv import load_dotenv
load_dotenv(".env")

import uvicorn

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.chat import router as chat_router
from app.api.v1.contextual_rag import router as contextual_rag_router
from app.api.v1.rag import router as rag_router
from app.api.v1.mineru_rag import router as mineru_rag_router
from app.api.v1.graph_rag import router as graph_rag_router
from app.api.v1.auth import router as auth_router
from app.api.v1.weather import router as weather_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.voice import router as voice_router
from app.api.v1.user_preferences import router as user_preferences_router
from app.api.v1.tracks import router as tracks_router
from app.api.v1.situation import router as situation_router
from app.api.v1.simulation import router as simulation_router
from app.api.v1.insight import router as insight_router
from app.api.envelope import EnvelopeMiddleware
from app.core.errors import register_exception_handlers
from app.core.lifespan import lifespan
from app.core.logging import setup_logging
from app.core.middleware import RequestIdMiddleware
from app.core.rate_limit import register_rate_limiter

# 启动前先初始化日志（此时 LOG_DIR / LOG_LEVEL_THREAD 等已就绪）
setup_logging()

app = FastAPI(
    title="OpenAI-Compatible Agent Service",
    description="把 LangChain Agent 暴露为 OpenAI 标准 /v1/chat/completions 接口",
    version="0.1.0",
    lifespan=lifespan,
)

# ==========================================
# 中间件（顺序：最后添加的最先执行）
# ==========================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,  # "*" + credentials 不合法
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestIdMiddleware)
# /api/v1/c2|agent 统一响应信封（纯 ASGI，响应出口包装；失败路径走 errors.py 信封分支）
app.add_middleware(EnvelopeMiddleware)

# ==========================================
# 异常处理（按路径前缀分流错误格式）
# ==========================================
register_exception_handlers(app)
register_rate_limiter(app)

# ==========================================
# OpenAI 兼容路由
# ==========================================
app.include_router(chat_router)
# app.include_router(rag_router)
# app.include_router(contextual_rag_router)
app.include_router(mineru_rag_router)
app.include_router(graph_rag_router)
app.include_router(auth_router)
app.include_router(weather_router)
app.include_router(notifications_router)
app.include_router(voice_router)
app.include_router(user_preferences_router)
app.include_router(tracks_router)
app.include_router(situation_router)
app.include_router(simulation_router)
app.include_router(insight_router)


@app.get("/health", tags=["health"])
async def health():
    """Liveness probe：进程能响应即 200。

    不检查任何外部依赖（Redis / Milvus / LLM），避免外部抖动导致 pod 被重启。
    k8s livenessProbe 用这个；失败 → 重启 pod。
    """
    return {"status": "ok"}


@app.get("/ready", tags=["health"])
async def ready():
    """Readiness probe：agent 单例构造完成才 200，否则 503。

    只校验本 pod 的 lifespan 是否走完。不 ping Redis/Milvus：它们 down 时
    所有 pod 会同时 not-ready，反而造成全局不可用。外部依赖故障让具体请求
    自己报错（/v1/rag/* 走 503，chat 走错误 chunk 或 5xx），pod 仍接流量。
    k8s readinessProbe 用这个；失败 → 从 Service 摘除但不重启。
    """
    if getattr(app.state, "agent", None) is None:
        raise HTTPException(status_code=503, detail="agent not initialized")
    return {"status": "ready"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
