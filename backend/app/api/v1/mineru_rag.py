"""MinerU RAG REST 接口（v2 多租户 + 分类管理）。

现有 endpoint（12 个）：
- POST   /v1/mineru_rag/parse                 预览解析（不入库）
- POST   /v1/mineru_rag/documents             同步入库（解析+落盘+Milvus）
- POST   /v1/mineru_rag/documents/async       异步入库（返 task_id）
- GET    /v1/mineru_rag/tasks/{task_id}       查异步任务状态
- POST   /v1/mineru_rag/search                dense 父子检索
- POST   /v1/mineru_rag/search/fulltext       BM25
- GET    /v1/mineru_rag/documents             列表（含分类 filter）
- DELETE /v1/mineru_rag/documents             按 doc_id 批量删
- GET    /v1/mineru_rag/documents/{id}/raw    下载原文件
- GET    /v1/mineru_rag/images/{doc_id}/{sha} 下载图片
- GET    /v1/mineru_rag/collections           集合列表
- DELETE /v1/mineru_rag/collections           批量删集合

v2 新增 endpoint（9 个，分类管理）：
- GET    /v1/mineru_rag/categories            列表（含 document_count）
- POST   /v1/mineru_rag/categories            新建
- GET    /v1/mineru_rag/categories/{id}       详情（跨租户 404）
- PATCH  /v1/mineru_rag/categories/{id}       修改（code 不可改）
- DELETE /v1/mineru_rag/categories/{id}       删除（旗下文档 SET NULL）
- POST   /v1/mineru_rag/categories/seed-defaults 幂等 seed regulation/plan/technical
- GET    /v1/mineru_rag/categories/stats      统计
- PATCH  /v1/mineru_rag/documents/{id}/category 改单文档分类
- POST   /v1/mineru_rag/documents/batch-category 批量改分类

所有端点强制 CurrentUser（JWT）；service 调用包 with_tenant_context 透传 eid。
跨租户访问统一 404（与 defense / chat_history 一致，防存在性泄露）。
"""
from __future__ import annotations

import asyncio
import logging
import zlib
from pathlib import Path
from typing import Annotated, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path as FastapiPath,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
from app.agent.rag.mineru_rag import raw_files
from app.agent.rag.mineru_rag import service
from app.agent.rag.mineru_rag import tasks as task_store
from app.agent.rag.mineru_rag.milvus_client import get_async_milvus_client
from app.agent.rag.mineru_rag.schemas import aensure_collections
from app.agent.rag.parser._paths import validate_image_sha
from app.agent.rag.schemas import (
    BatchCategoryResult,
    BatchCategoryUpdate,
    BatchDocumentFolderUpdate,
    CollectionInfo,
    DeleteCollectionsRequest,
    DeleteCollectionsResult,
    DeleteDocumentsRequest,
    DeleteStats,
    DocumentCategoryUpdate,
    DocumentFolderUpdate,
    DocumentMarkdownResponse,
    DocumentRawPreviewResponse,
    DocumentSummary,
    MineruCategoryCreate,
    MineruCategoryOut,
    MineruCategoryUpdate,
    MineruFolderCreate,
    MineruFolderMove,
    MineruFolderOut,
    MineruFolderUpdate,
    MineruIngestStats,
    MineruSearchResult,
    MineruTaskResponse,
    ParsePreviewResponse,
    SearchRequest,
)
from app.auth.deps import CurrentUser
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.tenant import with_tenant_context
from app.core.time import attach_bj_tz
from app.notifications.ops_alert import areport_service_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/mineru_rag", tags=["mineru_rag"])

# 路径参数严格白名单（FastAPI converter 层 422 拦截）
DocIdPath = Annotated[int, FastapiPath(ge=0, le=2**63 - 1)]
CategoryIdPath = Annotated[int, FastapiPath(ge=1, le=2**63 - 1)]
ImageShaPath = Annotated[str, FastapiPath(pattern=r"^[A-Za-z0-9_\-]{1,128}$")]


# ==========================================
# 通用辅助
# ==========================================
async def _ensure_ready(eid: int | None = None, uid: int | None = None) -> None:
    """确保 Milvus 集合就绪；不可用抛 503。

    eid/uid 显式传入运维通知接收人——6 处调用点全在 with_tenant_context
    之外（contextvar 取不到），调用方从 CurrentUser ctx 透传。
    """
    try:
        client = await get_async_milvus_client()
        await aensure_collections(client)
    except Exception as e:
        logger.exception("milvus not ready (mineru_rag)")
        # 运维通知：Milvus 不可达（通知链路自身永不抛，不影响下方 503）
        await areport_service_error("milvus", "ensure_collections", e, eid=eid, uid=uid)
        raise HTTPException(
            status_code=503,
            detail=f"Milvus unavailable: {type(e).__name__}: {e}",
        )


async def _read_upload(file: UploadFile) -> tuple[bytes, str, str]:
    """读取 UploadFile 内容；返回 (bytes, filename, mime)。

    不在此时校验大小——`validate_upload` 会做。但为防 OOM，加一道硬上限 200MB。
    """
    content = await file.read()
    if len(content) > settings.mineru_max_upload_bytes * 4:  # 硬上限 4x 配置值
        raise HTTPException(
            status_code=413,
            detail=f"upload too large: {len(content)} bytes (hard cap)",
        )
    filename = file.filename or "upload.bin"
    mime = file.content_type or "application/octet-stream"
    return content, filename, mime


def _title_from_filename(filename: str) -> str:
    """用文件名 stem 作为 document_title（v10+）。

    `'已了解的内容.docx'` → `'已了解的内容'`；无 stem 时退化为 `'untitled'`。
    `document_id = CRC32(filename_stem)`，随文件名稳定。
    """
    stem = Path(filename).stem or "untitled"
    return stem


def _category_to_out(cat, document_count: int = 0) -> MineruCategoryOut:
    """ORM → DTO；datetime 序列化为 ISO 北京墙上时间。"""
    return MineruCategoryOut(
        id=int(cat.id),
        code=cat.code,
        name=cat.name,
        description=cat.description,
        sort_order=int(cat.sort_order),
        visibility=cat.visibility,
        owner_user_id=cat.owner_user_id,
        document_count=int(document_count),
        created_at=attach_bj_tz(cat.created_at).isoformat() if cat.created_at else None,
        updated_at=attach_bj_tz(cat.updated_at).isoformat() if cat.updated_at else None,
    )


def _validate_category_id_form(value: Optional[int]) -> Optional[int]:
    """Form 字段 category_id 校验：None / 0 / 负数 → None（未分类）。"""
    if value is None:
        return None
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


