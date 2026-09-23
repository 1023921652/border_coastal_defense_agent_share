"""chat history async SQL DAO（无业务逻辑）。

风格参照 app/agent/tool/_shared/repository.py：接收 eid + uid 而非 ctx，
SQL 错误抛原异常由 caller 决策（service 层 WARN / route 层 HTTP 翻译）。

所有 WHERE 必带 (enterprise_id, user_id) 双重过滤（RBAC + 防跨租户）。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.chat.history.models import ChatAsset, ChatMessage, ChatMessageKeyword
from app.chat.models import ChatSession
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)


# ============ ChatMessage ============
async def ainsert_message(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message_uuid: str,
    role: str,
    content_text: str,
    raw_payload: Optional[dict[str, Any]] = None,
    created_at: Optional[datetime] = None,
) -> int | None:
    """INSERT chat_messages；同 (thread_id, message_uuid) 已存在返 None（幂等）。

    业务 caller 已过滤 SystemMessage（role ∈ user/assistant/tool）。
    """
    payload = {
        "enterprise_id": enterprise_id,
        "user_id": user_id,
        "thread_id": thread_id,
        "message_uuid": message_uuid,
        "role": role,
        "content_text": content_text,
        "raw_payload": raw_payload,
    }
    if created_at is not None:
        payload["created_at"] = created_at

    try:
        async with async_session_factory() as s:
            async with s.begin():
                result = await s.execute(
                    insert(ChatMessage).values(**payload)
                )
                # 返回的是自增的主键值
                return result.inserted_primary_key[0]
    except IntegrityError as e:
        # uq_chat_messages_thread_uuid 冲突 → 幂等跳过
        if "uq_chat_messages_thread_uuid" in str(e.orig):
            logger.debug(
                "message dup skip (thread=%s uuid=%s)", thread_id, message_uuid,
            )
            return None
        raise
    except SQLAlchemyError:
        raise


async def ainsert_keywords(
    *,
    enterprise_id: int,
    message_id: int,
    keywords: list[str],
) -> int:
    """批量 INSERT chat_message_keywords。

    - 同 (message_id, keyword) 重复时跳过（INSERT IGNORE 风格；MySQL 用 UNIQUE
      兜底或在 caller 端去重）。本期无该 UNIQUE 约束，由 caller 去重即可。
    - 返实际写入行数。
    """
    if not keywords or message_id <= 0:
        return 0

    rows = [
        {"enterprise_id": enterprise_id, "message_id": message_id, "keyword": kw}
        for kw in dict.fromkeys(keywords)                    # 保序去重
    ]
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    insert(ChatMessageKeyword), rows
                )
        return len(rows)
    except SQLAlchemyError:
        raise


async def afetch_messages_by_thread(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[ChatMessage], int]:
    """分页拉某会话消息（按 created_at ASC）。

    WHERE 含 (eid, uid, thread_id)：跨租户访问返空（不抛 404，与 list 行为一致）。
    """
    page = max(1, page)
    page_size = max(1, min(200, page_size))

    base_conds = (
        ChatMessage.enterprise_id == enterprise_id,
        ChatMessage.user_id == user_id,
        ChatMessage.thread_id == thread_id,
    )
    try:
        async with async_session_factory() as s:
            total = await s.scalar(
                select(func.count()).select_from(ChatMessage).where(*base_conds)
            )
            stmt = (
                select(ChatMessage)
                .where(*base_conds)
                .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            rows = (await s.execute(stmt)).scalars().all()
            return list(rows), int(total or 0)
    except SQLAlchemyError:
        raise


async def alist_messages_cursor(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    before: Optional[datetime] = None,
    before_id: Optional[int] = None,
    limit: int = 30,
) -> tuple[list[ChatMessage], bool]:
    """cursor 分页：按 created_at DESC + id DESC 拉一页（用于前端懒加载更早消息）。

    - before/before_id：从该 (created_at, id) 之前拉（不含）；首次拉传 None
    - limit：每页大小，外部 caller 已 clamp 到 [1, 100]
    - 返 (rows, has_more)；rows 按 DESC 排，caller 应 reverse 后展示（ASC）
    - 跨租户访问返 ([], False)（与 list_messages 一致）

    next_cursor 由 caller 用 _encode_cursor 编码 rows[-1]。
    """
    base_conds = [
        ChatMessage.enterprise_id == enterprise_id,
        ChatMessage.user_id == user_id,
        ChatMessage.thread_id == thread_id,
        # 前端展示过滤：排除 tool role（agent 工具返回是内部状态，不该展示）
        # assistant.tool_calls 非空的过滤在 service 层 Python 端做（JSON 字段
        # 在 SQL WHERE 里写复杂且 MySQL 版本兼容性差，Python 端够快）
        ChatMessage.role != "tool",
    ]
    if before is not None:
        # (created_at < before) OR (created_at == before AND id < before_id)
        before_id = before_id or 0
        base_conds.append(
            or_(
                ChatMessage.created_at < before,
                and_(
                    ChatMessage.created_at == before,
                    ChatMessage.id < before_id,
                ),
            )
        )
    try:
        async with async_session_factory() as s:
            stmt = (
                select(ChatMessage)
                .where(*base_conds)
                .order_by(
                    ChatMessage.created_at.desc(),
                    ChatMessage.id.desc(),
                )
                .limit(limit + 1)                     # 多拉 1 条判断 has_more
            )
            rows = list((await s.execute(stmt)).scalars().all())
            has_more = len(rows) > limit
            if has_more:
                rows = rows[:limit]
            return rows, has_more
    except SQLAlchemyError:
        raise


async def asearch_messages_by_keyword(
    *,
    enterprise_id: int,
    user_id: int,
    keywords: list[str],
    thread_id: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """跨会话全文检索：JOIN keywords × messages × sessions。

    返回 [(message_id, thread_id, thread_title, role, content_text, created_at), ...]。
    """
    if not keywords:
        return [], 0

    page = max(1, page)
    page_size = max(1, min(100, page_size))

    base_conds = [
        ChatMessageKeyword.enterprise_id == enterprise_id,
        ChatMessage.user_id == user_id,
        ChatMessage.enterprise_id == enterprise_id,
        ChatMessageKeyword.message_id == ChatMessage.id,
        ChatMessage.thread_id == ChatSession.thread_id,
        ChatSession.enterprise_id == enterprise_id,
        ChatMessageKeyword.keyword.in_(keywords),
        # 前端展示过滤：排除 tool role（与 alist_messages_cursor 同语义）。
        # 带 tool_calls 的 assistant 不需在此过滤：其 content_text 为空串 →
        # jieba 无关键词入倒排表 → 自然不可命中
        ChatMessage.role != "tool",
    ]
    if thread_id is not None:
        base_conds.append(ChatMessage.thread_id == thread_id)

    try:
        async with async_session_factory() as s:
            # 用 SELECT DISTINCT 防同消息命中多词重复
            # 先拿全部 message_id 再分页（小数据量场景够用；大数据量可改用 GROUP BY）
            count_stmt = (
                select(func.count(func.distinct(ChatMessage.id)))
                .where(*base_conds)
            )
            total = await s.scalar(count_stmt)

            stmt = (
                select(
                    ChatMessage.id.label("message_id"),
                    ChatMessage.thread_id.label("thread_id"),
                    ChatSession.title.label("thread_title"),
                    ChatMessage.role.label("role"),
                    ChatMessage.content_text.label("content_text"),
                    ChatMessage.created_at.label("created_at"),
                )
                .where(*base_conds)
                .group_by(ChatMessage.id)
                .order_by(ChatMessage.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            rows = (await s.execute(stmt)).mappings().all()
            return [dict(r) for r in rows], int(total or 0)
    except SQLAlchemyError:
        raise


async def afetch_all_session_message_data(
    *,
    enterprise_id: int,
    user_id: int,
    limit_sessions: Optional[int] = None,
) -> dict[str, list[ChatMessage]]:
    """拉该 user 全部会话的消息（批量导出用）。

    返回 {thread_id: [messages...]}。limit_sessions 截断会话数（防超大打包）。
    """
    try:
        async with async_session_factory() as s:
            # 子查询：该 user 的会话列表（按 last_message_at DESC）
            sess_stmt = (
                select(ChatSession.thread_id)
                .where(
                    ChatSession.enterprise_id == enterprise_id,
                    ChatSession.user_id == user_id,
                )
                .order_by(ChatSession.last_message_at.desc())
            )
            if limit_sessions is not None:
                sess_stmt = sess_stmt.limit(limit_sessions)
            session_rows = (await s.execute(sess_stmt)).scalars().all()
            if not session_rows:
                return {}

            thread_ids = list(session_rows)

            # 一次拉全部消息（按 thread + time 排序）
            msg_stmt = (
                select(ChatMessage)
                .where(
                    ChatMessage.enterprise_id == enterprise_id,
                    ChatMessage.user_id == user_id,
                    ChatMessage.thread_id.in_(thread_ids),
                )
                .order_by(
                    ChatMessage.thread_id,
                    ChatMessage.created_at.asc(),
                    ChatMessage.id.asc(),
                )
            )
            msgs = (await s.execute(msg_stmt)).scalars().all()

            result: dict[str, list[ChatMessage]] = {tid: [] for tid in thread_ids}
            for m in msgs:
                result.setdefault(m.thread_id, []).append(m)
            return result
    except SQLAlchemyError:
        raise


# ============ ChatSession（查询/更新/删除）============
async def afetch_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> ChatSession | None:
    """按 (eid, uid, thread_id) 查会话；跨租户/不存在返 None。"""
    try:
        async with async_session_factory() as s:
            stmt = select(ChatSession).where(
                ChatSession.enterprise_id == enterprise_id,
                ChatSession.user_id == user_id,
                ChatSession.thread_id == thread_id,
            )
            return (await s.execute(stmt)).scalar_one_or_none()
    except SQLAlchemyError:
        raise


async def alist_sessions(
    *,
    enterprise_id: int,
    user_id: int,
    keyword: Optional[str] = None,
    pinned_only: bool = False,
    include_archived: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[ChatSession], int]:
    """会话列表（搜索 + 过滤 + 分页）。

    keyword 命中 title / last_user_msg_snippet / last_assistant_msg_snippet / keywords。
    排序：pinned DESC, last_message_at DESC。
    """
    page = max(1, page)
    page_size = max(1, min(100, page_size))

    conds = [
        ChatSession.enterprise_id == enterprise_id,
        ChatSession.user_id == user_id,
    ]
    if pinned_only:
        conds.append(ChatSession.pinned.is_(True))
    if not include_archived:
        conds.append(ChatSession.archived.is_(False))
    if keyword:
        kw = f"%{keyword}%"
        conds.append(
            (ChatSession.title.like(kw))
            | (ChatSession.last_user_msg_snippet.like(kw))
            | (ChatSession.last_assistant_msg_snippet.like(kw))
            | (ChatSession.keywords.like(kw))
        )

    try:
        async with async_session_factory() as s:
            total = await s.scalar(
                select(func.count()).select_from(ChatSession).where(*conds)
            )
            stmt = (
                select(ChatSession)
                .where(*conds)
                .order_by(
                    ChatSession.pinned.desc(),
                    ChatSession.last_message_at.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            rows = (await s.execute(stmt)).scalars().all()
            return list(rows), int(total or 0)
    except SQLAlchemyError:
        raise


async def aupdate_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    fields: dict[str, Any],
) -> ChatSession | None:
    """UPDATE chat_sessions 指定字段；返更新后对象，跨租户/不存在返 None。

    调用方负责 fields 内容（如 title_edited 标记）；本函数纯执行。
    """
    if not fields:
        return None
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = (
                    update(ChatSession)
                    .where(
                        ChatSession.enterprise_id == enterprise_id,
                        ChatSession.user_id == user_id,
                        ChatSession.thread_id == thread_id,
                    )
                    .values(**fields)
                    .execution_options(synchronize_session=False)
                )
                result = await s.execute(stmt)
                if result.rowcount == 0:
                    return None
            # 单独事务重读
            return await afetch_session(
                enterprise_id=enterprise_id,
                user_id=user_id,
                thread_id=thread_id,
            )
    except SQLAlchemyError:
        raise


async def adelete_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> bool:
    """DELETE chat_sessions（仅该表；messages/keywords 由 adelete_session_data 清）。

    返 rowcount > 0；跨租户/不存在返 False（幂等）。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = delete(ChatSession).where(
                    ChatSession.enterprise_id == enterprise_id,
                    ChatSession.user_id == user_id,
                    ChatSession.thread_id == thread_id,
                )
                result = await s.execute(stmt)
                return result.rowcount > 0
    except SQLAlchemyError:
        raise


