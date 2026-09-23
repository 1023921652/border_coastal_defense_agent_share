"""通知系统 REST 路由（API 入口层）。

风格参照 app/api/v1/auth.py：业务逻辑在 app/notifications/，
本文件仅做 HTTP 翻译层（异常 → status code，DTO ↔ service 调用）。

9 个 endpoint（prefix=/v1/notifications）：
- GET    ""                 列表（游标分页）
- GET    /unread-count      未读计数（徽章用，轻量）
- POST   /read-all          批量已读（仅 info/success）
- POST   ""                 客户端发起通知
- DELETE /{notif_id}        单条硬删除
- POST   /{notif_id}/read   单条已读
- GET    /pending-popups    待弹出集合（displayed_at 真相源，toast 防重弹）
- POST   /displayed         批量上报「已弹出」（displayed_at 落库）
- GET    /stream            SSE 实时推送

SSE 设计：
- 频道：notify:{eid}:{uid}（service.abroadcast 发布）
- hello 事件：连接建立时发，让前端确认连通并触发 refresh
- 心跳：15s 发 : ping 注释，防反代超时（< 60s nginx default）
- 限流：单用户最多 1 条并发 SSE（Redis SET NX，防多 tab DoS）
- 客户端断开探测：request.is_disconnected() 释放订阅

异常翻译：
- NotificationNotFound → 404
- NotificationValidationError → 422
- NotificationForbidden → 403
- NotificationError → 500
"""
from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from app.auth.deps import CurrentUser
from app.notifications import repository as repo, service as svc
from app.notifications.exceptions import (
    NotificationError,
    NotificationNotFound,
    NotificationValidationError,
)
from app.notifications.schemas import (
    DisplayedMarkRequest,
    DisplayedMarkResult,
    MarkAllReadResult,
    NotificationClientCreate,
    NotificationDeleteResult,
    NotificationCreate,
    NotificationListResponse,
    NotificationOut,
    PendingPopupsResponse,
)
from app.core.config import settings
from app.core.rate_limit import limiter
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/notifications", tags=["notifications"])