# ==========================================
# parse preview
# ==========================================
@router.post("/parse", response_model=ParsePreviewResponse)
@limiter.limit(f"{settings.rate_limit_parse_per_min}/minute")
async def parse_preview(
    request: Request,
    ctx: CurrentUser,
    file: UploadFile = File(...),
) -> ParsePreviewResponse:
    """预览解析：不入库、不落盘、不签 sha256/Redis。

    v10：`document_title` 不再由客户端表单字段提供，内部从文件名 stem 推导。
    v2：加 CurrentUser（预览不写库，tenant 上下文仅做审计 log）。
    """
    content, filename, mime = await _read_upload(file)
    document_title = _title_from_filename(filename)
    try:
        return await service.aparse_preview(
            file_bytes=content,
            filename=filename,
            mime=mime,
            document_title=document_title,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru parse preview failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.post("/parse/raw", response_model=DocumentRawPreviewResponse)
@limiter.limit(f"{settings.rate_limit_parse_per_min}/minute")
async def parse_document_raw(
    request: Request,
    ctx: CurrentUser,
    file: UploadFile = File(...),
) -> DocumentRawPreviewResponse:
    """原始文档预览：返回完整 markdown（含表格 HTML） + 图片 base64。

    与 `/parse` 区别：
    - `/parse`：经 adapter 切章节、丢原始 md、图片仅给 sha（适合 RAG 索引前预览）
    - `/parse/raw`（本接口）：保留 MinerU 原始 .md + inline 图片 base64（适合「文档浏览」）

    不入库、不落盘、不签 sha256/Redis，与 `/parse` 一致。
    """
    content, filename, mime = await _read_upload(file)
    document_title = _title_from_filename(filename)
    try:
        return await service.aparse_document_raw(
            file_bytes=content,
            filename=filename,
            mime=mime,
            document_title=document_title,
        )
    except ValueError as e:
        # ZIP 结构异常 / .md 缺失 / .md 超大 → 422
        logger.warning("parse/raw extraction failed: %s", e)
        raise HTTPException(status_code=422, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru parse/raw failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


# ==========================================
# ingest sync
# ==========================================
@router.post("/documents", response_model=MineruIngestStats)
@limiter.limit(f"{settings.rate_limit_mineru_ingest_per_min}/minute")
async def ingest_document(
    request: Request,
    ctx: CurrentUser,
    file: UploadFile = File(...),
    category_id: Annotated[
        Optional[int], Form(description="分类 ID；不传或 0/负数=未分类")
    ] = None,
    folder_id: Annotated[
        Optional[int], Form(description="目标文件夹 ID；不传=知识库根")
    ] = None,
    visibility: Annotated[
        str, Form(description="可见性：public/private（默认 private）")
    ] = "private",
) -> MineruIngestStats:
    """同步入库（长任务，HTTP 可能超时；生产用 /documents/async）。

    v2：CurrentUser 强制（eid 来自 ctx.tenant_id）；category_id Form 字段可选。
    v3：folder_id / visibility 透传给 service（INSERT-only，UPDATE 不动）。
    """
    content, filename, mime = await _read_upload(file)
    document_title = _title_from_filename(filename)
    cat_id = _validate_category_id_form(category_id)
    fld_id = _validate_category_id_form(folder_id)  # 复用：None/0/负 → None
    if visibility not in ("public", "private"):
        visibility = "private"
    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)

    try:
        async with with_tenant_context(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            scopes=ctx.scopes,
        ):
            stats = await service.aparse_and_ingest(
                file_bytes=content,
                filename=filename,
                mime=mime,
                document_title=document_title,
                enterprise_id=ctx.tenant_id,
                category_id=cat_id,
                created_by_user_id=ctx.user_id,
                folder_id=fld_id,
                visibility=visibility,
            )
            # 新上传路径：回填 document_id / category_id（用于前端跳转 / 绑定分类）
            # dedup 命中路径：service 已返 existing_doc_id / existing_category_id，
            # 不能覆写（否则会把已存在文档的 category 信息错误改写成当前请求值）
            if not stats.already_ingested:
                stats.document_id = int(zlib.crc32(document_title.encode("utf-8")))
                stats.category_id = cat_id
            return stats
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru ingest failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


# ==========================================
# ingest async + task poll
# ==========================================
@router.post("/documents/async", response_model=MineruTaskResponse)
@limiter.limit(f"{settings.rate_limit_mineru_async_per_min}/minute")
async def ingest_document_async(
    request: Request,
    ctx: CurrentUser,
    file: UploadFile = File(...),
    category_id: Annotated[
        Optional[int], Form(description="分类 ID；不传或 0/负数=未分类")
    ] = None,
    folder_id: Annotated[
        Optional[int], Form(description="文件夹 ID；不传或 0/负数=知识库根目录")
    ] = None,
) -> MineruTaskResponse:
    """异步入库：立即返 task_id；后台解析+入库；状态走 Redis。

    v2：CurrentUser 强制；category_id / folder_id Form 字段可选，透传到后台任务。
    """
    content, filename, mime = await _read_upload(file)
    from app.agent.rag.parser._security import validate_upload

    validate_upload(filename=filename, content=content, mime=mime)
    document_title = _title_from_filename(filename)
    cat_id = _validate_category_id_form(category_id)
    fld_id = _validate_category_id_form(folder_id)

    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)
    task_id = await task_store.create_task()
    # 后台任务：失败 swallow + 写 failed 状态
    asyncio.create_task(
        _run_ingest_task(
            task_id=task_id,
            file_bytes=content,
            filename=filename,
            mime=mime,
            document_title=document_title,
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            scopes=tuple(ctx.scopes or ()),
            category_id=cat_id,
            folder_id=fld_id,
        )
    )
    snap = await task_store.get_task(task_id) or {}
    return _task_response(task_id, snap)


@router.get("/tasks/{task_id}", response_model=MineruTaskResponse)
async def get_task(
    task_id: str,
    ctx: CurrentUser,
) -> MineruTaskResponse:
    snap = await task_store.get_task(task_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"task not found: {task_id}")
    return _task_response(task_id, snap)


def _task_response(task_id: str, snap: dict) -> MineruTaskResponse:
    return MineruTaskResponse(
        task_id=task_id,
        state=str(snap.get("state", "pending")),
        document_id=snap.get("document_id"),
        progress=int(snap.get("progress", 0)),
        error=snap.get("error"),
        created_at=snap.get("created_at"),
        updated_at=snap.get("updated_at"),
        already_ingested=bool(snap.get("already_ingested", False)),
        existing_category_id=snap.get("existing_category_id"),
    )


