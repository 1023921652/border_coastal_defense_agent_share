"""通知 repository DAO 层测试。

覆盖范围：
- TestCreate(5)：基本 INSERT / payload_json 序列化 / 默认值（status=unread, pushed_at=now） / 各字段透传 / 极端 body 长度
- TestList(7)：默认过滤 / only_unread / category 过滤 / severity 过滤 / 游标分页 / limit 上限 / 排序（新→旧）
- TestTenantIsolation(4)：aget_for_user 跨租户返 None / amark_read 跨租户返 False / amark_all_read 仅命中本用户 / acount_unread 隔离
- TestMarkRead(4)：unread→read 命中 / 已读返 False（幂等）/ 不存在返 False / 跨租户返 False
- TestMarkAllRead(3)：多未读批量 / 混合状态只更 unread / 已读返 0
- TestCountUnread(2)：仅计 unread / 排除 read + archived
- TestMarkDisplayed(6)：首次标记返 N / 幂等重报返 0 / 混合集部分命中 / 跨租户不命中 / 空 ids / 不存在 id 忽略
- TestPendingPopups(7)：NORMAL 未弹✓ / NORMAL 弹过✗（含 flag）/ SEVERE 未弹✓ / SEVERE 弹过+unread 仅 flag 时✓ /
  SEVERE 弹过+read✗ / limit 取最新 N 条 / archived 排除
- TestArchive(4)：cutoff 之前 read 归档 / exclude critical / 分批处理 / 已归档不重复
- TestPurge(3)：archived+老数据 DELETE / 未到期不动 / read 状态不直接 purge
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.notifications import repository as repo
from app.notifications.schemas import NotificationCreate
from app.core.time import now_bj_naive


# ============ 辅助 ============
def _payload(
    code: str = "document.upload.success",
    severity: str = "success",
    category: str = "document",
    title: str = "入库成功",
    body: str | None = "doc.pdf 已入库",
    related_type: str | None = "document",
    related_id: int | None = 1,
    trace_id: str | None = "trace-abc",
    extra: dict | None = None,
) -> NotificationCreate:
    return NotificationCreate(
        category=category,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        code=code,
        title=title,
        body=body,
        related_type=related_type,
        related_id=related_id,
        trace_id=trace_id,
        payload=extra,
    )


async def _seed(
    eid: int, uid: int, n: int, severity: str = "info",
) -> list[int]:
    """批量 seed n 条通知，返回 id 列表（按创建顺序）。"""
    ids: list[int] = []
    for i in range(n):
        row = await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=_payload(
                code=f"document.upload.success.{i}",
                severity=severity,
                title=f"msg-{i}",
            ),
        )
        ids.append(row.id)
    return ids


# ============ Create ============
class TestCreate:
    @pytest.mark.asyncio
    async def test_create_returns_full_orm_with_defaults(self):
        row = await repo.acreate(
            enterprise_id=1, user_id=10, payload=_payload(),
        )
        assert row.id > 0
        assert row.status == "unread"
        assert row.pushed_at is not None  # 落库即推送就绪
        assert row.created_at is not None
        assert row.read_at is None
        assert row.archived_at is None

    @pytest.mark.asyncio
    async def test_create_serializes_payload_json(self):
        row = await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(extra={"task_id": "T1", "doc": "x.pdf", "n": 3}),
        )
        import json
        data = json.loads(row.payload_json)
        assert data == {"task_id": "T1", "doc": "x.pdf", "n": 3}

    @pytest.mark.asyncio
    async def test_create_payload_none_yields_null(self):
        row = await repo.acreate(
            enterprise_id=1, user_id=10, payload=_payload(extra=None),
        )
        assert row.payload_json is None

    @pytest.mark.asyncio
    async def test_create_passes_all_business_fields(self):
        row = await repo.acreate(
            enterprise_id=7, user_id=77,
            payload=_payload(
                code="document.parse.failed",
                severity="critical",
                category="document",
                title="解析失败",
                body="MinerU 超时",
                related_type="task",
                related_id=999,
                trace_id="trace-xyz",
            ),
        )
        assert row.enterprise_id == 7
        assert row.user_id == 77
        assert row.code == "document.parse.failed"
        assert row.severity == "critical"
        assert row.category == "document"
        assert row.title == "解析失败"
        assert row.body == "MinerU 超时"
        assert row.related_type == "task"
        assert row.related_id == 999
        assert row.trace_id == "trace-xyz"

    @pytest.mark.asyncio
    async def test_create_extreme_body_length(self):
        """body 接近 Text 上限不应在 DAO 层抛错（限长由 schema）。"""
        big = "x" * 10000
        row = await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(body=big),
        )
        assert row.body == big


# ============ List ============
class TestList:
    @pytest.mark.asyncio
    async def test_list_default_returns_unread_and_read(self):
        ids = await _seed(1, 10, 3)
        # 第 1 条标已读
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=ids[0])
        rows = await repo.alist(enterprise_id=1, user_id=10)
        assert len(rows) == 3
        # 默认按 id DESC（新→旧）
        assert [r.id for r in rows] == sorted(ids, reverse=True)

    @pytest.mark.asyncio
    async def test_list_only_unread_filter(self):
        ids = await _seed(1, 10, 3)
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=ids[0])
        rows = await repo.alist(
            enterprise_id=1, user_id=10, status=["unread"],
        )
        assert len(rows) == 2
        for r in rows:
            assert r.status == "unread"

    @pytest.mark.asyncio
    async def test_list_category_filter(self):
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(category="document", code="document.x"),
        )
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(category="system", code="system.y"),
        )
        rows = await repo.alist(enterprise_id=1, user_id=10, category="document")
        assert all(r.category == "document" for r in rows)
        assert len(rows) == 1

    @pytest.mark.asyncio
    async def test_list_severity_filter(self):
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="critical", code="c.1"),
        )
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="info", code="i.1"),
        )
        rows = await repo.alist(enterprise_id=1, user_id=10, severity="critical")
        assert all(r.severity == "critical" for r in rows)
        assert len(rows) == 1

    @pytest.mark.asyncio
    async def test_list_cursor_pagination(self):
        """before_id 游标分页：取本页末尾 id 作为下一页游标。"""
        ids = await _seed(1, 10, 5)
        # 取前 2 条
        page1 = await repo.alist(enterprise_id=1, user_id=10, limit=2)
        assert len(page1) == 2
        assert page1[0].id == max(ids)  # 新→旧
        # 用 page1 最后一条 id 作游标取下一页
        cursor = page1[-1].id
        page2 = await repo.alist(
            enterprise_id=1, user_id=10, limit=2, before_id=cursor,
        )
        assert len(page2) == 2
        # 所有 page2 id < cursor
        for r in page2:
            assert r.id < cursor

    @pytest.mark.asyncio
    async def test_list_limit_cap(self):
        """limit 不限制时 DAO 层应能透传（routes 层 +1 判 has_more）。"""
        await _seed(1, 10, 3)
        rows = await repo.alist(enterprise_id=1, user_id=10, limit=100)
        assert len(rows) == 3

    @pytest.mark.asyncio
    async def test_list_ordering_desc_by_id(self):
        ids = await _seed(1, 10, 4)
        rows = await repo.alist(enterprise_id=1, user_id=10)
        id_list = [r.id for r in rows]
        assert id_list == sorted(ids, reverse=True)


# ============ 租户隔离 ============
class TestTenantIsolation:
    @pytest.mark.asyncio
    async def test_aget_for_user_other_tenant_returns_none(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        # 跨企业 / 跨用户访问均返 None
        assert await repo.aget_for_user(enterprise_id=2, user_id=10, notif_id=row.id) is None
        assert await repo.aget_for_user(enterprise_id=1, user_id=99, notif_id=row.id) is None
        # 本人可见
        assert await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=row.id) is not None

    @pytest.mark.asyncio
    async def test_amark_read_other_tenant_returns_false(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        assert await repo.amark_read(enterprise_id=2, user_id=10, notif_id=row.id) is False
        assert await repo.amark_read(enterprise_id=1, user_id=99, notif_id=row.id) is False
        # 原始未读状态不变
        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=row.id)
        assert fresh is not None and fresh.status == "unread"

    @pytest.mark.asyncio
    async def test_amark_all_read_only_affects_target_user(self):
        await _seed(eid=1, uid=10, n=3)
        await _seed(eid=1, uid=20, n=2)  # 同企业不同用户
        await _seed(eid=2, uid=10, n=4)  # 不同企业

        n = await repo.amark_all_read(enterprise_id=1, user_id=10)
        assert n == 3

        # 其他用户未读数不变
        assert await repo.acount_unread(enterprise_id=1, user_id=20) == 2
        assert await repo.acount_unread(enterprise_id=2, user_id=10) == 4
        # 本用户全部已读
        assert await repo.acount_unread(enterprise_id=1, user_id=10) == 0

    @pytest.mark.asyncio
    async def test_acount_unread_tenant_isolation(self):
        await _seed(eid=1, uid=10, n=2)
        await _seed(eid=1, uid=20, n=5)
        await _seed(eid=2, uid=10, n=7)

        assert await repo.acount_unread(enterprise_id=1, user_id=10) == 2
        assert await repo.acount_unread(enterprise_id=1, user_id=20) == 5
        assert await repo.acount_unread(enterprise_id=2, user_id=10) == 7


# ============ mark_read ============
class TestMarkRead:
    @pytest.mark.asyncio
    async def test_mark_read_unread_to_read(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        ok = await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)
        assert ok is True

        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=row.id)
        assert fresh is not None
        assert fresh.status == "read"
        assert fresh.read_at is not None

    @pytest.mark.asyncio
    async def test_mark_read_already_read_idempotent(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        first = await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)
        second = await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)
        assert first is True
        assert second is False  # 已读再 mark 不命中

    @pytest.mark.asyncio
    async def test_mark_read_nonexistent_returns_false(self):
        assert await repo.amark_read(enterprise_id=1, user_id=10, notif_id=999999) is False

    @pytest.mark.asyncio
    async def test_mark_read_cross_user_returns_false(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        assert await repo.amark_read(enterprise_id=1, user_id=99, notif_id=row.id) is False


# ============ mark_all_read ============
class TestMarkAllRead:
    @pytest.mark.asyncio
    async def test_mark_all_read_multiple_unread(self):
        await _seed(1, 10, 5)
        n = await repo.amark_all_read(enterprise_id=1, user_id=10)
        assert n == 5
        assert await repo.acount_unread(enterprise_id=1, user_id=10) == 0

    @pytest.mark.asyncio
    async def test_mark_all_read_mixed_status_only_unread_changed(self):
        ids = await _seed(1, 10, 3)
        # 把第 1 条预置为 read
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=ids[0])
        n = await repo.amark_all_read(enterprise_id=1, user_id=10)
        assert n == 2  # 仅 2 条 unread 被改

    @pytest.mark.asyncio
    async def test_mark_all_read_when_no_unread(self):
        await _seed(1, 10, 2)
        await repo.amark_all_read(enterprise_id=1, user_id=10)
        # 第二次：无未读
        n = await repo.amark_all_read(enterprise_id=1, user_id=10)
        assert n == 0


# ============ count_unread ============
class TestCountUnread:
    @pytest.mark.asyncio
    async def test_count_unread_excludes_read_and_archived(self):
        ids = await _seed(1, 10, 3)
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=ids[0])
        # 把第 2 条直接 SQL UPDATE 到 archived（绕过 service GC）
        from sqlalchemy import update
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(repo.Notification).where(repo.Notification.id == ids[1])
                    .values(status="archived", archived_at=now_bj_naive())
                )
        assert await repo.acount_unread(enterprise_id=1, user_id=10) == 1


# ============ mark_displayed（弹出记录）============
class TestMarkDisplayed:
    @pytest.mark.asyncio
    async def test_mark_displayed_first_time_returns_n(self):
        ids = await _seed(1, 10, 3)
        n = await repo.amark_displayed(enterprise_id=1, user_id=10, ids=ids)
        assert n == 3
        for i in ids:
            fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=i)
            assert fresh is not None and fresh.displayed_at is not None

    @pytest.mark.asyncio
    async def test_mark_displayed_idempotent_returns_0(self):
        ids = await _seed(1, 10, 2)
        first = await repo.amark_displayed(enterprise_id=1, user_id=10, ids=ids)
        second = await repo.amark_displayed(enterprise_id=1, user_id=10, ids=ids)
        assert first == 2
        assert second == 0  # 重报幂等

    @pytest.mark.asyncio
    async def test_mark_displayed_mixed_only_marks_new(self):
        """已标记 + 未标记混合上报：仅未标记的被命中。"""
        ids = await _seed(1, 10, 3)
        await repo.amark_displayed(enterprise_id=1, user_id=10, ids=[ids[0]])
        n = await repo.amark_displayed(
            enterprise_id=1, user_id=10, ids=ids,
        )
        assert n == 2

    @pytest.mark.asyncio
    async def test_mark_displayed_cross_tenant_no_hit(self):
        """跨企业 / 跨用户上报均不命中（displayed_at 不被篡改）。"""
        ids = await _seed(1, 10, 2)
        assert await repo.amark_displayed(enterprise_id=2, user_id=10, ids=ids) == 0
        assert await repo.amark_displayed(enterprise_id=1, user_id=99, ids=ids) == 0
        for i in ids:
            fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=i)
            assert fresh is not None and fresh.displayed_at is None

    @pytest.mark.asyncio
    async def test_mark_displayed_empty_ids_returns_0(self):
        assert await repo.amark_displayed(enterprise_id=1, user_id=10, ids=[]) == 0

    @pytest.mark.asyncio
    async def test_mark_displayed_nonexistent_ids_ignored(self):
        n = await repo.amark_displayed(enterprise_id=1, user_id=10, ids=[9999999])
        assert n == 0


# ============ pending_popups（待弹出集合）============
class TestPendingPopups:
    @pytest.mark.asyncio
    async def test_normal_undisplayed_included(self):
        await _seed(1, 10, 2)
        rows = await repo.alist_pending_popups(enterprise_id=1, user_id=10)
        assert len(rows) == 2

    @pytest.mark.asyncio
    async def test_normal_displayed_excluded_even_with_flag(self):
        """NORMAL 弹过即永不重弹（主 bug 修复点：displayed_at 真相源）。"""
        ids = await _seed(1, 10, 2)
        await repo.amark_displayed(enterprise_id=1, user_id=10, ids=ids)
        assert await repo.alist_pending_popups(enterprise_id=1, user_id=10) == []
        # include_severe flag 也不捞回 NORMAL
        assert await repo.alist_pending_popups(
            enterprise_id=1, user_id=10, include_severe_undismissed=True,
        ) == []

    @pytest.mark.asyncio
    async def test_severe_undisplayed_included(self):
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="error", code="e.1"),
        )
        rows = await repo.alist_pending_popups(enterprise_id=1, user_id=10)
        assert len(rows) == 1

    @pytest.mark.asyncio
    async def test_severe_displayed_unread_only_with_flag(self):
        """SEVERE 弹过但未人工处理（unread）：仅登录 catch-up flag 时重弹。"""
        row = await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="warning", code="w.1"),
        )
        await repo.amark_displayed(enterprise_id=1, user_id=10, ids=[row.id])
        # 在线增量口径：不弹
        assert await repo.alist_pending_popups(enterprise_id=1, user_id=10) == []
        # 登录 catch-up 口径：重弹
        rows = await repo.alist_pending_popups(
            enterprise_id=1, user_id=10, include_severe_undismissed=True,
        )
        assert len(rows) == 1
        assert rows[0].id == row.id

    @pytest.mark.asyncio
    async def test_severe_displayed_read_never_repeats(self):
        """SEVERE 人工处理（read）后永不重弹（含 include flag）。"""
        row = await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="critical", code="c.1"),
        )
        await repo.amark_displayed(enterprise_id=1, user_id=10, ids=[row.id])
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)
        assert await repo.alist_pending_popups(
            enterprise_id=1, user_id=10, include_severe_undismissed=True,
        ) == []

    @pytest.mark.asyncio
    async def test_limit_takes_newest_by_id_desc(self):
        await _seed(1, 10, 5)
        rows = await repo.alist_pending_popups(enterprise_id=1, user_id=10, limit=3)
        assert len(rows) == 3
        popup_ids = [r.id for r in rows]
        all_ids = [r.id for r in await repo.alist(enterprise_id=1, user_id=10)]
        assert popup_ids == sorted(all_ids, reverse=True)[:3]  # 取最新 3 条

    @pytest.mark.asyncio
    async def test_archived_excluded(self):
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        from sqlalchemy import update
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(repo.Notification).where(repo.Notification.id == row.id)
                    .values(status="archived", archived_at=now_bj_naive())
                )
        assert await repo.alist_pending_popups(
            enterprise_id=1, user_id=10, include_severe_undismissed=True,
        ) == []


# ============ Archive（GC 软删除）============
class TestArchive:
    @pytest.mark.asyncio
    async def test_archive_read_before_cutoff(self):
        ids = await _seed(1, 10, 3)
        # 全部 mark_read
        for i in ids:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=i)
        cutoff = now_bj_naive() + timedelta(seconds=1)  # 全部 < cutoff
        n = await repo.aarchive_expired(cutoff=cutoff)
        assert n == 3

    @pytest.mark.asyncio
    async def test_archive_excludes_critical_severity(self):
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="critical", code="c.1"),
        )
        await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=_payload(severity="info", code="i.1"),
        )
        # 全部 mark_read
        from sqlalchemy import select
        rows = await repo.alist(enterprise_id=1, user_id=10)
        for r in rows:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=r.id)

        cutoff = now_bj_naive() + timedelta(seconds=1)
        n = await repo.aarchive_expired(
            cutoff=cutoff, exclude_severity=["critical"],
        )
        assert n == 1  # 仅 info 被归档

    @pytest.mark.asyncio
    async def test_archive_unread_not_affected(self):
        """unread 状态不进入归档候选（即使时间已过）。"""
        ids = await _seed(1, 10, 2)
        # 不 mark_read
        cutoff = now_bj_naive() + timedelta(seconds=1)
        n = await repo.aarchive_expired(cutoff=cutoff)
        assert n == 0
        # 数据仍在
        assert await repo.acount_unread(enterprise_id=1, user_id=10) == 2

    @pytest.mark.asyncio
    async def test_archive_batched(self):
        """batch_size=2 时 5 条数据应分 3 批完成。"""
        ids = await _seed(1, 10, 5)
        for i in ids:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=i)
        cutoff = now_bj_naive() + timedelta(seconds=1)
        n = await repo.aarchive_expired(cutoff=cutoff, batch_size=2)
        assert n == 5
        # 全部 archived
        from sqlalchemy import select, func
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            total = await s.scalar(
                select(func.count()).select_from(repo.Notification)
                .where(repo.Notification.status == "archived")
            )
            assert total == 5


# ============ Purge（GC 物理删除）============
class TestPurge:
    @pytest.mark.asyncio
    async def test_purge_archived_before_cutoff(self):
        ids = await _seed(1, 10, 2)
        for i in ids:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=i)
        cutoff = now_bj_naive() + timedelta(seconds=1)
        await repo.aarchive_expired(cutoff=cutoff)

        purge_cutoff = now_bj_naive() + timedelta(seconds=1)
        n = await repo.apurge_archived(cutoff=purge_cutoff)
        assert n == 2
        # 物理删除：查询返空
        rows = await repo.alist(
            enterprise_id=1, user_id=10,
            status=["unread", "read", "archived"],
        )
        assert len(rows) == 0

    @pytest.mark.asyncio
    async def test_purge_does_not_touch_read(self):
        """read 状态即使超时也不被物理删除（应先 archive 再 purge）。"""
        ids = await _seed(1, 10, 2)
        for i in ids:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=i)
        # 不 archive 直接 purge
        cutoff = now_bj_naive() + timedelta(days=999)
        n = await repo.apurge_archived(cutoff=cutoff)
        assert n == 0

    @pytest.mark.asyncio
    async def test_purge_respects_cutoff(self):
        """cutoff 早于 archived_at 的数据不被删。"""
        ids = await _seed(1, 10, 2)
        for i in ids:
            await repo.amark_read(enterprise_id=1, user_id=10, notif_id=i)
        # archive
        archive_cutoff = now_bj_naive() + timedelta(seconds=1)
        await repo.aarchive_expired(cutoff=archive_cutoff)
        # purge_cutoff 远早于 archived_at（不命中）
        purge_cutoff = now_bj_naive() - timedelta(days=999)
        n = await repo.apurge_archived(cutoff=purge_cutoff)
        assert n == 0
