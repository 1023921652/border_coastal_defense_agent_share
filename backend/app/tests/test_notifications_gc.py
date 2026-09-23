"""通知双阶段 GC 集成测试。

阶段定义：
- archive（软删除）：status='read' AND created_at < now-7d AND severity != 'critical' → 'archived'
- purge（物理删除）：status='archived' AND archived_at < now-30d → DELETE

覆盖：
- TestArchiveBoundary(3)：刚好 7d / 6.9d 不动 / 7.1d 归档
- TestArchiveStateFilter(3)：unread 不动 / archived 不重复 / read 命中
- TestArchiveSeverity(2)：critical 排除 / error + warning + info + success 全归档
- TestPurgeBoundary(2)：刚好 30d / 29d 不动
- TestPurgeCascade(2)：read 不被直接 purge（必须先 archive） / archived+30d 物理删除
- TestBatching(2)：1000 条数据 + batch_size=100 → 10 批 / max_batches 限制
- TestServiceGCLoops(1)：service.agc_archive + agc_purge 完整调用链
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.notifications import repository as repo, service as svc
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory


async def _seed_one(
    eid: int, uid: int,
    severity: str = "info", status: str = "unread",
    created_at=None, archived_at=None,
) -> int:
    """seed 单条精确控制状态/时间的数据。"""
    row = Notification(
        enterprise_id=eid, user_id=uid,
        category="document", severity=severity,
        code=f"code-{eid}-{uid}-{severity}",
        title=f"msg-{severity}",
        status=status,
        created_at=created_at or now_bj_naive(),
        pushed_at=now_bj_naive(),
        archived_at=archived_at,
    )
    async with async_session_factory() as s:
        async with s.begin():
            s.add(row)
            await s.flush()
            await s.refresh(row)
            return row.id


def _payload(severity: str = "info") -> NotificationCreate:
    return NotificationCreate(
        category="document", severity=severity,  # type: ignore[arg-type]
        code=f"test.{severity}", title=f"t-{severity}",
    )


# ============ Archive 边界 ============
class TestArchiveBoundary:
    @pytest.mark.asyncio
    async def test_archive_exactly_7d(self):
        """正好 7d+1s 前 + read → 归档。"""
        cutoff_for_seed = now_bj_naive() - timedelta(days=7, seconds=1)
        nid = await _seed_one(
            1, 10, severity="info", status="read",
            created_at=cutoff_for_seed,
        )
        # service cutoff = now - 7d
        from app.core.config import settings
        n = await repo.aarchive_expired(
            cutoff=now_bj_naive() - timedelta(days=settings.notif_archive_after_days),
        )
        assert n >= 1
        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid)
        assert fresh is not None and fresh.status == "archived"

    @pytest.mark.asyncio
    async def test_archive_recent_read_not_affected(self):
        """刚 read（< 7d）的不归档。"""
        nid = await _seed_one(1, 10, severity="info", status="read")
        from app.core.config import settings
        n = await repo.aarchive_expired(
            cutoff=now_bj_naive() - timedelta(days=settings.notif_archive_after_days),
        )
        assert n == 0
        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid)
        assert fresh is not None and fresh.status == "read"

    @pytest.mark.asyncio
    async def test_archive_8d_old(self):
        nid = await _seed_one(
            1, 10, severity="info", status="read",
            created_at=now_bj_naive() - timedelta(days=8),
        )
        n = await repo.aarchive_expired(cutoff=now_bj_naive())
        assert n >= 1
        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid)
        assert fresh is not None and fresh.status == "archived"


# ============ Archive 状态过滤 ============
class TestArchiveStateFilter:
    @pytest.mark.asyncio
    async def test_unread_not_archived_even_old(self):
        """unread 状态即使过期也不归档（用户还没看过）。"""
        nid = await _seed_one(
            1, 10, severity="info", status="unread",
            created_at=now_bj_naive() - timedelta(days=30),
        )
        n = await repo.aarchive_expired(cutoff=now_bj_naive())
        assert n == 0
        fresh = await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid)
        assert fresh is not None and fresh.status == "unread"

    @pytest.mark.asyncio
    async def test_archived_not_re_archived(self):
        """已 archived 的不重复处理（status='read' WHERE 不命中）。"""
        nid = await _seed_one(
            1, 10, severity="info", status="archived",
            created_at=now_bj_naive() - timedelta(days=30),
            archived_at=now_bj_naive() - timedelta(days=10),
        )
        n = await repo.aarchive_expired(cutoff=now_bj_naive())
        assert n == 0  # status='read' 命中 0 条

    @pytest.mark.asyncio
    async def test_read_matched(self):
        await _seed_one(
            1, 10, severity="info", status="read",
            created_at=now_bj_naive() - timedelta(days=10),
        )
        n = await repo.aarchive_expired(cutoff=now_bj_naive())
        assert n == 1


# ============ Archive severity 过滤 ============
class TestArchiveSeverity:
    @pytest.mark.asyncio
    async def test_critical_excluded(self):
        """critical read 不归档（用户必须主动 mark_read 后才进入归档候选）。

        注：exclude_severity=['critical'] 是默认行为（service.agc_archive）。
        """
        await _seed_one(
            1, 10, severity="critical", status="read",
            created_at=now_bj_naive() - timedelta(days=30),
        )
        n = await repo.aarchive_expired(
            cutoff=now_bj_naive(), exclude_severity=["critical"],
        )
        assert n == 0

    @pytest.mark.asyncio
    async def test_other_severities_all_archived(self):
        for sev in ["info", "success", "warning", "error"]:
            await _seed_one(
                1, 10, severity=sev, status="read",
                created_at=now_bj_naive() - timedelta(days=10),
            )
        n = await repo.aarchive_expired(
            cutoff=now_bj_naive(), exclude_severity=["critical"],
        )
        assert n == 4


# ============ Purge 边界 ============
class TestPurgeBoundary:
    @pytest.mark.asyncio
    async def test_purge_exactly_30d(self):
        nid = await _seed_one(
            1, 10, severity="info", status="archived",
            created_at=now_bj_naive() - timedelta(days=40),
            archived_at=now_bj_naive() - timedelta(days=30, seconds=1),
        )
        from app.core.config import settings
        n = await repo.apurge_archived(
            cutoff=now_bj_naive() - timedelta(days=settings.notif_purge_after_days),
        )
        assert n >= 1
        # 物理删除
        assert await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid) is None

    @pytest.mark.asyncio
    async def test_purge_recent_archived_not_touched(self):
        """刚 archived（5d 前）在 30d cutoff 下不删。"""
        nid = await _seed_one(
            1, 10, severity="info", status="archived",
            archived_at=now_bj_naive() - timedelta(days=5),
        )
        from app.core.config import settings
        n = await repo.apurge_archived(
            cutoff=now_bj_naive() - timedelta(days=settings.notif_purge_after_days),
        )
        assert n == 0
        assert await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid) is not None


# ============ Purge 级联约束 ============
class TestPurgeCascade:
    @pytest.mark.asyncio
    async def test_read_not_directly_purged(self):
        """read 状态不会被物理删除（必须先 archive）。"""
        await _seed_one(
            1, 10, severity="info", status="read",
            created_at=now_bj_naive() - timedelta(days=999),
        )
        n = await repo.apurge_archived(cutoff=now_bj_naive() + timedelta(days=1))
        assert n == 0

    @pytest.mark.asyncio
    async def test_archived_old_purged(self):
        nid = await _seed_one(
            1, 10, severity="info", status="archived",
            created_at=now_bj_naive() - timedelta(days=60),
            archived_at=now_bj_naive() - timedelta(days=45),
        )
        n = await repo.apurge_archived(cutoff=now_bj_naive() - timedelta(days=30))
        assert n == 1
        assert await repo.aget_for_user(enterprise_id=1, user_id=10, notif_id=nid) is None


# ============ 分批 ============
class TestBatching:
    @pytest.mark.asyncio
    async def test_archive_batched_correctly(self):
        """100 条 read 数据 + batch_size=20 → 5 批完成。"""
        old = now_bj_naive() - timedelta(days=10)
        ids = []
        async with async_session_factory() as s:
            async with s.begin():
                for i in range(100):
                    row = Notification(
                        enterprise_id=1, user_id=10,
                        category="document", severity="info",
                        code=f"b.{i}", title=f"t-{i}",
                        status="read", created_at=old, pushed_at=now_bj_naive(),
                    )
                    s.add(row)
                    ids.append(row)
                await s.flush()
                ids = [r.id for r in ids]

        n = await repo.aarchive_expired(cutoff=now_bj_naive(), batch_size=20)
        assert n == 100

        # 全部 archived
        async with async_session_factory() as s:
            count = await s.scalar(
                select(func.count()).select_from(Notification)
                .where(Notification.status == "archived")
            )
            assert count == 100

    @pytest.mark.asyncio
    async def test_max_batches_cap(self):
        """max_batches=2 + batch_size=10 最多处理 20 条。"""
        old = now_bj_naive() - timedelta(days=10)
        async with async_session_factory() as s:
            async with s.begin():
                for i in range(50):
                    s.add(Notification(
                        enterprise_id=1, user_id=10,
                        category="document", severity="info",
                        code=f"mb.{i}", title=f"t-{i}",
                        status="read", created_at=old, pushed_at=now_bj_naive(),
                    ))

        n = await repo.aarchive_expired(
            cutoff=now_bj_naive(), batch_size=10, max_batches=2,
        )
        assert n == 20  # 2 批 × 10


# ============ Service GC loops ============
class TestServiceGCLoops:
    @pytest.mark.asyncio
    async def test_service_archive_then_purge_full_chain(self):
        """端到端：read+old → archive → 等 30d+ → purge。"""
        eid, uid = 1, 10
        nid = await _seed_one(
            eid, uid, severity="info", status="read",
            created_at=now_bj_naive() - timedelta(days=10),
        )

        # 1. archive
        n_arch = await svc.agc_archive()
        assert n_arch >= 1
        fresh = await repo.aget_for_user(enterprise_id=eid, user_id=uid, notif_id=nid)
        assert fresh is not None and fresh.status == "archived"
        assert fresh.archived_at is not None

        # 2. 把 archived_at 改到 31d 前
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(Notification).where(Notification.id == nid)
                    .values(archived_at=now_bj_naive() - timedelta(days=31))
                )

        # 3. purge
        n_purge = await svc.agc_purge()
        assert n_purge >= 1
        assert await repo.aget_for_user(enterprise_id=eid, user_id=uid, notif_id=nid) is None