async def _run_ingest_task(
    *,
    task_id: str,
    file_bytes: bytes,
    filename: str,
    mime: str,
    document_title: str,
    enterprise_id: int,
    user_id: int,
    scopes: tuple[str, ...],
    category_id: Optional[int],
    folder_id: Optional[int],
) -> None:
    """后台 ingest；异常 swallow + 写 failed 状态。

    v2：显式包 with_tenant_context，让 service 内的 fire-and-forget MySQL 写入
    能从 contextvar 取到 eid（_apersist_document_meta 直接用入参 eid，但保持
    contextvar 一致以兼容未来扩展）。

    v3 通知系统：终态（ready / failed / deduped）触发 abroadcast 推送给用户，
    fire-and-forget 语义（失败仅 WARN 不影响主流程）。

    `asyncio.create_task` 未捕获的异常只打日志不会通知用户，所以必须 try/except。
    """
    try:
        await task_store.set_state(task_id, "parsing", progress=10)
        async with with_tenant_context(
            tenant_id=enterprise_id, user_id=user_id, scopes=scopes,
        ):
            stats = await service.aparse_and_ingest(
                file_bytes=file_bytes,
                filename=filename,
                mime=mime,
                document_title=document_title,
                enterprise_id=enterprise_id,
                category_id=category_id,
                created_by_user_id=user_id,
                folder_id=folder_id,
            )
        # dedup 命中：service 已返 existing_doc_id；非命中：CRC32(title) 计算
        if stats.already_ingested and stats.document_id:
            document_id = int(stats.document_id)
        else:
            document_id = int(zlib.crc32(document_title.encode("utf-8")))
        await task_store.set_state(
            task_id,
            "ready",
            document_id=document_id,
            progress=100,
            already_ingested=stats.already_ingested,
            existing_category_id=stats.existing_category_id,
        )
        logger.info(
            "[mineru_rag] async ingest task ready: task_id=%s doc_id=%d already_ingested=%s",
            task_id, document_id, stats.already_ingested,
        )
        # 通知系统：成功 / 去重 终态广播（fire-and-forget，不阻塞主流程）
        await _maybe_broadcast_ingest_result(
            task_id=task_id,
            filename=filename,
            enterprise_id=enterprise_id,
            user_id=user_id,
            already_ingested=stats.already_ingested,
            existing_category_id=stats.existing_category_id,
            document_id=document_id,
        )
    except Exception as e:
        logger.exception(
            "[mineru_rag] async ingest task failed: task_id=%s err=%s",
            task_id, e,
        )
        await task_store.set_state(
            task_id, "failed", error=f"{type(e).__name__}: {e}"
        )
        # 通知系统：失败终态广播（critical，需用户检查文件并重试）
        await _maybe_broadcast_ingest_failure(
            task_id=task_id,
            filename=filename,
            enterprise_id=enterprise_id,
            user_id=user_id,
            error=f"{type(e).__name__}: {e}",
        )


async def _maybe_broadcast_ingest_result(
    *,
    task_id: str,
    filename: str,
    enterprise_id: int,
    user_id: int,
    already_ingested: bool,
    existing_category_id: Optional[int],
    document_id: int,
) -> None:
    """入库成功 / 去重时广播通知。fire-and-forget：失败仅 WARN 不抛。"""
    # 延迟 import 避免循环依赖（notifications 子包未挂主路由前 import 安全）
    from app.notifications import service as notif_svc
    from app.notifications.schemas import NotificationCreate

    try:
        if already_ingested:
            # 去重：info 级别（无副作用，用户感知即可）
            payload = NotificationCreate(
                category="document",
                severity="info",
                code="document.deduped",
                title="文档已存在",
                body=f"《{filename}》已在知识库中，未重复入库",
                related_type="document",
                related_id=document_id if document_id and document_id > 0 else None,
                trace_id=task_id,
            )
        else:
            # 入库成功：success 级别
            payload = NotificationCreate(
                category="document",
                severity="success",
                code="document.upload.success",
                title="文档入库成功",
                body=f"《{filename}》已解析入库",
                related_type="document",
                related_id=document_id if document_id and document_id > 0 else None,
                trace_id=task_id,
            )
        await notif_svc.abroadcast(
            eid=enterprise_id, uid=user_id, payload=payload,
        )
    except Exception:
        logger.warning(
            "[mineru_rag] broadcast success/dedup failed task_id=%s filename=%s",
            task_id, filename, exc_info=True,
        )


async def _maybe_broadcast_ingest_failure(
    *,
    task_id: str,
    filename: str,
    enterprise_id: int,
    user_id: int,
    error: str,
) -> None:
    """入库 / 解析失败时广播通知（critical，需用户检查文件）。fire-and-forget。"""
    from app.notifications import service as notif_svc
    from app.notifications.schemas import NotificationCreate

    try:
        # 友好错误提示（不暴露完整 traceback，仅类型 + 简要消息）
        friendly = error[:200] if error else "未知原因"
        payload = NotificationCreate(
            category="document",
            severity="critical",
            code="document.parse.failed",
            title="文档解析失败",
            body=f"《{filename}》解析失败：{friendly}。请检查文件后重试",
            related_type="document",
            trace_id=task_id,
        )
        await notif_svc.abroadcast(
            eid=enterprise_id, uid=user_id, payload=payload,
        )
    except Exception:
        logger.warning(
            "[mineru_rag] broadcast failure failed task_id=%s filename=%s",
            task_id, filename, exc_info=True,
        )


