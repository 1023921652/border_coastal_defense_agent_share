"""通知 service 层测试。

覆盖：
- TestBroadcastHappy(3)：DB INSERT + Redis PUBLISH 成功 / 返 ORM 含 id / channel 命名
- TestBroadcastInvalidIds(3)：eid<=0 / uid<=0 / 双双非法 → 跳过返 None
- TestBroadcastDBFail(2)：DB INSERT 异常仅 WARN 不抛 + 返 None
- TestBroadcastRedisFail(2)：Redis publish 异常仅 WARN（DB 已落地）+ 仍返 ORM
- TestGCArchive(3)：调用 repo.aarchive_expired + cutoff = now - 7d + exclude critical
- TestGCPurge(2)：调用 repo.apurge_archived + cutoff = now - 30d
- TestMarkDisplayedSvc(2)：去重保序 + 过滤非法 id / 全非法短路不触达 repo
- TestPendingPopupsClamp(3)：limit clamp 到 [1,20] 双向 + flag 透传
- TestChannel(1)：channel 命名 notify:{eid}:{uid}

测试策略：
- DB 层用真实 MySQL（conftest 已 TRUNCATE）
- Redis publish 用 monkeypatch 注入异常 / mock
- service.fire-and-forget 语义：所有异常吞掉，仅 log
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.notifications import service as svc
from app.notifications.schemas import NotificationCreate
from app.core.config import settings
from app.core.time import now_bj_naive


def _payload() -> NotificationCreate:
    return NotificationCreate(
        category="document",
        severity="success",
        code="document.upload.success",
        title="入库成功",
        body="x.pdf 已入库",
        related_type="document",
        related_id=1,
        trace_id="trace-test",
        payload={"k": "v"},
    )


# ============ channel 命名 ============
class TestChannel:
    def test_channel_format(self):
        assert svc._channel(1, 10) == "notify:1:10"
        assert svc._channel(999, 8888) == "notify:999:8888"


# ============ Happy Path ============
class TestBroadcastHappy:
    @pytest.mark.asyncio
    async def test_broadcast_returns_orm_with_id(self):
        notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
        assert notif is not None
        assert notif.id > 0
        assert notif.title == "入库成功"
        assert notif.status == "unread"

    @pytest.mark.asyncio
    async def test_broadcast_publishes_to_redis(self):
        with patch.object(
            svc.str_redis_client, "publish", new=AsyncMock(),
        ) as mock_pub:
            notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
            assert notif is not None
            assert mock_pub.await_count == 1
            channel, payload_json = mock_pub.await_args.args
            assert channel == "notify:1:10"
            assert '"title":"入库成功"' in payload_json  # 序列化后 JSON

    @pytest.mark.asyncio
    async def test_broadcast_published_payload_matches_db(self):
        """NotificationOut 序列化与 DB ORM 一致。"""
        with patch.object(svc.str_redis_client, "publish", new=AsyncMock()):
            notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
            assert notif is not None
            # 再查一次 DB 确认
            from app.notifications import repository as repo
            fresh = await repo.aget_for_user(
                enterprise_id=1, user_id=10, notif_id=notif.id,
            )
            assert fresh is not None
            assert fresh.id == notif.id


# ============ 非法 eid/uid ============
class TestBroadcastInvalidIds:
    @pytest.mark.asyncio
    async def test_broadcast_invalid_eid_skipped(self):
        with patch.object(
            svc.str_redis_client, "publish", new=AsyncMock(),
        ) as mock_pub, patch.object(
            svc.repo, "acreate", new=AsyncMock(),
        ) as mock_create:
            notif = await svc.abroadcast(eid=0, uid=10, payload=_payload())
            assert notif is None
            mock_create.assert_not_awaited()
            mock_pub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_broadcast_invalid_uid_skipped(self):
        with patch.object(
            svc.repo, "acreate", new=AsyncMock(),
        ) as mock_create:
            notif = await svc.abroadcast(eid=1, uid=-1, payload=_payload())
            assert notif is None
            mock_create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_broadcast_both_invalid_skipped(self):
        notif = await svc.abroadcast(eid=0, uid=0, payload=_payload())
        assert notif is None


# ============ DB 失败补偿 ============
class TestBroadcastDBFail:
    @pytest.mark.asyncio
    async def test_db_exception_returns_none(self):
        """repo.acreate 抛异常时 service 吞掉、返 None。"""
        with patch.object(
            svc.repo, "acreate", new=AsyncMock(side_effect=RuntimeError("DB down")),
        ):
            notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
            assert notif is None

    @pytest.mark.asyncio
    async def test_db_fail_skips_redis_publish(self):
        """DB 失败时不应继续 publish（避免脏数据）。"""
        with patch.object(
            svc.repo, "acreate", new=AsyncMock(side_effect=Exception("DB down")),
        ), patch.object(
            svc.str_redis_client, "publish", new=AsyncMock(),
        ) as mock_pub:
            await svc.abroadcast(eid=1, uid=10, payload=_payload())
            mock_pub.assert_not_awaited()


# ============ Redis 失败补偿 ============
class TestBroadcastRedisFail:
    @pytest.mark.asyncio
    async def test_redis_exception_returns_db_orm(self):
        """Redis publish 异常时仍返回 ORM（DB 已落地）。"""
        with patch.object(
            svc.str_redis_client, "publish", new=AsyncMock(side_effect=ConnectionError("Redis down")),
        ):
            notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
            assert notif is not None  # DB 已落地
            assert notif.id > 0

    @pytest.mark.asyncio
    async def test_redis_fail_does_not_rollback_db(self):
        """Redis 失败不回滚 DB —— 数据持久存在。"""
        with patch.object(
            svc.str_redis_client, "publish", new=AsyncMock(side_effect=Exception("Redis down")),
        ):
            notif = await svc.abroadcast(eid=1, uid=10, payload=_payload())
            assert notif is not None

        # 通过 fresh session 查询验证落库
        from app.notifications import repository as repo
        fresh = await repo.aget_for_user(
            enterprise_id=1, user_id=10, notif_id=notif.id,  # type: ignore[union-attr]
        )
        assert fresh is not None


# ============ mark_displayed（service 层去重/过滤） ============
class TestMarkDisplayedSvc:
    @pytest.mark.asyncio
    async def test_dedupes_and_filters_invalid_ids(self):
        """去重保序 + 过滤非正整数 id 后才透传 repo。"""
        with patch.object(
            svc.repo, "amark_displayed", new=AsyncMock(return_value=2),
        ) as mock_mark:
            n = await svc.amark_displayed(
                eid=1, uid=10,
                ids=[5, 5, -1, 0, "7", 5, 9],  # type: ignore[list-item]
            )
            assert n == 2
            mock_mark.assert_awaited_once()
            assert mock_mark.await_args.kwargs["ids"] == [5, 9]

    @pytest.mark.asyncio
    async def test_all_invalid_short_circuits_repo(self):
        """全部非法（空过滤后为空）直接返 0，不触达 repo。"""
        with patch.object(
            svc.repo, "amark_displayed", new=AsyncMock(),
        ) as mock_mark:
            n = await svc.amark_displayed(
                eid=1, uid=10, ids=[0, -3, "x"],  # type: ignore[list-item]
            )
            assert n == 0
            mock_mark.assert_not_awaited()


# ============ pending_popups（service 层 limit clamp） ============
class TestPendingPopupsClamp:
    @pytest.mark.asyncio
    async def test_limit_clamped_to_max_20(self):
        with patch.object(
            svc.repo, "alist_pending_popups", new=AsyncMock(return_value=[]),
        ) as mock_list:
            await svc.alist_pending_popups(eid=1, uid=10, limit=999)
            assert mock_list.await_args.kwargs["limit"] == 20

    @pytest.mark.asyncio
    async def test_limit_clamped_to_min_1(self):
        with patch.object(
            svc.repo, "alist_pending_popups", new=AsyncMock(return_value=[]),
        ) as mock_list:
            await svc.alist_pending_popups(eid=1, uid=10, limit=0)
            assert mock_list.await_args.kwargs["limit"] == 1

    @pytest.mark.asyncio
    async def test_flag_passthrough(self):
        with patch.object(
            svc.repo, "alist_pending_popups", new=AsyncMock(return_value=[]),
        ) as mock_list:
            await svc.alist_pending_popups(
                eid=1, uid=10, include_severe_undismissed=True,
            )
            assert mock_list.await_args.kwargs["include_severe_undismissed"] is True


# ============ GC ============
class TestGCArchive:
    @pytest.mark.asyncio
    async def test_gc_archive_invokes_repo_with_7d_cutoff(self):
        with patch.object(
            svc.repo, "aarchive_expired", new=AsyncMock(return_value=10),
        ) as mock_arch:
            n = await svc.agc_archive()
            assert n == 10
            mock_arch.assert_awaited_once()
            call_kwargs = mock_arch.await_args.kwargs
            # cutoff 应在 now - 7d 附近（允许 5s 误差）
            expected_cutoff = now_bj_naive() - timedelta(days=settings.notif_archive_after_days)
            delta = (expected_cutoff - call_kwargs["cutoff"]).total_seconds()
            assert abs(delta) < 5
            assert call_kwargs["exclude_severity"] == ["critical"]
            assert call_kwargs["batch_size"] == settings.notif_gc_batch_size

    @pytest.mark.asyncio
    async def test_gc_archive_real_data(self):
        """端到端：read 数据 + cutoff 之前 → 归档。"""
        from app.notifications import repository as repo
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)

        # 模拟 created_at 在 8d 前（绕过 repo.acreate 的 default）
        from sqlalchemy import update
        from app.db.mysql.session import async_session_factory
        eight_days_ago = now_bj_naive() - timedelta(days=8)
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(repo.Notification).where(repo.Notification.id == row.id)
                    .values(created_at=eight_days_ago)
                )

        n = await svc.agc_archive()
        assert n >= 1

    @pytest.mark.asyncio
    async def test_gc_archive_critical_excluded(self):
        """critical 即使到期也不归档。"""
        from app.notifications import repository as repo
        row = await repo.acreate(
            enterprise_id=1, user_id=10,
            payload=NotificationCreate(
                category="document", severity="critical",
                code="c.1", title="严重",
            ),
        )
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)

        from sqlalchemy import update
        from app.db.mysql.session import async_session_factory
        eight_days_ago = now_bj_naive() - timedelta(days=8)
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(repo.Notification).where(repo.Notification.id == row.id)
                    .values(created_at=eight_days_ago)
                )

        n = await svc.agc_archive()
        assert n == 0  # critical 排除


class TestGCPurge:
    @pytest.mark.asyncio
    async def test_gc_purge_invokes_repo_with_30d_cutoff(self):
        with patch.object(
            svc.repo, "apurge_archived", new=AsyncMock(return_value=5),
        ) as mock_purge:
            n = await svc.agc_purge()
            assert n == 5
            mock_purge.assert_awaited_once()
            call_kwargs = mock_purge.await_args.kwargs
            expected_cutoff = now_bj_naive() - timedelta(days=settings.notif_purge_after_days)
            delta = (expected_cutoff - call_kwargs["cutoff"]).total_seconds()
            assert abs(delta) < 5
            assert call_kwargs["batch_size"] == settings.notif_gc_batch_size

    @pytest.mark.asyncio
    async def test_gc_purge_real_archived_data(self):
        """端到端：archived 31d 前的数据被物理删除。"""
        from app.notifications import repository as repo
        row = await repo.acreate(enterprise_id=1, user_id=10, payload=_payload())
        await repo.amark_read(enterprise_id=1, user_id=10, notif_id=row.id)

        from sqlalchemy import update
        from app.db.mysql.session import async_session_factory
        old = now_bj_naive() - timedelta(days=31)
        eight_days_ago = now_bj_naive() - timedelta(days=8)
        async with async_session_factory() as s:
            async with s.begin():
                # 先 archive + 老 archived_at
                await s.execute(
                    update(repo.Notification).where(repo.Notification.id == row.id)
                    .values(
                        created_at=eight_days_ago,
                        status="archived",
                        archived_at=old,
                    )
                )

        n = await svc.agc_purge()
        assert n >= 1
        # 物理删除：查不到
        fresh = await repo.aget_for_user(
            enterprise_id=1, user_id=10, notif_id=row.id,
        )
        assert fresh is None