# ============ 异常 → HTTP ============
def _to_http(exc: NotificationError) -> HTTPException:
    if isinstance(exc, NotificationNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, NotificationValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


# ============ 1. GET /v1/notifications ============
@router.get("", response_model=NotificationListResponse)
@limiter.limit("60/minute")
async def list_notifications(
    request: Request,
    ctx: CurrentUser,
    only_unread: bool = Query(False),
    category: str | None = Query(
        None, pattern="^(auth|workspace|chat|document|system|ops)$",
    ),
    severity: str | None = Query(
        None, pattern="^(info|success|warning|error|critical)$",
    ),
    limit: int = Query(50, ge=1, le=200),
    before_id: int | None = Query(None, ge=1),
    since_id: int | None = Query(None, ge=0),
):
    """列表（游标分页）。

    - before_id：向后翻页（加载更多历史），id < before_id
    - since_id：向前增量（周期补漏），id > since_id；与 before_id 不共存
    """
    status_filter = ["unread"] if only_unread else ["unread", "read"]
    try:
        rows = await repo.alist(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            status=status_filter,
            category=category,
            severity=severity,
            limit=limit + 1,  # 多取 1 判断 has_more
            before_id=before_id,
            since_id=since_id,
        )
    except NotificationError as e:
        raise _to_http(e) from e

    has_more = len(rows) > limit
    rows = rows[:limit]
    return NotificationListResponse(
        # 直接从 ORM 对象（如 SQLAlchemy 模型）创建 Pydantic 实例
        items=[NotificationOut.model_validate(r) for r in rows],
        has_more=has_more,
        next_before_id=rows[-1].id if has_more and rows else None,
    )


# ============ 2. GET /v1/notifications/unread-count ============
@router.get("/unread-count")
@limiter.limit("120/minute")
async def get_unread_count(
    request: Request,
    ctx: CurrentUser,
):
    """徽章用：未读计数（轻量）。"""
    n = await repo.acount_unread(
        enterprise_id=ctx.tenant_id,
        user_id=ctx.user_id,
    )
    return {"unread": n}


# ============ 3. POST /v1/notifications/read-all ============
@router.post("/read-all", response_model=MarkAllReadResult)
@limiter.limit("10/minute")
async def mark_all_read(
    request: Request,
    ctx: CurrentUser,
):
    """批量已读：**仅 info/success 生效**。

    严重消息（warning/error/critical）不被批量清除，必须用户手动 DELETE。
    设计目的：防误关重要告警 / 错误，确保审计完整性。
    """
    n = await repo.amark_all_read_filtered(
        enterprise_id=ctx.tenant_id,
        user_id=ctx.user_id,
        severities=["info", "success"],
    )
    return MarkAllReadResult(updated=n)


# ============ 3b. POST /v1/notifications (客户端发起通知) ============
@router.post("", response_model=NotificationOut, status_code=201)
@limiter.limit(f"{settings.rate_limit_notif_create_per_min}/minute")
async def create_notification(
    request: Request,
    body: NotificationClientCreate,
    ctx: CurrentUser,
):
    """客户端发起一个通知（当前 user 给自己广播）。

    - eid/uid 由 ctx 注入，client 无法伪造（`extra="forbid"`）
    - 所有 severity 全部落 MySQL；service.abroadcast → INSERT + Redis PUBLISH → SSE 回推
    - 限流：rate_limit_notif_create_per_min（默认 60/min）
    """
    try:
        n = await svc.abroadcast(
            eid=ctx.tenant_id,
            uid=ctx.user_id,
            payload=NotificationCreate(**body.model_dump()),
        )
    except NotificationValidationError as e:
        raise _to_http(e) from e
    if n is None:
        # service.abroadcast 内部失败（DB INSERT 异常已 WARN 不抛，返 None）
        raise HTTPException(status_code=500, detail="broadcast failed")
    return NotificationOut.model_validate(n)


# ============ 3c. DELETE /v1/notifications/{notif_id} (单条硬删除) ============
@router.delete("/{notif_id}", response_model=NotificationDeleteResult)
@limiter.limit("60/minute")
async def delete_notification(
    request: Request,
    notif_id: int,
    ctx: CurrentUser,
):
    """单条硬删除（严重消息的唯一清除途径）。

    - 跨租户/不存在 → 404（不泄露存在性）
    - 行级用户隔离：WHERE enterprise_id + user_id 双重过滤
    """
    ok = await repo.adelete_one(
        enterprise_id=ctx.tenant_id,
        user_id=ctx.user_id,
        notif_id=notif_id,
    )
    if not ok:
        raise _to_http(NotificationNotFound(f"notification {notif_id} not found"))
    return NotificationDeleteResult(deleted=True, id=notif_id)


# ============ 4. POST /v1/notifications/{notif_id}/read ============
@router.post("/{notif_id}/read", status_code=204)
@limiter.limit("60/minute")
async def mark_read(
    request: Request,
    notif_id: int,
    ctx: CurrentUser,
):
    """单条已读。跨租户/不存在 → 404（不泄露存在性）。"""
    ok = await repo.amark_read(
        enterprise_id=ctx.tenant_id,
        user_id=ctx.user_id,
        notif_id=notif_id,
    )
    if not ok:
        # 区分「不存在」与「已读」：已读也返 204（幂等）
        exists = await repo.aget_for_user(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            notif_id=notif_id,
        )
        if not exists:
            raise _to_http(NotificationNotFound(f"notification {notif_id} not found"))
        # 已读 / archived，幂等返 204
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ============ 4b. GET /v1/notifications/pending-popups (待弹出集合) ============
@router.get("/pending-popups", response_model=PendingPopupsResponse)
@limiter.limit("60/minute")
async def get_pending_popups(
    request: Request,
    ctx: CurrentUser,
    include_severe_undismissed: bool = Query(
        False,
        description="追加 SEVERE（warning/error/critical）弹过但未人工处理（unread）的",
    ),
    limit: int = Query(5, ge=1, le=20),
):
    """待弹出集合（前端 toast 判定真相源，displayed_at IS NULL）。

    - include_severe_undismissed=false：仅从未弹过的（在线增量 / 60s 补漏用）
    - include_severe_undismissed=true：追加 SEVERE 未人工处理（登录 catch-up 用；
      弹过但 status 仍 unread → 重弹；人工关闭即 markRead → status=read → 不再弹）
    - limit 上限 20：防积压场景 toast 轰炸（service 层二次 clamp）
    """
    rows = await svc.alist_pending_popups(
        eid=ctx.tenant_id,
        uid=ctx.user_id,
        limit=limit,
        include_severe_undismissed=include_severe_undismissed,
    )
    return PendingPopupsResponse(
        items=[NotificationOut.model_validate(r) for r in rows],
    )


# ============ 4c. POST /v1/notifications/displayed (批量上报已弹出) ============
@router.post("/displayed", response_model=DisplayedMarkResult)
@limiter.limit("60/minute")
async def mark_displayed(
    request: Request,
    body: DisplayedMarkRequest,
    ctx: CurrentUser,
):
    """批量上报「已弹出」（前端 toast 展示后调用，displayed_at 落库）。

    - UPDATE displayed_at=now() WHERE displayed_at IS NULL（幂等，重报返 0）
    - 跨租户/越权 id 自动不命中（WHERE eid+uid 双重过滤）
    - 单次上限 200 条（schema min_length / max_length）
    """
    marked = await svc.amark_displayed(
        eid=ctx.tenant_id,
        uid=ctx.user_id,
        ids=body.ids,
    )
    return DisplayedMarkResult(marked=marked)


# ============ 5. GET /v1/notifications/stream (SSE) ============
@router.get("/stream")
@limiter.limit("10/minute")
async def stream_notifications(
    request: Request,
    ctx: CurrentUser,
):
    """SSE 实时推送。

    协议：
    - event: hello / notification
    - 心跳：15s 发 ': ping' 注释
    - 关闭：客户端 abort / 服务端检测 is_disconnected

    限流：
    - 单用户最多 1 条并发 SSE（Redis SET NX，10min TTL，防多 tab DoS）
    """
    eid, uid = ctx.tenant_id, ctx.user_id
    channel = f"notify:{eid}:{uid}"
    sem_key = f"notif:sse_sem:{eid}:{uid}"

    # 并发限流：SET NX，TTL 10min（防僵死占用）
    try:
        acquired = await str_redis_client.set(sem_key, "1", ex=600, nx=True)
    except Exception as redis_err:
        # 运维通知：Redis 不可达导致 SSE 无法建连（通知后 re-raise 保持原 500 语义）
        from app.notifications.ops_alert import areport_service_error

        await areport_service_error(
            "redis", "sse_subscribe", redis_err, eid=eid, uid=uid,
        )
        raise
    if not acquired:
        raise HTTPException(status_code=429, detail="too many concurrent SSE connections")

    async def event_gen():
        pubsub = str_redis_client.pubsub()
        try:
            await pubsub.subscribe(channel)
            last_heartbeat = time.monotonic()
            # hello：让前端确认连通 + 触发 refresh
            yield 'event: hello\ndata: {"ok":true}\n\n'

            while True:
                # 客户端断开探测（避免僵尸订阅）
                if await request.is_disconnected():
                    logger.info(
                        "[notifications] SSE client disconnected eid=%s uid=%s",
                        eid, uid,
                    )
                    break

                # 短超时轮询 pubsub，让出控制权响应取消信号
                try:
                    # ignore_subscribe_messages=True 的作用是过滤掉 Redis 发布/订阅（Pub/Sub）内部的控制消息
                    msg = await asyncio.wait_for(
                        pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0),
                        timeout=2.0,
                    )
                except asyncio.TimeoutError:
                    msg = None

                now_ts = time.monotonic()
                if msg and msg.get("type") == "message":
                    payload = msg["data"]
                    if isinstance(payload, bytes):
                        payload = payload.decode("utf-8", errors="replace")
                    yield f"event: notification\ndata: {payload}\n\n"
                    last_heartbeat = now_ts
                elif now_ts - last_heartbeat >= 15.0:
                    # 心跳：防反代超时（nginx default 60s）
                    yield ": ping\n\n"
                    last_heartbeat = now_ts
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()
            except Exception:
                logger.debug("[notifications] pubsub close error", exc_info=True)
            try:
                await str_redis_client.delete(sem_key)
            except Exception:
                logger.debug("[notifications] sem release error", exc_info=True)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # nginx 不缓冲
            "Connection": "keep-alive",
            "Content-Encoding": "identity",
        },
    )