# ==========================================
# search
# ==========================================
@router.post("/search", response_model=list[MineruSearchResult])
@limiter.limit(f"{settings.rate_limit_mineru_search_per_min}/minute")
async def search(
    request: Request,
    ctx: CurrentUser,
    req: SearchRequest,
) -> list[MineruSearchResult]:
    """dense 父子检索。

    v2：CurrentUser 强制；req.category_ids 先经 avalidate_category_ids 过滤跨租户 ID。
    """
    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)

    # 校验 category_ids 合法性（防伪造越权）
    valid_cat_ids: Optional[list[int]] = None
    if req.category_ids:
        try:
            valid_cat_ids = await repo_mysql.avalidate_category_ids(
                enterprise_id=ctx.tenant_id,
                category_ids=req.category_ids,
            )
        except Exception:
            logger.exception(
                "[mineru_rag] validate category_ids failed (non-fatal); eid=%d",
                ctx.tenant_id,
            )
            valid_cat_ids = None  # fallback：不加 category filter

    try:
        return await service.ahierarchical_search(
            req.query,
            enterprise_id=ctx.tenant_id,
            category_ids=valid_cat_ids,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru search failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.post("/search/fulltext", response_model=list[MineruSearchResult])
@limiter.limit(f"{settings.rate_limit_mineru_search_per_min}/minute")
async def search_fulltext(
    request: Request,
    ctx: CurrentUser,
    req: SearchRequest,
) -> list[MineruSearchResult]:
    """BM25 全文检索。

    v2：同 /search，CurrentUser 强制 + category_ids 校验。
    """
    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)

    valid_cat_ids: Optional[list[int]] = None
    if req.category_ids:
        try:
            valid_cat_ids = await repo_mysql.avalidate_category_ids(
                enterprise_id=ctx.tenant_id,
                category_ids=req.category_ids,
            )
        except Exception:
            logger.exception(
                "[mineru_rag] validate category_ids failed (non-fatal); eid=%d",
                ctx.tenant_id,
            )
            valid_cat_ids = None

    try:
        return await service.afulltext_search(
            req.query,
            enterprise_id=ctx.tenant_id,
            category_ids=valid_cat_ids,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru fulltext search failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


# ==========================================
# list / delete documents
# ==========================================
@router.get("/documents", response_model=list[DocumentSummary])
async def list_documents(
    ctx: CurrentUser,
    category_id: Annotated[
        Optional[int],
        Query(ge=1, description="按分类过滤；不传=全部分类；与 uncategorized 互斥"),
    ] = None,
    folder_id: Annotated[
        Optional[int],
        Query(ge=1, description="按文件夹过滤；不传=知识库根目录（folder_id IS NULL）"),
    ] = None,
    uncategorized: Annotated[
        bool,
        Query(description="仅返 category_id IS NULL 的文档（虚拟「未分类」条目入口）"),
    ] = False,
) -> list[DocumentSummary]:
    """列文档（聚合 chapter 维度）。

    v2：CurrentUser 强制；category_id / folder_id Query 过滤。
    folder_id 不传时只返根目录文档（排除已归到子文件夹的），避免根目录双显。

    v3：uncategorized=True 显式查 category_id IS NULL 文档（虚拟「未分类」条目入口）；
    与 category_id 互斥，同时传以 uncategorized 优先（service 层 uncategorized 分支先判）。
    """
    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)
    try:
        return await service.alist_documents(
            enterprise_id=ctx.tenant_id,
            category_id=category_id,
            folder_id=folder_id,
            uncategorized=uncategorized,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru list failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.delete("/documents", response_model=list[DeleteStats])
async def delete_documents(
    ctx: CurrentUser,
    req: DeleteDocumentsRequest,
) -> list[DeleteStats]:
    """批量删文档。

    v2：CurrentUser 强制；service 内置 eid filter，跨租户文档不会被删（返 0 行）。
    """
    await _ensure_ready(eid=ctx.tenant_id, uid=ctx.user_id)
    try:
        return await service.adelete_documents(
            req.document_ids, enterprise_id=ctx.tenant_id
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru batch delete failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


# ==========================================
# download original / image（v2：加 CurrentUser）
# ==========================================
@router.get("/documents/{document_id}/raw")
async def download_raw(document_id: DocIdPath, ctx: CurrentUser):
    pair = raw_files.read_original(document_id)
    if pair is None:
        raise HTTPException(status_code=404, detail=f"document not found: {document_id}")
    target, meta = pair
    # v2：跨租户校验（meta 不含 eid，软校验：查 MySQL mineru_documents）
    try:
        doc_meta = await repo_mysql.aget_document(
            enterprise_id=ctx.tenant_id, document_id=int(document_id),
        )
        if doc_meta is None:
            raise HTTPException(status_code=404, detail=f"document not found: {document_id}")
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            "[mineru_rag] download_raw tenant check failed (fallback allow); eid=%d did=%d",
            ctx.tenant_id, document_id,
        )
    return FileResponse(
        path=str(target),
        filename=meta.get("purified_filename") or target.name,
        media_type=meta.get("mime_type", "application/octet-stream"),
    )


@router.get("/images/{document_id}/{image_sha}")
async def download_image(
    document_id: DocIdPath,
    image_sha: ImageShaPath,
    ctx: CurrentUser,
):
    # 二次校验（即使 FastAPI converter 已挡）
    validate_image_sha(image_sha)
    # v2：跨租户校验（同 download_raw）
    try:
        doc_meta = await repo_mysql.aget_document(
            enterprise_id=ctx.tenant_id, document_id=int(document_id),
        )
        if doc_meta is None:
            raise HTTPException(status_code=404, detail=f"document not found: {document_id}")
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            "[mineru_rag] download_image tenant check failed (fallback allow); eid=%d did=%d",
            ctx.tenant_id, document_id,
        )
    target = raw_files.read_image(document_id, image_sha)
    if target is None:
        raise HTTPException(
            status_code=404,
            detail=f"image not found: doc_id={document_id} sha={image_sha}",
        )
    return FileResponse(path=str(target), media_type="image/jpeg")


# ==========================================
# collections 管理（v2：加 CurrentUser）
# ==========================================
async def _alist_collections_local() -> list[CollectionInfo]:
    """list_collections 本地包装：RAG 集合标签走 mineru_rag。"""
    from app.agent.rag.mineru_rag import repository as repo

    client = await get_async_milvus_client()
    rag_set = {settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll}
    names = await repo.alist_collections(client)
    infos: list[CollectionInfo] = []
    for name in names:
        try:
            row_count = await repo.aget_collection_row_count(client, name)
        except Exception:
            logger.exception("[mineru_rag] get_collection_stats failed: %s", name)
            row_count = -1
        infos.append(
            CollectionInfo(
                name=name, row_count=row_count, is_rag_collection=name in rag_set
            )
        )
    infos.sort(key=lambda c: (not c.is_rag_collection, c.name))
    return infos


@router.get("/collections", response_model=list[CollectionInfo])
async def list_collections(ctx: CurrentUser) -> list[CollectionInfo]:
    try:
        return await _alist_collections_local()
    except Exception as e:
        logger.exception("mineru list collections failed")
        raise HTTPException(status_code=503, detail=f"Milvus unavailable: {type(e).__name__}: {e}")


