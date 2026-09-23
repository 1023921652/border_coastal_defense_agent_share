"""chat history FastAPI 路由（被 app/api/v1/chat.py include）。

8 个 endpoint（统一 /v1/chat 前缀，tag=chat-history）：
- GET    /v1/chat/sessions                            会话列表（搜索 + 过滤 + 分页）
- GET    /v1/chat/sessions/{thread_id}                单会话元数据
- PATCH  /v1/chat/sessions/{thread_id}                更新（title/tags/pinned/archived）
- DELETE /v1/chat/sessions/{thread_id}                删除（MySQL 三表 + 文件目录）
- DELETE /v1/chat/sessions/{thread_id}/messages       多选删除消息（幂等，返实际删除数）
- GET    /v1/chat/sessions/{thread_id}/messages       单会话消息列表
- POST   /v1/chat/sessions/{thread_id}/export         单会话导出（md/json）
- GET    /v1/chat/sessions/export                     批量导出 zip
- POST   /v1/chat/messages/search                     跨会话全文搜索

Phase 2 资产 endpoint（4 个）：
- POST   /v1/chat/sessions/{thread_id}/assets             上传图片（含 EXIF 剥离 + 缩略图）
- GET    /v1/chat/sessions/{thread_id}/assets/{asset_id}   下载（含 Range / ETag / LRU touch）
- DELETE /v1/chat/sessions/{thread_id}/assets/{asset_id}   删除（owner 校验 + ref_count-1）
- POST   /v1/chat/sessions/import                          一次性导入（迁移用）

异常翻译矩阵（与 exceptions.py 对齐）：
- NotFoundError → 404
- ValidationError → 422
- QuotaExceededError → 413（code=quota_exceeded）
- HistoryError → 500
- CircuitOpenError → 503
"""
from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse

from app.auth.deps import CurrentUser
from app.chat.history import assets_service, service as svc
from app.chat.history.exceptions import (
    AssetError,
    AssetNotFoundError,
    AssetValidationError,
    CircuitOpenError,
    HistoryError,
    NotFoundError,
    PersistenceError,
    QuotaExceededError,
    StorageError,
    ValidationError,
)
from app.chat.history.schemas import (
    AssetDeleteResult,
    AssetUploadResponse,
    DeleteMessagesRequest,
    DeleteMessagesResponse,
    DeleteResult,
    ExportReq,
    ImportReq,
    ImportResult,
    MessageListPage,
    SearchReq,
    SearchResultPage,
    SessionDetail,
    SessionListPage,
    SessionUpdateReq,
)
from app.core.config import settings
from app.core.rate_limit import limiter, user_or_ip_key_func

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat-history"])


# ============ 异常 → HTTP ============
def _to_http(exc: HistoryError) -> HTTPException:
    """业务异常 → HTTPException。"""
    if isinstance(exc, AssetNotFoundError):
        # 不泄露存在性：404 即可
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, QuotaExceededError):
        # 配额超限：413 + code 标识，前端据此提示清理历史
        return HTTPException(
            status_code=413,
            detail={"code": "quota_exceeded", "message": str(exc)},
        )
    if isinstance(exc, AssetValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, ValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, CircuitOpenError):
        # 文件熔断属于降级，主路径不阻塞；HTTP 层透明
        logger.warning("history circuit open (degraded): %s", exc)
        return HTTPException(status_code=503, detail="file storage temporarily unavailable")
    if isinstance(exc, StorageError):
        logger.warning("asset storage error: %s", exc)
        return HTTPException(status_code=503, detail="asset storage temporarily unavailable")
    if isinstance(exc, PersistenceError):
        return HTTPException(status_code=500, detail=f"persistence error: {exc}")
    return HTTPException(status_code=500, detail=str(exc))


def _session_to_detail(s) -> SessionDetail:
    """ChatSession ORM → SessionDetail DTO。"""
    return SessionDetail(
        thread_id=s.thread_id,
        title=s.title,
        title_edited=bool(s.title_edited),
        tags=list(s.tags) if s.tags else [],
        pinned=bool(s.pinned),
        archived=bool(s.archived),
        message_count=int(s.message_count or 0),
        last_user_msg_snippet=s.last_user_msg_snippet,
        last_assistant_msg_snippet=s.last_assistant_msg_snippet,
        keywords=s.keywords,
        created_at=s.created_at,
        last_message_at=s.last_message_at,
    )


