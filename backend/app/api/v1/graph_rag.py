"""战术知识图谱（graph_rag）REST 接口。

挂载：/v1/graph/*
鉴权：CurrentUser（JWT，全端点强制）
限流：rate_limit_graph_per_min（默认 30/min）

端点（8 个）：
- POST /v1/graph/profile              目标背景检索主链路（控制人/团伙/套牌史/地缘规律）
- GET  /v1/graph/targets              按类型浏览 target（分页）
- GET  /v1/graph/targets/{vid}        单点详情 + 一度邻居（双向全边型）
- POST /v1/graph/targets              写入顶点（同 vid 已存在 409）
- POST /v1/graph/edges                写入边（端点不存在/跨租户 404）
- POST /v1/graph/admin/ensure-schema  幂等建库（DDL + 索引 + 心跳等待）
- POST /v1/graph/admin/seed           seed 演示数据（dev，幂等清空重插）
- GET  /v1/graph/health               Nebula 探活 + 延迟 ms

异常处理：service/repository 抛领域异常（exceptions.py 的 GraphRagError 层次）+
ValueError（identifier / 列白名单拒绝）→ 模块级 _to_http 统一翻译
HTTPException(detail={"code", "message"})，端点内只保留一个 except 出口。
跨租户访问统一 404（不泄露存在性，与 defense / chat_history 一致）。

写入端点的 enterprise_id 一律服务端从认证上下文注入（DTO 不接受客户端指定）。
admin 端点不挂额外 scope：dev/运维定位（仿 mineru /categories/seed-defaults 先例）。
"""
from __future__ import annotations

import logging
from typing import Annotated, Any, Optional

from fastapi import (
    APIRouter,
    HTTPException,
    Path as FastapiPath,
    Query,
    Request,
    status,
)

from app.agent.rag.graph_rag import service
from app.agent.rag.graph_rag.exceptions import (
    GraphQueryError,
    GraphRagError,
    GraphSchemaNotReadyError,
    GraphTargetNotFoundError,
    GraphUnavailableError,
    GraphVertexExistsError,
)
from app.agent.rag.graph_rag.schemas import (
    EdgeCreate,
    EdgeCreatedOut,
    EnsureSchemaOut,
    GraphHealthOut,
    GraphProfileRequest,
    GraphSeedRequest,
    NeighborOut,
    SeedOut,
    TargetBackgroundReport,
    TargetListItem,
    TargetListOut,
    VertexCreate,
    VertexCreatedOut,
    VertexDetailOut,
    VertexOut,
)
from app.auth.deps import AuthContext, CurrentUser
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.tenant import with_tenant_context
from app.notifications.ops_alert import areport_service_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/graph", tags=["graph_rag"])

_RATE = f"{settings.rate_limit_graph_per_min}/minute"