@router.delete("/collections", response_model=DeleteCollectionsResult)
async def delete_collections(
    ctx: CurrentUser,
    req: DeleteCollectionsRequest,
) -> DeleteCollectionsResult:
    """⚠ 危险操作：drop collection 不可逆。仅 owner 角色建议（本期不强制 scope）。"""
    from app.agent.rag.mineru_rag import repository as repo

    try:
        client = await get_async_milvus_client()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Milvus unavailable: {type(e).__name__}: {e}")

    deleted: list[str] = []
    failed: list[dict] = []
    for name in req.collection_names:
        try:
            if not await repo.ahas_collection(client, name):
                failed.append({"name": name, "error": "collection not found"})
                continue
            await repo.adrop_collection(client, name)
            deleted.append(name)
            logger.info(
                "[mineru_rag] dropped collection: %s by user=%d",
                name, ctx.user_id,
            )
        except Exception as e:
            logger.exception("[mineru_rag] drop failed: %s", name)
            failed.append({"name": name, "error": f"{type(e).__name__}: {e}"})
    return DeleteCollectionsResult(deleted=deleted, failed=failed)


# ==========================================
# 分类管理（v2 新增 9 个 endpoint）
# ==========================================
@router.get("/categories", response_model=list[MineruCategoryOut])
async def list_categories(ctx: CurrentUser) -> list[MineruCategoryOut]:
    """列出当前 user 在 enterprise 内可见的全部分类。

    v3：visibility 过滤（public OR owner==user_id）；附带 document_count。
    v4：通过 service.alist_categories_workspace 末尾注入虚拟「未分类」条目
        （category_id IS NULL 文档的 UI 入口，count > 0 时才出现）。
    """
    try:
        return await service.alist_categories_workspace(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
        )
    except Exception as e:
        logger.exception("mineru list categories failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.post("/categories", response_model=MineruCategoryOut, status_code=201)
async def create_category(
    ctx: CurrentUser,
    body: MineruCategoryCreate,
) -> MineruCategoryOut:
    """新建分类。

    code 缺省时由 service 自动生成 `cat_<8位hex>`；显式传 code 时
    (eid, code) 唯一冲突 → 409 category_code_taken。
    同企业 name 唯一：重名 → 409 category_name_taken。v3：visibility + owner_user_id 透传。
    """
    try:
        cat = await service.acreate_category_workspace(
            enterprise_id=ctx.tenant_id,
            code=body.code,  # None 时自动生成
            name=body.name,
            description=body.description,
            sort_order=body.sort_order,
            visibility=body.visibility,
            owner_user_id=ctx.user_id,
            created_by_user_id=ctx.user_id,
        )
    except IntegrityError as e:
        # name 冲突 / 显式传 code 冲突会冒到这里（自动生成的 code 已在 service 层重试消化）
        msg = str(e.orig) if e.orig else str(e)
        if "ux_mineru_cat_eid_name" in msg:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "category_name_taken",
                    "message": f"分类名称已存在: {body.name}",
                },
            )
        if "ux_mineru_cat_eid_code" in msg or "Duplicate" in msg:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "category_code_taken",
                    "message": f"分类代码已存在: {body.code}",
                },
            )
        logger.exception("mineru create category integrity error")
        raise HTTPException(status_code=500, detail=f"integrity: {msg}")
    except SQLAlchemyError as e:
        logger.exception("mineru create category db error")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    return _category_to_out(cat, 0)


@router.get("/categories/stats")
async def categories_stats(ctx: CurrentUser) -> dict:
    """分类统计：每类 document_count + total_chars（聚合）。

    与 GET /categories 区别：本接口额外返 uncategorized_count（未分类文档数）。
    """
    try:
        cats = await repo_mysql.alist_categories(enterprise_id=ctx.tenant_id)
        counts = await repo_mysql.acount_documents_group_by_category(
            enterprise_id=ctx.tenant_id,
        )
        total_docs = await repo_mysql.acount_documents(enterprise_id=ctx.tenant_id)
        categorized = sum(counts.values())
        return {
            "categories": [
                _category_to_out(c, counts.get(c.id, 0)).model_dump()
                for c in cats
            ],
            "total_documents": total_docs,
            "categorized_count": categorized,
            "uncategorized_count": max(0, total_docs - categorized),
        }
    except Exception as e:
        logger.exception("mineru categories stats failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.get("/categories/{category_id}", response_model=MineruCategoryOut)
async def get_category(
    ctx: CurrentUser,
    category_id: CategoryIdPath,
) -> MineruCategoryOut:
    """单分类详情；跨租户 404。"""
    cat = await repo_mysql.aget_category(
        enterprise_id=ctx.tenant_id, category_id=category_id,
    )
    if cat is None:
        raise HTTPException(status_code=404, detail=f"category not found: {category_id}")
    counts = await repo_mysql.acount_documents_group_by_category(
        enterprise_id=ctx.tenant_id,
    )
    return _category_to_out(cat, counts.get(cat.id, 0))


@router.patch("/categories/{category_id}", response_model=MineruCategoryOut)
async def update_category(
    ctx: CurrentUser,
    category_id: CategoryIdPath,
    body: MineruCategoryUpdate,
) -> MineruCategoryOut:
    """修改分类（code 不可改）。返 404 当跨租户或不存在；改名撞同企业唯一约束 → 409。"""
    update_data = body.model_dump(exclude_none=True)
    if not update_data:
        # 空改：仅查返回（不写库，updated_at 不动）
        cat = await repo_mysql.aget_category(
            enterprise_id=ctx.tenant_id, category_id=category_id,
        )
        if cat is None:
            raise HTTPException(status_code=404, detail=f"category not found: {category_id}")
        counts = await repo_mysql.acount_documents_group_by_category(
            enterprise_id=ctx.tenant_id,
        )
        return _category_to_out(cat, counts.get(cat.id, 0))

    try:
        rowcount = await repo_mysql.aupdate_category(
            enterprise_id=ctx.tenant_id,
            category_id=category_id,
            **update_data,
        )
    except IntegrityError as e:
        # UPDATE 撞 (eid, name) 唯一约束（改名重名，含并发竞态）→ 409
        msg = str(e.orig) if e.orig else str(e)
        if "ux_mineru_cat_eid_name" in msg or "Duplicate" in msg:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "category_name_taken",
                    "message": f"分类名称已存在: {update_data.get('name')}",
                },
            )
        logger.exception("mineru update category integrity error")
        raise HTTPException(status_code=500, detail=f"integrity: {msg}")
    if rowcount == 0:
        raise HTTPException(status_code=404, detail=f"category not found: {category_id}")
    cat = await repo_mysql.aget_category(
        enterprise_id=ctx.tenant_id, category_id=category_id,
    )
    assert cat is not None  # 刚 update 成功

    # 若改了 visibility，cascade 同步所有子 folder.visibility（继承语义）
    if "visibility" in update_data:
        await service.acascade_folder_visibility_on_category_update(
            enterprise_id=ctx.tenant_id,
            category_id=category_id,
            new_visibility=update_data["visibility"],
            new_owner_user_id=cat.owner_user_id,
        )

    counts = await repo_mysql.acount_documents_group_by_category(
        enterprise_id=ctx.tenant_id,
    )
    return _category_to_out(cat, counts.get(cat.id, 0))