async def adelete_session_message_data(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> int:
    """DELETE chat_messages + chat_message_keywords WHERE eid,uid,thread_id。

    返删除的 message 数（keywords 同步删除但仅返 message count）。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                # 先查 message ids（keywords 软引用，需手动删）
                msg_ids_stmt = select(ChatMessage.id).where(
                    ChatMessage.enterprise_id == enterprise_id,
                    ChatMessage.user_id == user_id,
                    ChatMessage.thread_id == thread_id,
                )
                msg_ids = [
                    row[0] for row in (await s.execute(msg_ids_stmt)).all()
                ]
                if not msg_ids:
                    return 0
                # 删 keywords
                await s.execute(
                    delete(ChatMessageKeyword).where(
                        ChatMessageKeyword.message_id.in_(msg_ids),
                        ChatMessageKeyword.enterprise_id == enterprise_id,
                    )
                )
                # 删 messages
                await s.execute(
                    delete(ChatMessage).where(
                        ChatMessage.id.in_(msg_ids),
                        ChatMessage.enterprise_id == enterprise_id,
                    )
                )
                return len(msg_ids)
    except SQLAlchemyError:
        raise


# ============ TTL 自动删除（月度过期回收）============
async def alist_expired_messages(
    *,
    enterprise_id: int,
    cutoff: datetime,
    limit: int = 1000,
) -> list[ChatMessage]:
    """拉超龄消息（created_at < cutoff）。

    返完整 ChatMessage 行（含 message_uuid / thread_id / user_id 用于级联）。
    按 created_at ASC 排序（最旧优先），limit 防一次拉太多。
    WHERE 含 enterprise_id 双重过滤防跨租户。
    """
    try:
        async with async_session_factory() as s:
            stmt = (
                select(ChatMessage)
                .where(
                    ChatMessage.enterprise_id == enterprise_id,
                    ChatMessage.created_at < cutoff,
                )
                .order_by(ChatMessage.created_at.asc())
                .limit(limit)
            )
            return list((await s.execute(stmt)).scalars().all())
    except SQLAlchemyError:
        raise


async def adelete_messages_by_ids(
    *,
    enterprise_id: int,
    message_ids: list[int],
) -> int:
    """批量删 chat_message_keywords + chat_messages WHERE id IN (...)。

    返删除的 message 行数。keywords 同步删（message_id 软引用）。
    enterprise_id 双重过滤防越权。事务内执行保证原子。
    """
    if not message_ids:
        return 0
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    delete(ChatMessageKeyword).where(
                        ChatMessageKeyword.enterprise_id == enterprise_id,
                        ChatMessageKeyword.message_id.in_(message_ids),
                    )
                )
                result = await s.execute(
                    delete(ChatMessage).where(
                        ChatMessage.enterprise_id == enterprise_id,
                        ChatMessage.id.in_(message_ids),
                    )
                )
                return int(result.rowcount or 0)
    except SQLAlchemyError:
        raise


async def adelete_messages(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message_ids: list[int],
) -> list[tuple[int, str]]:
    """按四条件归属删除消息（用户主动单条/多选删除，区别于 TTL 的全租户批量）。

    先 SELECT 实际命中行的 (id, message_uuid)，再事务删 keywords + messages。
    返回被删的 (id, message_uuid) 列表——uuid 供 caller 重写 jsonl，
    条数即响应 deleted。不存在 / 非本人会话的 id 静默跳过（幂等，
    与 DELETE session 的「跨租户返 0 不抛 404」隔离策略一致）。
    """
    if not message_ids:
        return []
    try:
        async with async_session_factory() as s:
            async with s.begin():
                rows = (
                    await s.execute(
                        select(ChatMessage.id, ChatMessage.message_uuid).where(
                            ChatMessage.enterprise_id == enterprise_id,
                            ChatMessage.user_id == user_id,
                            ChatMessage.thread_id == thread_id,
                            ChatMessage.id.in_(message_ids),
                        )
                    )
                ).all()
                if not rows:
                    return []
                hit_ids = [r.id for r in rows]
                await s.execute(
                    delete(ChatMessageKeyword).where(
                        ChatMessageKeyword.enterprise_id == enterprise_id,
                        ChatMessageKeyword.message_id.in_(hit_ids),
                    )
                )
                await s.execute(
                    delete(ChatMessage).where(
                        ChatMessage.enterprise_id == enterprise_id,
                        ChatMessage.id.in_(hit_ids),
                    )
                )
                return [(r.id, r.message_uuid) for r in rows]
    except SQLAlchemyError:
        raise


async def arecalc_session_stats(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> ChatSession | None:
    """删除消息后重算会话索引的 message_count / last_message_at（重算防漂移）。

    session 不存在返 None（caller 幂等跳过 manifest 同步）。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                sess = (
                    await s.execute(
                        select(ChatSession).where(
                            ChatSession.enterprise_id == enterprise_id,
                            ChatSession.user_id == user_id,
                            ChatSession.thread_id == thread_id,
                        )
                    )
                ).scalar_one_or_none()
                if sess is None:
                    return None
                stats = (
                    await s.execute(
                        select(
                            func.count(ChatMessage.id),
                            func.max(ChatMessage.created_at),
                        ).where(
                            ChatMessage.enterprise_id == enterprise_id,
                            ChatMessage.thread_id == thread_id,
                        )
                    )
                ).one()
                sess.message_count = int(stats[0] or 0)
                sess.last_message_at = stats[1]
                return sess
    except SQLAlchemyError:
        raise


async def adelete_empty_sessions(
    *,
    enterprise_id: int,
    thread_ids: list[str],
) -> int:
    """删已无消息的 session 行（含 chat_sessions + 文件目录由 caller 负责删）。

    对每个 thread_id 实时校验消息数为 0 后再 DELETE，防 race（新消息刚到）。
    返删除的 session 行数。
    """
    if not thread_ids:
        return 0
    from app.chat.models import ChatSession
    try:
        async with async_session_factory() as s:
            async with s.begin():
                deleted = 0
                for tid in thread_ids:
                    # 校验当前消息数（防新消息刚到被误删）
                    cnt = await s.scalar(
                        select(func.count()).select_from(ChatMessage).where(
                            ChatMessage.enterprise_id == enterprise_id,
                            ChatMessage.thread_id == tid,
                        )
                    )
                    if (cnt or 0) == 0:
                        result = await s.execute(
                            delete(ChatSession).where(
                                ChatSession.enterprise_id == enterprise_id,
                                ChatSession.thread_id == tid,
                            )
                        )
                        if result.rowcount and result.rowcount > 0:
                            deleted += 1
                return deleted
    except SQLAlchemyError:
        raise


# ============ ChatAsset（Phase 2）============
async def afetch_asset_by_sha(
    *,
    enterprise_id: int,
    sha256: str,
) -> ChatAsset | None:
    """按 (enterprise_id, sha256) 查资产（去重命中用）。"""
    try:
        async with async_session_factory() as s:
            stmt = select(ChatAsset).where(
                ChatAsset.enterprise_id == enterprise_id,
                ChatAsset.sha256 == sha256,
            )
            return (await s.execute(stmt)).scalar_one_or_none()
    except SQLAlchemyError:
        raise


async def ainsert_asset(row: dict[str, Any]) -> str:
    """INSERT chat_assets；返 id。

    同 (enterprise_id, sha256) 已存在抛 IntegrityError（caller 应先 afetch_asset_by_sha 探测）。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                result = await s.execute(insert(ChatAsset).values(**row))
                # id 是字符串主键，不走自增；inserted_primary_key 仍可用
                pk = result.inserted_primary_key
                return pk[0] if pk else row["id"]
    except IntegrityError:
        raise
    except SQLAlchemyError:
        raise


async def aincrement_asset_ref(*, enterprise_id: int, asset_id: str) -> bool:
    """ref_count += 1；返 rowcount > 0（不存在/跨租户返 False）。"""
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = (
                    update(ChatAsset)
                    .where(
                        ChatAsset.enterprise_id == enterprise_id,
                        ChatAsset.id == asset_id,
                    )
                    .values(ref_count=ChatAsset.ref_count + 1)
                    .execution_options(synchronize_session=False)
                )
                result = await s.execute(stmt)
                return result.rowcount > 0
    except SQLAlchemyError:
        raise


async def adecrement_asset_ref(*, enterprise_id: int, asset_id: str) -> int | None:
    """ref_count -= 1；返更新后 ref_count（None=不存在/跨租户）。

    调用方判断返 0 时联动 delete（删文件 + 删 DB 行）。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                # 先取当前 ref_count（FOR UPDATE 防并发）
                stmt = select(ChatAsset.ref_count).where(
                    ChatAsset.enterprise_id == enterprise_id,
                    ChatAsset.id == asset_id,
                ).with_for_update()
                cur = (await s.execute(stmt)).scalar_one_or_none()
                if cur is None:
                    return None
                new_val = max(0, int(cur) - 1)
                await s.execute(
                    update(ChatAsset)
                    .where(
                        ChatAsset.enterprise_id == enterprise_id,
                        ChatAsset.id == asset_id,
                    )
                    .values(ref_count=new_val)
                    .execution_options(synchronize_session=False)
                )
                return new_val
    except SQLAlchemyError:
        raise


async def afetch_asset_by_id(
    *, enterprise_id: int, asset_id: str, for_update: bool = False,
) -> ChatAsset | None:
    """按 id 查资产（含跨租户校验）。for_update=True 时行锁防并发删。"""
    try:
        async with async_session_factory() as s:
            stmt = select(ChatAsset).where(
                ChatAsset.enterprise_id == enterprise_id,
                ChatAsset.id == asset_id,
            )
            if for_update:
                # stmt.with_for_update(skip_locked=True) 是 SQLAlchemy 中用于行级悲观锁的配置，它的核心作用是在查询时锁定选中的数据库行，并控制锁定行为。
                stmt = stmt.with_for_update(skip_locked=True)
            return (await s.execute(stmt)).scalar_one_or_none()
    except SQLAlchemyError:
        raise


async def atouch_asset(*, enterprise_id: int, asset_id: str) -> None:
    """更新 last_access_at = NOW()（GET 时调用，LRU 依据）。"""
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(ChatAsset)
                    .where(
                        ChatAsset.enterprise_id == enterprise_id,
                        ChatAsset.id == asset_id,
                    )
                    .values(last_access_at=func.now())
                    .execution_options(synchronize_session=False)
                )
    except SQLAlchemyError:
        raise