# 路径参数严格白名单（FastAPI converter 层 422 拦截；vid 由服务端生成，ASCII 约定，
# 业务中文标识走 body 字段 identifier 由 repository.validate_identifier 校验）
VidPath = Annotated[str, FastapiPath(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]


# ==========================================
# 通用辅助
# ==========================================

def _public_props(props: dict[str, Any] | None) -> dict[str, Any]:
    """剔除内部租户字段后展开（DTO extra="ignore" 对其余未知列再兜底）。"""
    return {k: v for k, v in (props or {}).items() if k != "enterprise_id"}


async def _to_http(e: Exception, ctx: AuthContext) -> HTTPException:
    """领域异常 → HTTPException 统一翻译（全端点唯一 except 出口）。

    映射矩阵：Unavailable→503（附运维通知）/ TargetNotFound→404（含跨租户）/
    VertexExists / SchemaNotReady→409 / QueryError / GraphRagError→500 /
    ValueError→422（identifier 非法 / 列白名单拒绝）/ 未知异常→500 不泄露内部细节。
    """
    if isinstance(e, GraphUnavailableError):
        # 运维通知：Nebula 不可达（通知链路自身永不抛，不影响下方 503）
        await areport_service_error(
            "nebula", "graph_rag", e, eid=ctx.tenant_id, uid=ctx.user_id
        )
        return HTTPException(
            status_code=503,
            detail={"code": "graph_unavailable", "message": e.message},
        )
    if isinstance(e, GraphTargetNotFoundError):
        return HTTPException(
            status_code=404,
            detail={"code": "graph_target_not_found", "message": e.message},
        )
    if isinstance(e, GraphVertexExistsError):
        return HTTPException(
            status_code=409,
            detail={"code": "graph_vertex_exists", "message": e.message},
        )
    if isinstance(e, GraphSchemaNotReadyError):
        return HTTPException(
            status_code=409,
            detail={"code": "graph_schema_not_ready", "message": e.message},
        )
    if isinstance(e, GraphQueryError):
        return HTTPException(
            status_code=500,
            detail={"code": "graph_query_failed", "message": e.message},
        )
    if isinstance(e, ValueError):
        return HTTPException(
            status_code=422,
            detail={"code": "graph_invalid_input", "message": str(e)},
        )
    if isinstance(e, GraphRagError):
        return HTTPException(
            status_code=500,
            detail={"code": "graph_rag_error", "message": e.message},
        )
    logger.exception("graph_rag unexpected error")
    return HTTPException(
        status_code=500,
        detail={"code": "graph_internal_error", "message": type(e).__name__},
    )


# ==========================================
# 检索主链路
# ==========================================

@router.post("/profile", response_model=TargetBackgroundReport)
@limiter.limit(_RATE)
async def graph_profile(
    request: Request, ctx: CurrentUser, payload: GraphProfileRequest
) -> TargetBackgroundReport:
    """目标背景检索：穿透表面伪装，一站式还原真实控制人 / 团伙网络 / 套牌史 / 地缘规律。"""
    try:
        return await service.aprofile(
            enterprise_id=ctx.tenant_id,
            identifier=payload.identifier,
            target_type=payload.target_type,
            max_hops=payload.max_hops,
        )
    except Exception as e:
        raise await _to_http(e, ctx)


# ==========================================
# 浏览 / 写入
# ==========================================

@router.get("/targets", response_model=TargetListOut)
@limiter.limit(_RATE)
async def list_targets(
    request: Request,
    ctx: CurrentUser,
    target_type: Optional[str] = Query(
        None, pattern=r"^(ship|vehicle|person)$", description="按目标类型过滤"
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> TargetListOut:
    """按企业浏览 target 列表（分页，vid 升序）。"""
    try:
        total, items = await service.alist_targets(
            enterprise_id=ctx.tenant_id,
            target_type=target_type,
            limit=limit,
            offset=offset,
        )
        return TargetListOut(
            total=total,
            items=[
                TargetListItem(vid=it["vid"], **_public_props(it.get("props")))
                for it in items
            ],
        )
    except Exception as e:
        raise await _to_http(e, ctx)


@router.get("/targets/{vid}", response_model=VertexDetailOut)
@limiter.limit(_RATE)
async def get_vertex_detail(
    request: Request, ctx: CurrentUser, vid: VidPath
) -> VertexDetailOut:
    """单点详情 + 一度邻居（全边型出/入双向；跨租户 404）。"""
    try:
        info, neighbors = await service.aget_vertex_detail(
            enterprise_id=ctx.tenant_id, vid=vid
        )
        tags = info.get("tags") or ["unknown"]
        return VertexDetailOut(
            vertex=VertexOut(
                vid=vid, tag=tags[0], props=_public_props(info.get("props"))
            ),
            neighbors=[
                NeighborOut(
                    vid=n["vid"],
                    edge=n["edge"],
                    direction=n["direction"],
                    props=_public_props(n.get("props")),
                )
                for n in neighbors
            ],
        )
    except Exception as e:
        raise await _to_http(e, ctx)


@router.post("/targets", response_model=VertexCreatedOut,
             status_code=status.HTTP_201_CREATED)
@limiter.limit(_RATE)
async def create_vertex(
    request: Request, ctx: CurrentUser, payload: VertexCreate
) -> VertexCreatedOut:
    """写入图顶点（enterprise_id 服务端注入；同 vid 已存在 → 409）。"""
    try:
        return await service.acreate_vertex(
            enterprise_id=ctx.tenant_id, payload=payload
        )
    except Exception as e:
        raise await _to_http(e, ctx)


@router.post("/edges", response_model=EdgeCreatedOut,
             status_code=status.HTTP_201_CREATED)
@limiter.limit(_RATE)
async def create_edge(
    request: Request, ctx: CurrentUser, payload: EdgeCreate
) -> EdgeCreatedOut:
    """写入图边（端点必须已存在且属于当前企业，否则 404 不泄露存在性）。"""
    try:
        return await service.acreate_edge(
            enterprise_id=ctx.tenant_id, payload=payload
        )
    except Exception as e:
        raise await _to_http(e, ctx)


# ==========================================
# 运维（dev 演示定位，不挂额外 scope）
# ==========================================

@router.post("/admin/ensure-schema", response_model=EnsureSchemaOut)
@limiter.limit(_RATE)
async def ensure_schema(request: Request, ctx: CurrentUser) -> EnsureSchemaOut:
    """幂等建库：SPACE / TAG / EDGE / 索引（DDL 心跳等待，重复调用无副作用）。"""
    try:
        return await service.aensure_schema_wrapped()
    except Exception as e:
        raise await _to_http(e, ctx)


@router.post("/admin/seed", response_model=SeedOut)
@limiter.limit(_RATE)
async def seed_graph(
    request: Request, ctx: CurrentUser, payload: GraphSeedRequest
) -> SeedOut:
    """seed 演示数据（dev）：幂等清空该企业全部图数据后重插金标链路。"""
    try:
        async with with_tenant_context(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            scopes=list(ctx.scopes),
        ):
            return await service.aseed_enterprise(
                enterprise_id=payload.enterprise_id
            )
    except Exception as e:
        raise await _to_http(e, ctx)


@router.get("/health", response_model=GraphHealthOut)
@limiter.limit(_RATE)
async def graph_health(request: Request, ctx: CurrentUser) -> GraphHealthOut:
    """Nebula 探活：YIELD 1 延迟（ms）；不可达 → 503。"""
    try:
        return await service.ahealth()
    except Exception as e:
        raise await _to_http(e, ctx)
