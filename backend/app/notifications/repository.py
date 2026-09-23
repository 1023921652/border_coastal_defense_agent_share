"""通知 async SQL DAO（无业务逻辑）。

风格参照 app/chat/history/repository.py：接收 eid + uid 而非 ctx，
SQL 错误抛原异常由 caller 决策（service 层 WARN / route 层 HTTP 翻译）。

所有 WHERE 必带 (enterprise_id, user_id) 双重过滤（RBAC + 防跨租户）。

关键函数：
- acreate：INSERT 单条
- alist：游标分页（before_id），按 id DESC 排序
- aget_for_user：单条查询（带租户隔离 WHERE）
- amark_read / amark_all_read：状态转换 unread → read
- acount_unread：徽章用
- aarchive_expired：GC 软删除（status=read + N天 + 非critical → archived）
- apurge_archived：GC 物理删除（status=archived + N天 → DELETE）
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)


async def acreate(
    *,
    enterprise_id: int,
    user_id: int,
    payload: NotificationCreate,
) -> Notification:
    """INSERT 单条通知。落库即视为推送就绪，写 pushed_at。

    返回完整 ORM 对象（含自增 id 与默认值）。
    """
    row = Notification(
        enterprise_id=enterprise_id,
        user_id=user_id,
        category=payload.category,
        severity=payload.severity,
        code=payload.code,
        title=payload.title,
        body=payload.body,
        related_type=payload.related_type,
        related_id=payload.related_id,
        trace_id=payload.trace_id,
        payload_json=json.dumps(payload.payload, ensure_ascii=False) if payload.payload else None,
        status="unread",
        pushed_at=now_bj_naive(),
    )
    async with async_session_factory() as s:
        async with s.begin():
            s.add(row)
            await s.flush()  # 触发服务端默认值（id / created_at）
            await s.refresh(row)
    return row


async def alist(
    *,
    enterprise_id: int,
    user_id: int,
    status: Optional[list[str]] = None,
    category: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = 50,
    before_id: Optional[int] = None,
    since_id: Optional[int] = None,
) -> list[Notification]:
    """游标分页查询：按 id DESC（新→旧）。

    - status：默认 ['unread', 'read']（不返 archived）
    - before_id：向后翻页游标，取上一页最后一条 id（id < before_id）
    - since_id：向前增量游标，取最新已收 id（id > since_id）；与 before_id 互斥但允许同时传（理论上无业务场景）
    - limit：上限受 caller 控制（routes 层 +1 判断 has_more）
    - category 语义（运维隔离）：传值 → 等值查询（'ops' 专查运维列表）；
      不传 → 默认排除 ops（用户消息三 tab / 徽章 / toast 判定均不混入运维）
    """
    if status is None:
        status = ["unread", "read"]

    conds = [
        Notification.enterprise_id == enterprise_id,
        Notification.user_id == user_id,
        Notification.status.in_(status),
    ]
    if category is not None:
        conds.append(Notification.category == category)
    else:
        conds.append(Notification.category != "ops")
    if severity is not None:
        conds.append(Notification.severity == severity)
    if before_id is not None:
        conds.append(Notification.id < before_id)
    if since_id is not None:
        conds.append(Notification.id > since_id)

    stmt = (
        select(Notification)
        .where(and_(*conds))
        .order_by(Notification.id.desc())
        .limit(limit)
    )
    async with async_session_factory() as s:
        result = await s.execute(stmt)
        return list(result.scalars().all())


async def aget_for_user(
    *,
    enterprise_id: int,
    user_id: int,
    notif_id: int,
) -> Optional[Notification]:
    """单条查询（带租户隔离 WHERE）。不存在 / 越权均返 None。"""
    stmt = select(Notification).where(
        and_(
            Notification.id == notif_id,
            Notification.enterprise_id == enterprise_id,
            Notification.user_id == user_id,
        ),
    )
    async with async_session_factory() as s:
        result = await s.execute(stmt)
        return result.scalars().first()


async def amark_read(
    *,
    enterprise_id: int,
    user_id: int,
    notif_id: int,
) -> bool:
    """UPDATE status='read', read_at=now() WHERE status='unread'。

    返回是否命中（False 表示已读 / 不存在 / 越权）。
    """
    stmt = (
        update(Notification)
        .where(
            and_(
                Notification.id == notif_id,
                Notification.enterprise_id == enterprise_id,
                Notification.user_id == user_id,
                Notification.status == "unread",
            ),
        )
        .values(status="read", read_at=now_bj_naive())
    )
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            return result.rowcount > 0


async def amark_all_read(
    *,
    enterprise_id: int,
    user_id: int,
) -> int:
    """批量 UPDATE unread → read。返回受影响行数。"""
    stmt = (
        update(Notification)
        .where(
            and_(
                Notification.enterprise_id == enterprise_id,
                Notification.user_id == user_id,
                Notification.status == "unread",
            ),
        )
        .values(status="read", read_at=now_bj_naive())
    )
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            return result.rowcount or 0


async def amark_all_read_filtered(
    *,
    enterprise_id: int,
    user_id: int,
    severities: list[str],
) -> int:
    """批量 UPDATE 指定 severity 的 unread → read。

    用于「全部已读」按钮：仅 info/success 生效，严重消息（warning/error/critical）
    不被批量清除，必须用户手动 DELETE。返回受影响行数。
    """
    if not severities:
        return 0
    stmt = (
        update(Notification)
        .where(
            and_(
                Notification.enterprise_id == enterprise_id,
                Notification.user_id == user_id,
                Notification.status == "unread",
                Notification.severity.in_(severities),
            ),
        )
        .values(status="read", read_at=now_bj_naive())
    )
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            return result.rowcount or 0


async def amark_displayed(
    *,
    enterprise_id: int,
    user_id: int,
    ids: list[int],
) -> int:
    """批量标记「已弹出」：UPDATE displayed_at=now() WHERE displayed_at IS NULL。

    幂等（重报返 0）；跨租户/越权 id 自动不命中。返回本次实际标记数。
    """
    if not ids:
        return 0
    stmt = (
        update(Notification)
        .where(
            and_(
                Notification.enterprise_id == enterprise_id,
                Notification.user_id == user_id,
                Notification.id.in_(ids),
                Notification.displayed_at.is_(None),
            ),
        )
        .values(displayed_at=now_bj_naive())
    )
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            return result.rowcount or 0


async def alist_pending_popups(
    *,
    enterprise_id: int,
    user_id: int,
    limit: int = 5,
    include_severe_undismissed: bool = False,
) -> list[Notification]:
    """待弹出集合（前端 toast 判定真相源），按 id DESC 取最近 limit 条。

    基础条件：displayed_at IS NULL（从未弹出过的）。
    include_severe_undismissed=True 时追加：severity IN (warning/error/critical)
    AND status='unread'（弹过但人工未关闭 → 登录 catch-up 重新弹出）；
    人工已处理（read）或已归档的不再弹。
    排除 ops：运维消息永不进 toast 判定 + 登录 catch-up 不重弹（防污染用户消息）。
    """
    conds = [
        Notification.enterprise_id == enterprise_id,
        Notification.user_id == user_id,
        Notification.status.in_(["unread", "read"]),
        Notification.displayed_at.is_(None),
        Notification.category != "ops",
    ]
    if include_severe_undismissed:
        # 只放宽 displayed_at 条件（原 conds[3] 位置）；category != 'ops'
        # 恒在最后不被波及——运维消息两种弹出模式都进不来
        conds[3] = or_(
            Notification.displayed_at.is_(None),
            and_(
                Notification.severity.in_(["warning", "error", "critical"]),
                Notification.status == "unread",
            ),
        )
    stmt = (
        select(Notification)
        .where(and_(*conds))
        .order_by(Notification.id.desc())
        .limit(limit)
    )
    async with async_session_factory() as s:
        result = await s.execute(stmt)
        return list(result.scalars().all())


async def adelete_one(
    *,
    enterprise_id: int,
    user_id: int,
    notif_id: int,
) -> bool:
    """硬删除单条通知（租户 + 用户隔离）；返回是否命中。

    用于严重消息的手动清除（前端 X 按钮）。跨租户/越权返回 False（不泄露存在性）。
    """
    stmt = delete(Notification).where(
        and_(
            Notification.id == notif_id,
            Notification.enterprise_id == enterprise_id,
            Notification.user_id == user_id,
        ),
    )
    async with async_session_factory() as s:
        async with s.begin():
            result = await s.execute(stmt)
            return result.rowcount > 0


async def acount_unread(
    *,
    enterprise_id: int,
    user_id: int,
) -> int:
    """徽章用：未读计数（排除 ops——运维消息不计入用户铃铛角标）。"""
    stmt = (
        select(func.count(Notification.id))
        .where(
            and_(
                Notification.enterprise_id == enterprise_id,
                Notification.user_id == user_id,
                Notification.status == "unread",
                Notification.category != "ops",
            ),
        )
    )
    async with async_session_factory() as s:
        result = await s.execute(stmt)
        return int(result.scalar() or 0)


async def aarchive_expired(
    *,
    cutoff: datetime,
    exclude_severity: Optional[list[str]] = None,
    batch_size: int = 500,
    max_batches: int = 20,
) -> int:
    """GC 软删除：status='read' AND created_at < cutoff → status='archived'。

    - exclude_severity：排除严重等级（如 ['critical']，未读 critical 不归档）
    - 分批处理避免锁表：每批 batch_size 行 + 独立事务
    - max_batches 防极端场景死循环

    返回归档总条数。
    """
    if exclude_severity is None:
        exclude_severity = []

    archived_total = 0
    for _ in range(max_batches):
        # 子查询取一批 id（按 id ASC 保证进度推进）
        subq = (
            select(Notification.id)
            .where(
                and_(
                    Notification.status == "read",
                    Notification.created_at < cutoff,
                    *(
                        [Notification.severity.notin_(exclude_severity)]
                        if exclude_severity
                        else []
                    ),
                ),
            )
            .order_by(Notification.id.asc())
            .limit(batch_size)
        )
        async with async_session_factory() as s:
            async with s.begin():
                ids_result = await s.execute(subq)
                ids = [row[0] for row in ids_result.all()]
                if not ids:
                    break
                upd = (
                    update(Notification)
                    .where(Notification.id.in_(ids))
                    .values(status="archived", archived_at=now_bj_naive())
                )
                result = await s.execute(upd)
                archived_total += result.rowcount or 0
        if len(ids) < batch_size:
            break
    return archived_total


async def apurge_archived(
    *,
    cutoff: datetime,
    batch_size: int = 500,
    max_batches: int = 20,
) -> int:
    """GC 物理删除：status='archived' AND archived_at < cutoff → DELETE。

    与 aarchive_expired 配合实现双阶段清理（read→archived 7d，archived→DELETE 30d）。
    """
    purged_total = 0
    for _ in range(max_batches):
        subq = (
            select(Notification.id)
            .where(
                and_(
                    Notification.status == "archived",
                    Notification.archived_at < cutoff,
                ),
            )
            .order_by(Notification.id.asc())
            .limit(batch_size)
        )
        async with async_session_factory() as s:
            async with s.begin():
                ids_result = await s.execute(subq)
                ids = [row[0] for row in ids_result.all()]
                if not ids:
                    break
                dele = delete(Notification).where(Notification.id.in_(ids))
                result = await s.execute(dele)
                purged_total += result.rowcount or 0
        if len(ids) < batch_size:
            break
    return purged_total