async def adelete_asset_row(*, enterprise_id: int, asset_id: str) -> bool:
    """DELETE chat_assets；返 rowcount > 0（不存在返 False）。"""
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = delete(ChatAsset).where(
                    ChatAsset.enterprise_id == enterprise_id,
                    ChatAsset.id == asset_id,
                )
                result = await s.execute(stmt)
                return result.rowcount > 0
    except SQLAlchemyError:
        raise


async def aupdate_asset_message_uuid(
    *,
    enterprise_id: int,
    asset_ids: list[str],
    message_uuid: str,
) -> int:
    """批量绑定 message_uuid（_deferred_persist 调用）。

    WHERE message_uuid IS NULL（不覆盖已绑定的；可能同 asset 已绑定到别的 message）。
    返实际更新行数。
    """
    if not asset_ids:
        return 0
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = (
                    update(ChatAsset)
                    .where(
                        ChatAsset.enterprise_id == enterprise_id,
                        ChatAsset.id.in_(asset_ids),
                        ChatAsset.message_uuid.is_(None),
                    )
                    .values(message_uuid=message_uuid)
                    .execution_options(synchronize_session=False)
                )
                result = await s.execute(stmt)
                return result.rowcount
    except SQLAlchemyError:
        raise


async def alist_orphan_assets(
    *,
    enterprise_id: int,
    threshold_hours: int,
    limit: int = 200,
) -> list[ChatAsset]:
    """拉孤儿资产（message_uuid IS NULL AND created_at < NOW() - threshold）。

    GC 任务调用。
    """
    from datetime import timedelta
    from app.core.time import now_bj_naive
    cutoff = now_bj_naive() - timedelta(hours=threshold_hours)
    try:
        async with async_session_factory() as s:
            stmt = (
                select(ChatAsset)
                .where(
                    ChatAsset.enterprise_id == enterprise_id,
                    ChatAsset.message_uuid.is_(None),
                    ChatAsset.created_at < cutoff,
                )
                .order_by(ChatAsset.created_at.asc())
                .limit(limit)
            )
            return list((await s.execute(stmt)).scalars().all())
    except SQLAlchemyError:
        raise


async def alist_lru_assets(
    *,
    enterprise_id: int,
    user_id: int | None = None,
    limit: int = 100,
) -> list[ChatAsset]:
    """拉最旧的 N 个资产（LRU 淘汰用）。"""
    try:
        async with async_session_factory() as s:
            stmt = select(ChatAsset).where(
                ChatAsset.enterprise_id == enterprise_id,
            )
            if user_id is not None:
                stmt = stmt.where(ChatAsset.user_id == user_id)
            stmt = stmt.order_by(ChatAsset.last_access_at.asc()).limit(limit)
            return list((await s.execute(stmt)).scalars().all())
    except SQLAlchemyError:
        raise


async def alist_assets_by_message(
    *, enterprise_id: int, message_uuid: str,
) -> list[ChatAsset]:
    """拉某 message 关联的全部资产（删消息时联动减 ref_count 用）。"""
    try:
        async with async_session_factory() as s:
            stmt = select(ChatAsset).where(
                ChatAsset.enterprise_id == enterprise_id,
                ChatAsset.message_uuid == message_uuid,
            )
            return list((await s.execute(stmt)).scalars().all())
    except SQLAlchemyError:
        raise