@router.delete("/categories/{category_id}")
async def delete_category(
    ctx: CurrentUser,
    category_id: CategoryIdPath,
) -> dict:
    """删除分类；旗下文档 category_id 自动 SET NULL（FK ondelete）。

    Milvus 镜像不主动改（搜索时 category_id 仍带原值，但 MySQL 真相源已 NULL；
    下次 ingest/重传时 Milvus 才会刷新）。本期这是可接受的不一致：搜索 filter
    按 MySQL 校验合法性，删除的分类 ID 不在合法列表里 → 自动 fallback 到不加 filter。

    返 {deleted: true, category_id, affected_documents}。
    """
    # 先查文档数（删后返 0，给前端展示「N 篇文档已置未分类」）
    cat = await repo_mysql.aget_category(
        enterprise_id=ctx.tenant_id, category_id=category_id,
    )
    if cat is None:
        raise HTTPException(status_code=404, detail=f"category not found: {category_id}")
    counts = await repo_mysql.acount_documents_group_by_category(
        enterprise_id=ctx.tenant_id,
    )
    affected = counts.get(category_id, 0)

    rowcount = await repo_mysql.adelete_category(
        enterprise_id=ctx.tenant_id, category_id=category_id,
    )
    if rowcount == 0:
        # 极少：刚 fetch 到但删时被并发删了
        raise HTTPException(status_code=404, detail=f"category not found: {category_id}")

    logger.info(
        "[mineru_rag] category deleted: eid=%d cat_id=%d code=%s affected_docs=%d",
        ctx.tenant_id, category_id, cat.code, affected,
    )
    return {
        "deleted": True,
        "category_id": category_id,
        "affected_documents": affected,
    }


@router.post("/categories/seed-defaults")
async def seed_default_categories(ctx: CurrentUser) -> dict:
    """幂等 seed 3 个默认分类：regulation / plan / technical。

    v3：强制 visibility=public + owner_user_id=NULL（企业级公共库）。
    """
    defaults = [
        {
            "code": "regulation",
            "name": "法规类",
            "description": "法律、法规、规章制度",
            "sort_order": 10,
        },
        {
            "code": "plan",
            "name": "预案类",
            "description": "应急预案、行动方案",
            "sort_order": 20,
        },
        {
            "code": "technical",
            "name": "技术类",
            "description": "技术文档、操作手册",
            "sort_order": 30,
        },
    ]

    created: list[dict] = []
    skipped: list[str] = []

    for d in defaults:
        existing = await repo_mysql.aget_category_by_code(
            enterprise_id=ctx.tenant_id, code=d["code"],
        )
        if existing is not None:
            skipped.append(d["code"])
            continue
        try:
            cat = await repo_mysql.acreate_category(
                enterprise_id=ctx.tenant_id,
                code=d["code"],
                name=d["name"],
                description=d["description"],
                sort_order=d["sort_order"],
                created_by_user_id=ctx.user_id,
                visibility="public",
                owner_user_id=None,
                explicit_owner_none=True,
            )
            created.append({"id": int(cat.id), "code": cat.code, "name": cat.name})
        except IntegrityError:
            # 并发竞争另一请求先建了，或用户已建同名库（(eid, name) 唯一）——均跳过
            skipped.append(d["code"])

    return {"created": created, "skipped": skipped}