def _extract_image_asset_ids_from_raw(raw_payload: object) -> list[str]:
    """从持久化的 raw_payload（JSON dict / langchain dump）中抽 asset:// id。

    raw_payload 形如 {"role":"user","content":[...,{"type":"image_url","image_url":{"url":"asset://xx"}}],...}
    """
    if not isinstance(raw_payload, dict):
        return []
    content = raw_payload.get("content")
    if not isinstance(content, list):
        return []
    out: list[str] = []
    for p in content:
        if not isinstance(p, dict) or p.get("type") != "image_url":
            continue
        url = (p.get("image_url") or {}).get("url") or ""
        if isinstance(url, str) and url.startswith("asset://"):
            aid = url[len("asset://"):].strip()
            if aid and aid not in out:
                out.append(aid)
    return out


# ============ 1. GET /v1/chat/sessions ============
@router.get("/v1/chat/sessions", response_model=SessionListPage)
@limiter.limit("30/minute")
async def list_sessions(
    request: Request,
    ctx: CurrentUser,
    keyword: str | None = Query(None, max_length=64),
    pinned_only: bool = Query(False),
    include_archived: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """会话列表（搜索 + 过滤 + 分页）。

    排序：pinned DESC, last_message_at DESC。
    """
    from app.chat.history.repository import alist_sessions

    try:
        rows, total = await alist_sessions(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            keyword=keyword,
            pinned_only=pinned_only,
            include_archived=include_archived,
            page=page,
            page_size=page_size,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return SessionListPage(
        total=total,
        page=page,
        page_size=page_size,
        items=[_session_to_detail(r) for r in rows],
    )


# ============ 2. GET /v1/chat/sessions/export（批量导出，必须在 {thread_id} 之前注册）============
@router.get("/v1/chat/sessions/export")
@limiter.limit("1/minute")
async def export_all_sessions(
    request: Request,
    ctx: CurrentUser,
):
    """批量导出该 user 全部会话 zip。

    上限 chat_history_export_max_sessions；超限 truncated=True（X-Truncated 头）。
    无会话 → 404。

    注意：必须注册在 /sessions/{thread_id} 之前，否则 thread_id="export" 会被
    动态路由抢占。FastAPI 按注册顺序匹配，先注册先匹配。
    """
    try:
        filename, zip_bytes, truncated = await svc.aexport_all_sessions(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
    }
    if truncated:
        headers["X-Truncated"] = "true"

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers=headers,
    )


# ============ 3. GET /v1/chat/sessions/{thread_id} ============
@router.get("/v1/chat/sessions/{thread_id}", response_model=SessionDetail)
@limiter.limit("30/minute")
async def get_session(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
):
    """单会话元数据。跨租户/不存在 → 404。"""
    from app.chat.history.repository import afetch_session

    try:
        sess = await afetch_session(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    if sess is None:
        raise HTTPException(status_code=404, detail=f"session not found: {thread_id}")
    return _session_to_detail(sess)


# ============ 3. PATCH /v1/chat/sessions/{thread_id} ============
@router.patch("/v1/chat/sessions/{thread_id}", response_model=SessionDetail)
@limiter.limit("10/minute")
async def update_session(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
    body: SessionUpdateReq,
):
    """更新会话元数据（title/tags/pinned/archived）。

    title 非空时同步 title_edited=True。
    至少 1 个字段非 None，否则 422。
    """
    try:
        updated = await svc.aupdate_session(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            title=body.title,
            tags=body.tags,
            pinned=body.pinned,
            archived=body.archived,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return _session_to_detail(updated)


# ============ 4. DELETE /v1/chat/sessions/{thread_id} ============
@router.delete("/v1/chat/sessions/{thread_id}", response_model=DeleteResult)
@limiter.limit("10/minute")
async def delete_session(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
):
    """删 3 表 + 删目录。幂等（再删返 deleted=false, message_count=0）。"""
    try:
        msg_count = await svc.adelete_session(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return DeleteResult(
        deleted=msg_count > 0,
        thread_id=thread_id,
        message_count=msg_count,
    )


# ============ 4.5 DELETE /v1/chat/sessions/{thread_id}/messages ============
@router.delete(
    "/v1/chat/sessions/{thread_id}/messages",
    response_model=DeleteMessagesResponse,
)
@limiter.limit("30/minute")
async def delete_messages(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
    body: DeleteMessagesRequest,
):
    """多选删除消息（MySQL + keywords 事务删 + jsonl/manifest 同步重写）。

    幂等：不存在 / 非本人会话的 id 静默跳过，返实际删除数（与 DELETE session 同语义）。
    jsonl / manifest 维护失败仅 WARN 降级，不影响 MySQL 主路径结果。
    """
    try:
        n = await svc.adelete_messages(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            message_ids=body.message_ids,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return DeleteMessagesResponse(deleted=n)


# ============ 5. GET /v1/chat/sessions/{thread_id}/messages ============
@router.get(
    "/v1/chat/sessions/{thread_id}/messages",
)
@limiter.limit("30/minute")
async def list_messages(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
    page_size: int = Query(50, ge=1, le=200),
    before: str | None = Query(None, description="cursor（next_cursor 透传回；首次拉取不传）"),
):
    """单会话消息列表（统一 cursor 分页）。

    - 首次拉取：不传 before，返最近 page_size 条（ASC 排序，最早在前）
    - 上拉加载更早：透传上一页的 next_cursor 到 before
    - 响应始终是 MessageCursorPage（含 has_more / next_cursor）

    跨租户返空（与 list 一致）。
    """
    try:
        result = await svc.alist_messages_cursor(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            cursor=before,
            page_size=page_size,
        )
    except HistoryError as e:
        raise _to_http(e) from e
    from app.chat.history.schemas import MessageCursorPage, MessageItem
    return MessageCursorPage(
        items=[MessageItem(**it) for it in result["items"]],
        has_more=result["has_more"],
        next_cursor=result["next_cursor"],
    )


# ============ 6. POST /v1/chat/sessions/{thread_id}/export ============
@router.post("/v1/chat/sessions/{thread_id}/export")
@limiter.limit("10/minute")
async def export_session(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
    body: ExportReq,
):
    """单会话导出（md/json），从 MySQL 读不依赖 Redis checkpoint。

    跨租户 → 404。
    """
    try:
        filename, content = await svc.aexport_session(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            format=body.format,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    media_type = (
        "text/markdown; charset=utf-8" if body.format == "md"
        else "application/json; charset=utf-8"
    )
    return Response(
        content=content if isinstance(content, bytes) else content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============ 7. POST /v1/chat/messages/search ============
@router.post("/v1/chat/messages/search", response_model=SearchResultPage)
@limiter.limit("30/minute")
async def search_messages(
    request: Request,
    ctx: CurrentUser,
    body: SearchReq,
):
    """跨会话全文检索（消息级 snippet + <mark> 高亮）。"""
    try:
        result = await svc.asearch_messages(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            keyword=body.keyword,
            thread_id=body.thread_id,
            page=body.page,
            page_size=body.page_size,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return result


# ============ Phase 2: 资产 endpoint ============
def _asset_url(thread_id: str, asset_id: str) -> str:
    """构造下载 URL（前端用相对路径，反代 + 后端拼完整 URL）。"""
    return (
        f"/v1/chat/sessions/{thread_id}/assets/{asset_id}"
    )


# ============ 8. POST /v1/chat/sessions/{thread_id}/assets ============
@router.post(
    "/v1/chat/sessions/{thread_id}/assets",
    response_model=AssetUploadResponse,
    status_code=201,
)
@limiter.limit(
    f"{settings.rate_limit_asset_upload_per_min}/minute",
    key_func=user_or_ip_key_func,
)
async def upload_asset(
    request: Request,
    thread_id: str,
    ctx: CurrentUser,
    file: UploadFile = File(...),
    x_asset_sha: str | None = Header(None, alias="X-Asset-Sha256"),
):
    """上传图片资产（含 EXIF 剥离 + sha 去重 + 缩略图同步生成）。

    限制：
    - 单文件 ≤ settings.chat_asset_max_size_bytes（10MB 默认）
    - mime ∈ settings.chat_asset_allowed_mimes
    - 用户配额 ≤ settings.chat_asset_user_quota_bytes（500MB 默认）

    响应 201 + AssetUploadResponse；同 sha 命中 → dedup_hit=true + 200 等价（仍 201）。
    """
    # 读全部内容到内存（10MB 上限，可接受；流式分片暂不实现）
    raw = await file.read()
    if len(raw) > settings.chat_asset_max_size_bytes:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "file_too_large",
                "max_bytes": settings.chat_asset_max_size_bytes,
                "actual_bytes": len(raw),
            },
        )
    declared_mime = (file.content_type or "application/octet-stream").lower()

    try:
        result = await assets_service.aupload_asset(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            content=raw,
            declared_mime=declared_mime,
            client_sha=x_asset_sha,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return AssetUploadResponse(
        asset_id=result.asset_id,
        sha256=result.sha256,
        mime=result.mime,
        size=result.size_bytes,
        width=result.width,
        height=result.height,
        duration_ms=result.duration_ms,
        thumb_small_url=_asset_url(thread_id, result.thumb_small_id)
        if result.thumb_small_id else None,
        thumb_large_url=_asset_url(thread_id, result.thumb_large_id)
        if result.thumb_large_id else None,
        dedup_hit=result.dedup_hit,
    )


# ============ 9. GET /v1/chat/sessions/{thread_id}/assets/{asset_id} ============
@router.get("/v1/chat/sessions/{thread_id}/assets/{asset_id}")
@limiter.limit(
    f"{settings.rate_limit_asset_download_per_min}/minute",
    key_func=user_or_ip_key_func,
)
async def download_asset(
    request: Request,
    thread_id: str,
    asset_id: str,
    ctx: CurrentUser,
    range_header: str | None = Header(None, alias="Range"),
    if_none_match: str | None = Header(None, alias="If-None-Match"),
):
    """下载资产（含 Range / ETag 304 / Cache-Control 长缓存）。

    跨租户/不存在 → 404（不泄露存在性）。
    Range 非法 → 416 Range Not Satisfiable。
    """
    try:
        content = await assets_service.aget_asset(
            enterprise_id=ctx.tenant_id,
            asset_id=asset_id,
            range_header=range_header,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    # ETag = sha256[:16]；If-None-Match 命中 → 304
    etag = f'"{content.etag}"'
    if if_none_match and if_none_match.strip() == etag:
        return Response(status_code=304, headers={"ETag": etag})

    headers = {
        "Content-Type": content.mime,
        "ETag": etag,
        # 资产不可变（同 id 永不变）→ 长缓存
        "Cache-Control": "private, max-age=31536000, immutable",
        "Accept-Ranges": "bytes",
    }

    if content.range_info is not None:
        ri = content.range_info
        headers["Content-Range"] = f"bytes {ri.start}-{ri.end}/{ri.total}"
        return Response(
            content=content.data,
            status_code=206,
            headers=headers,
            media_type=content.mime,
        )

    return Response(
        content=content.data,
        status_code=200,
        headers=headers,
        media_type=content.mime,
    )


# ============ 10. DELETE /v1/chat/sessions/{thread_id}/assets/{asset_id} ============
@router.delete(
    "/v1/chat/sessions/{thread_id}/assets/{asset_id}",
    response_model=AssetDeleteResult,
)
@limiter.limit(
    f"{settings.rate_limit_asset_delete_per_min}/minute",
    key_func=user_or_ip_key_func,
)
async def delete_asset(
    request: Request,
    thread_id: str,
    asset_id: str,
    ctx: CurrentUser,
):
    """删资产（owner 校验 + ref_count-1，0 才真删）。

    跨租户/不存在 → 404（不泄露存在性）。
    owner 不符 → 同 404。
    """
    try:
        new_ref = await assets_service.adelete_asset(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            asset_id=asset_id,
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return AssetDeleteResult(
        deleted=(new_ref == 0),
        asset_id=asset_id,
        ref_count=new_ref,
    )


# ============ 11. POST /v1/chat/sessions/import（一次性迁移用）============
@router.post(
    "/v1/chat/sessions/import",
    response_model=ImportResult,
    status_code=200,
)
@limiter.limit("1/minute", key_func=user_or_ip_key_func)
async def import_session(
    request: Request,
    ctx: CurrentUser,
    body: ImportReq,
):
    """一次性导入：前端 localStorage → 后端 MySQL + 文件。

    使用场景：用户首次登录新版前端时，把旧 localStorage 数据迁移到后端。
    限流 1/min/user（迁移是一次性，防误用为批量写入接口）。
    """
    try:
        result = await svc.aimport_session(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=body.thread_id,
            title=body.title,
            messages=[m.model_dump() for m in body.messages],
        )
    except HistoryError as e:
        raise _to_http(e) from e

    return ImportResult(**result)
