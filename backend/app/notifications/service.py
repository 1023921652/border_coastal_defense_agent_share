"""通知业务编排（广播 + TTL GC）。

核心 API：
- abroadcast：DB INSERT + Redis PUBLISH（fire-and-forget 语义）
    DB 失败仅 WARN（不影响主业务）
    Redis 失败仅 WARN（DB 已落地，前端 refresh 可见）
- agc_archive / agc_purge：双阶段 GC（read→archived 7d，archived→purge 30d）

广播通道命名：notify:{enterprise_id}:{user_id}
- 单用户单通道，避免全局广播浪费（其他用户的 SSE 不会收到）
- decode_responses=True 让 publish/subscribe 都用 str

注意：Redis pubsub 不在 AOF 持久化范围内，消息可能丢失；
DB 是 source of truth，前端 SSE 重连后用 REST refresh 拉取最近消息补漏。
"""
from __future__ import annotations

import logging
from datetime import timedelta

from app.notifications import repository as repo
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate, NotificationOut
from app.core.config import settings
from app.core.time import now_bj_naive
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)


def _channel(eid: int, uid: int) -> str:
    """广播通道名（按用户维度隔离）。"""
    return f"notify:{eid}:{uid}"


async def abroadcast(
    *,
    eid: int,
    uid: int,
    payload: NotificationCreate,
) -> Notification | None:
    """广播通知：DB INSERT + Redis PUBLISH。

    fire-and-forget 语义：
    - DB 失败：catch + WARN + return None（业务无感）
    - Redis 失败：catch + WARN（DB 已落地，前端 refresh 可见）

    返回 ORM 对象（DB 失败时返 None，caller 按需处理）。
    """
    if eid <= 0 or uid <= 0:
        logger.warning(
            "[notifications] abroadcast skip: invalid eid=%s uid=%s code=%s",
            eid, uid, payload.code,
        )
        return None

    # 1) DB INSERT
    try:
        notif = await repo.acreate(enterprise_id=eid, user_id=uid, payload=payload)
    except Exception:
        logger.exception(
            "[notifications] DB insert failed eid=%s uid=%s code=%s trace=%s",
            eid, uid, payload.code, payload.trace_id,
        )
        return None

    # 2) Redis PUBLISH（DB 已落地，失败不影响数据）
    try:
        # 将 ORM 对象先转换为 Pydantic 模型，再序列化为 JSON 字符串。
        out_json = NotificationOut.model_validate(notif).model_dump_json()
        await str_redis_client.publish(_channel(eid, uid), out_json)
    except Exception:
        logger.warning(
            "[notifications] Redis publish failed id=%s code=%s (will be picked up on refresh)",
            notif.id, payload.code, exc_info=True,
        )

    return notif


async def amark_displayed(
    *,
    eid: int,
    uid: int,
    ids: list[int],
) -> int:
    """批量上报「已弹出」（前端 toast 展示后调用）。

    去重保序 + 过滤非法 id；幂等（重报返 0）。SQL 异常抛原样由路由翻 500。
    """
    unique_ids = [i for i in dict.fromkeys(ids) if isinstance(i, int) and i > 0]
    if not unique_ids:
        return 0
    return await repo.amark_displayed(
        enterprise_id=eid, user_id=uid, ids=unique_ids,
    )


async def alist_pending_popups(
    *,
    eid: int,
    uid: int,
    limit: int = 5,
    include_severe_undismissed: bool = False,
) -> list[Notification]:
    """待弹出集合：displayed_at IS NULL（+可选 SEVERE 未人工处理）。

    limit clamp [1, 20]——catch-up 弹出防 toast 轰炸（积压更多时只弹最近几条，
    其余靠消息中心徽章）。SQL 异常抛原样由路由翻 500。
    """
    limit = max(1, min(int(limit), 20))
    return await repo.alist_pending_popups(
        enterprise_id=eid, user_id=uid,
        limit=limit, include_severe_undismissed=include_severe_undismissed,
    )


async def agc_archive() -> int:
    """GC 软删除阶段：read + 7d + 非critical → archived。

    每次跑 aarchive_expired，按 settings.notif_gc_batch_size 分批。
    """
    cutoff = now_bj_naive() - timedelta(days=settings.notif_archive_after_days)
    return await repo.aarchive_expired(
        cutoff=cutoff,
        exclude_severity=["critical"],
        batch_size=settings.notif_gc_batch_size,
    )


async def agc_purge() -> int:
    """GC 物理删除阶段：archived + 30d → DELETE。"""
    cutoff = now_bj_naive() - timedelta(days=settings.notif_purge_after_days)
    return await repo.apurge_archived(
        cutoff=cutoff,
        batch_size=settings.notif_gc_batch_size,
    )