# ==========================================
# 文档分类调整（v2 新增）
# ==========================================
@router.patch("/documents/{document_id}/category", response_model=dict)
async def update_document_category(
    ctx: CurrentUser,
    document_id: DocIdPath,
    body: DocumentCategoryUpdate,
) -> dict:
    """修改单个文档的分类。

    category_id=None 表示清空分类；非空时校验是否属于当前 enterprise（防伪造）。
    文档不存在（MySQL 行缺失）→ 自动 upsert（带 eid 防越权）。
    """
    # 校验 category_id 合法性
    if body.category_id is not None:
        cat = await repo_mysql.aget_category(
            enterprise_id=ctx.tenant_id, category_id=int(body.category_id),
        )
        if cat is None:
            raise HTTPException(
                status_code=404,
                detail=f"category not found: {body.category_id}",
            )

    # 先尝试 update；rowcount=0 时 upsert 补齐
    rowcount = await repo_mysql.aupdate_document_category(
        enterprise_id=ctx.tenant_id,
        document_id=int(document_id),
        category_id=body.category_id,
    )
    if rowcount == 0:
        # MySQL 行缺失：拉 Milvus 元信息补齐
        # 这里仅创建占位行（不带 sha256 / size_bytes，由后续 ingest 补齐）
        try:
            client = await get_async_milvus_client()
            from app.agent.rag.mineru_rag import repository as repo

            rows = await repo.aquery_chapters_by_document(
                client, int(document_id), filter_expr=f"enterprise_id == {ctx.tenant_id}",
            )
            if not rows:
                raise HTTPException(
                    status_code=404,
                    detail=f"document not found: {document_id}",
                )
            doc_title = rows[0].get("document_title", "")
            await repo_mysql.aupsert_document(
                enterprise_id=ctx.tenant_id,
                document_id=int(document_id),
                document_title=doc_title,
                category_id=body.category_id,
                chapter_count=len(rows),
                created_by_user_id=ctx.user_id,
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("mineru update_document_category upsert fallback failed")
            raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    return {
        "updated": True,
        "document_id": int(document_id),
        "category_id": body.category_id,
    }


@router.post("/documents/batch-category", response_model=BatchCategoryResult)
async def batch_update_document_category(
    ctx: CurrentUser,
    body: BatchCategoryUpdate,
) -> BatchCategoryResult:
    """批量改文档分类。

    单事务内 IN(...)；不存在/跨租户的 id 自然 rowcount < len(ids)。
    category_id 非空时校验合法性（不合法整批拒绝 404）。
    """
    if body.category_id is not None:
        cat = await repo_mysql.aget_category(
            enterprise_id=ctx.tenant_id, category_id=int(body.category_id),
        )
        if cat is None:
            raise HTTPException(
                status_code=404,
                detail=f"category not found: {body.category_id}",
            )

    try:
        rowcount = await repo_mysql.aupdate_documents_category_batch(
            enterprise_id=ctx.tenant_id,
            document_ids=body.document_ids,
            category_id=body.category_id,
        )
    except SQLAlchemyError as e:
        logger.exception("mineru batch update category db error")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    # 区分命中与失败：MySQL rowcount 是总数，逐 id 反查区分
    # 简化处理：rowcount == len(unique_ids) 时全部成功；否则全部标记 failed（保守）
    unique_ids = list(dict.fromkeys(int(i) for i in body.document_ids if i > 0))
    if rowcount == len(unique_ids):
        return BatchCategoryResult(
            updated=unique_ids,
            updated_count=rowcount,
        )

    # 部分：反查谁成功（category_id 已改为目标值）
    from app.agent.rag.mineru_rag.models import MineruDocument
    from sqlalchemy import and_, select
    from app.db.mysql.session import async_session_factory

    updated_list: list[int] = []
    try:
        async with async_session_factory() as s:
            stmt = select(MineruDocument.document_id).where(
                and_(
                    MineruDocument.enterprise_id == ctx.tenant_id,
                    MineruDocument.document_id.in_(unique_ids),
                )
            )
            if body.category_id is None:
                stmt = stmt.where(MineruDocument.category_id.is_(None))
            else:
                stmt = stmt.where(
                    MineruDocument.category_id == int(body.category_id)
                )
            result = await s.execute(stmt)
            updated_list = [int(r[0]) for r in result.all()]
    except Exception:
        logger.exception("mineru batch update category post-query failed")
        updated_list = []

    failed_ids = [i for i in unique_ids if i not in set(updated_list)]
    failed = [
        {"document_id": i, "error": "not found or cross-tenant"} for i in failed_ids
    ]
    return BatchCategoryResult(
        updated=updated_list,
        failed=failed,
        updated_count=len(updated_list),
        failed_count=len(failed),
    )


# ==========================================
# v3 工作空间扩展：folder + visibility + export + markdown
# 共 10 个 endpoint：
# - POST   /folders                       新建文件夹
# - GET    /folders                       列出 category 下文件夹（query: category_id, parent_folder_id?）
# - GET    /folders/{id}                  文件夹详情
# - PATCH  /folders/{id}                  修改（name/sort_order/visibility）
# - DELETE /folders/{id}                  删除（CASCADE 子 + SET NULL 文档）
# - PATCH  /documents/{id}/folder         单文档移动
# - POST   /documents/batch-folder        批量移动
# - GET    /categories/{id}/export        导出知识库 zip
# - GET    /folders/{id}/export           导出文件夹 zip
# - GET    /documents/{id}/markdown       markdown 预览
# ==========================================
FolderIdPath = Annotated[int, FastapiPath(ge=1, le=2**63 - 1)]


@router.post("/folders", response_model=MineruFolderOut, status_code=201)
async def create_folder(
    ctx: CurrentUser,
    body: MineruFolderCreate,
) -> MineruFolderOut:
    """新建文件夹；强制 1 层嵌套 + parent 必须同 category。

    异常映射：
    - 404：category / parent_folder 跨租户
    - 400：parent.category != target_category / 嵌套超 1 层
    - 409：同 (eid, cat, parent, name) 已存在
    """
    try:
        async with with_tenant_context(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            scopes=ctx.scopes,
        ):
            return await service.acreate_folder_workspace(
                enterprise_id=ctx.tenant_id,
                category_id=body.category_id,
                name=body.name,
                parent_folder_id=body.parent_folder_id,
                sort_order=body.sort_order,
                owner_user_id=ctx.user_id,
                created_by_user_id=ctx.user_id,
            )
    except service._CategoryNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"category not found: {body.category_id}",
        )
    except service._FolderNotFoundError as e:
        raise HTTPException(
            status_code=404,
            detail=f"parent folder not found: {e.folder_id}",
        )
    except service._FolderParentMismatchError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except service._FolderNestingError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        # 同名冲突 → 409
        raise HTTPException(status_code=409, detail=str(e))
    except IntegrityError as e:
        logger.warning("[mineru_rag] create folder integrity: %s", e)
        raise HTTPException(status_code=409, detail="folder name already exists")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru create folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.get("/folders", response_model=list[MineruFolderOut])
async def list_folders(
    ctx: CurrentUser,
    category_id: Annotated[int, Query(ge=1, description="知识库 ID（必填）")],
    parent_folder_id: Annotated[
        Optional[int],
        Query(ge=1, description="父文件夹 ID；None=知识库根目录下的文件夹"),
    ] = None,
) -> list[MineruFolderOut]:
    """列出指定 category 下的文件夹（可选 parent_folder_id 过滤）。

    visibility 过滤：public OR owner==当前 user。
    """
    try:
        return await service.alist_folders_workspace(
            enterprise_id=ctx.tenant_id,
            category_id=category_id,
            parent_folder_id=parent_folder_id,
            user_id=ctx.user_id,
        )
    except service._CategoryNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"category not found: {category_id}",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru list folders failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.get("/folders/{folder_id}", response_model=MineruFolderOut)
async def get_folder(
    ctx: CurrentUser,
    folder_id: FolderIdPath,
) -> MineruFolderOut:
    """文件夹详情；跨租户 404。"""
    try:
        return await service.aget_folder_workspace(
            enterprise_id=ctx.tenant_id,
            folder_id=folder_id,
        )
    except service._FolderNotFoundError:
        raise HTTPException(status_code=404, detail=f"folder not found: {folder_id}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru get folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.patch("/folders/{folder_id}", response_model=MineruFolderOut)
async def update_folder(
    ctx: CurrentUser,
    folder_id: FolderIdPath,
    body: MineruFolderUpdate,
) -> MineruFolderOut:
    """修改文件夹（name / sort_order / visibility）。

    category_id / parent_folder_id 不可改（移动用 /documents/{id}/folder）。
    跨租户 404；同名冲突 409。
    """
    update_data = body.model_dump(exclude_none=True)
    if not update_data:
        return await service.aget_folder_workspace(
            enterprise_id=ctx.tenant_id, folder_id=folder_id,
        )
    try:
        return await service.aupdate_folder_workspace(
            enterprise_id=ctx.tenant_id,
            folder_id=folder_id,
            **update_data,
        )
    except service._FolderNotFoundError:
        raise HTTPException(status_code=404, detail=f"folder not found: {folder_id}")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except IntegrityError as e:
        logger.warning("[mineru_rag] update folder integrity: %s", e)
        raise HTTPException(status_code=409, detail="folder name conflict")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru update folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.patch("/folders/{folder_id}/category")
async def move_folder(
    ctx: CurrentUser,
    folder_id: FolderIdPath,
    body: MineruFolderMove,
) -> dict:
    """移动文件夹到目标分类根目录（级联子文件夹 + 旗下文档）。

    同分类幂等（updated=False）；目标分类不存在 / 目标根层同名 → 400；跨租户 → 404。
    """
    try:
        return await service.amove_folder(
            enterprise_id=ctx.tenant_id,
            folder_id=folder_id,
            target_category_id=body.target_category_id,
        )
    except service._FolderNotFoundError:
        raise HTTPException(status_code=404, detail=f"folder not found: {folder_id}")
    except ValueError as e:
        # 目标分类不存在 / 根层同名冲突
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru move folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.delete("/folders/{folder_id}")
async def delete_folder(
    ctx: CurrentUser,
    folder_id: FolderIdPath,
) -> dict:
    """删除文件夹。

    ON DELETE CASCADE：子文件夹级联删（业务层只允许 1 层，schema 层兜底）。
    旗下文档（含子文件夹下）移到「未分类」（folder_id + category_id 置 NULL）。

    返 {deleted, folder_id, affected_documents}。
    """
    try:
        return await service.adelete_folder_workspace(
            enterprise_id=ctx.tenant_id,
            folder_id=folder_id,
        )
    except service._FolderNotFoundError:
        raise HTTPException(status_code=404, detail=f"folder not found: {folder_id}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru delete folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.patch("/documents/{document_id}/folder")
async def update_document_folder(
    ctx: CurrentUser,
    document_id: DocIdPath,
    body: DocumentFolderUpdate,
) -> dict:
    """把文档移到指定文件夹（或知识库根）。

    folder_id=None + target_category_id=X：移到知识库 X 的根目录。
    folder_id=Y + target_category_id=X：Y 必须属于 X。
    """
    try:
        return await service.amove_document(
            enterprise_id=ctx.tenant_id,
            document_id=int(document_id),
            folder_id=body.folder_id,
            target_category_id=body.target_category_id,
        )
    except service._DocumentNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"document not found: {document_id}",
        )
    except service._FolderNotFoundError as e:
        raise HTTPException(
            status_code=404, detail=f"folder not found: {e.folder_id}",
        )
    except ValueError as e:
        # folder.category != target_category
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru update document folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.post("/documents/batch-folder", response_model=BatchCategoryResult)
async def batch_update_document_folder(
    ctx: CurrentUser,
    body: BatchDocumentFolderUpdate,
) -> BatchCategoryResult:
    """批量移动文档到文件夹。"""
    try:
        result = await service.amove_documents_batch(
            enterprise_id=ctx.tenant_id,
            document_ids=body.document_ids,
            folder_id=body.folder_id,
            target_category_id=body.target_category_id,
        )
    except service._FolderNotFoundError as e:
        raise HTTPException(
            status_code=404, detail=f"folder not found: {e.folder_id}",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru batch update folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    return BatchCategoryResult(
        updated=result["updated"],
        failed=result["failed"],
        updated_count=result["updated_count"],
        failed_count=result["failed_count"],
    )


# ==========================================
# 导出 zip（流式）
# ==========================================
def _build_zip_filename(prefix: str, name: str) -> str:
    """生成导出 zip 文件名：{prefix}_{name}_{timestamp}.zip"""
    import re
    from datetime import datetime
    safe_name = re.sub(r"[\\/:*?\"<>|]", "_", name or "untitled").strip().rstrip(".") or "untitled"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{safe_name}_{ts}.zip"


def _build_content_disposition(filename: str) -> str:
    """构造 Content-Disposition：兼容 latin-1 fallback + RFC 5987 UTF-8。

    浏览器优先认 filename*=UTF-8''<pct-encoded>；老浏览器 fallback filename=<ascii>。
    """
    from urllib.parse import quote
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii") or "export.zip"
    return (
        f'attachment; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


@router.get("/categories/{category_id}/export")
async def export_category(
    ctx: CurrentUser,
    category_id: CategoryIdPath,
) -> StreamingResponse:
    """导出整个知识库的 zip（最多 100 文档，超出 400）。

    zip 结构：
        {doc_title}/{doc_title}{ext}   原文件
        {doc_title}/meta.json          解析元信息
        manifest.json                  导出清单（含所有 doc 元信息 + category 信息）
    """
    try:
        agen, doc_count, cat_name = await service.aexport_category_zip_stream(
            enterprise_id=ctx.tenant_id,
            category_id=category_id,
        )
    except service._CategoryNotFoundError:
        raise HTTPException(status_code=404, detail=f"category not found: {category_id}")
    except ValueError as e:
        # 超过 100 文档
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru export category failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    filename = _build_zip_filename("category", cat_name)
    headers = {
        "Content-Disposition": _build_content_disposition(filename),
        "X-Export-Document-Count": str(doc_count),
    }
    return StreamingResponse(
        agen,
        media_type="application/zip",
        headers=headers,
    )


@router.get("/folders/{folder_id}/export")
async def export_folder(
    ctx: CurrentUser,
    folder_id: FolderIdPath,
) -> StreamingResponse:
    """导出文件夹内文档 zip。"""
    try:
        agen, doc_count, folder_name = await service.aexport_folder_zip_stream(
            enterprise_id=ctx.tenant_id,
            folder_id=folder_id,
        )
    except service._FolderNotFoundError:
        raise HTTPException(status_code=404, detail=f"folder not found: {folder_id}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru export folder failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    filename = _build_zip_filename("folder", folder_name)
    headers = {
        "Content-Disposition": _build_content_disposition(filename),
        "X-Export-Document-Count": str(doc_count),
    }
    return StreamingResponse(
        agen,
        media_type="application/zip",
        headers=headers,
    )


# ==========================================
# Markdown 预览（从 Milvus 拼接）
# ==========================================
@router.get(
    "/documents/{document_id}/markdown",
    response_model=DocumentMarkdownResponse,
)
async def get_document_markdown(
    ctx: CurrentUser,
    document_id: DocIdPath,
) -> DocumentMarkdownResponse:
    """从 Milvus 拉所有 chapter 拼成 markdown。

    跨租户 404；Milvus 不可达 503；空文档返 markdown=""。
    """
    try:
        return await service.aget_document_markdown(
            enterprise_id=ctx.tenant_id,
            document_id=int(document_id),
        )
    except service._DocumentNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"document not found: {document_id}",
        )
    except RuntimeError as e:
        # Milvus 不可达（旧文档无落盘 .md 时 fallback 走 Milvus 重建，抛 RuntimeError）
        await areport_service_error(
            "milvus", "get_markdown", e, eid=ctx.tenant_id, uid=ctx.user_id,
        )
        raise HTTPException(status_code=503, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("mineru get document markdown failed")
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
