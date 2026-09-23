"""通知 routes 层 HTTP 端到端测试。

覆盖：
- TestList(6)：空列表 / 多条 / only_unread / category 过滤 / severity 过滤 / 游标分页 has_more
- TestUnreadCount(3)：空 / 多条 / mark_read 后递减
- TestMarkRead(5)：单条已读 204 / 已读幂等 204 / 不存在 404 / 跨租户 404 / 缺 token 401
- TestMarkAllRead(3)：批量 / 空集 / 已读不受影响
- TestAuth(2)：无 token 全部 401 / 错误 token 401
- TestValidation(2)：limit 非法 422 / category 非法 422
- TestPendingPopups(5)：待弹出→上报→清空（主 bug 回归）/ SEVERE catch-up 重弹矩阵 / limit 越界 422 / flag 透传 / 未登录 401
- TestDisplayed(5)：批量标记 + 幂等重报返 0 / 跨租户不命中 / 空 ids 422 / 超 200 条 422 / 未登录 401
- TestSSEGate(2)：单用户并发 SSE 第二条 429 / 关闭后立即释放
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.notifications import repository as repo
from app.notifications.schemas import NotificationCreate


# ============ 公共辅助 ============
async def _bootstrap(client: AsyncClient, username: str = "nuser"):
    """注册 + 建企业 + 企业登录 → (headers, eid, uid)。"""
    r = await client.post(
        "/v1/auth/register",
        json={"username": username, "email": f"{username}@x.com", "password": "Pass1234"},
    )
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]

    from app.tests.conftest import _bootstrap_enterprise
    async with _bootstrap_enterprise(uid, "Ent", f"slug-{username}") as eid:
        r = await client.post(
            "/v1/auth/login/enterprise",
            json={"enterprise_id": eid, "identifier": username, "password": "Pass1234"},
        )
        assert r.status_code == 200, r.text
        token = r.json()["access_token"]
        return ({"Authorization": f"Bearer {token}"}, eid, uid)


async def _seed(eid: int, uid: int, n: int, severity: str = "info") -> list[int]:
    ids = []
    for i in range(n):
        row = await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="document", severity=severity,  # type: ignore[arg-type]
                code=f"document.upload.success.{i}", title=f"msg-{i}",
            ),
        )
        ids.append(row.id)
    return ids


# ============ List ============
class TestList:
    @pytest.mark.asyncio
    async def test_empty_list(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr1")
        r = await async_client.get("/v1/notifications", headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["items"] == []
        assert body["has_more"] is False
        assert body["next_before_id"] is None

    @pytest.mark.asyncio
    async def test_list_multi_items(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr2")
        await _seed(eid, uid, 3)
        r = await async_client.get("/v1/notifications", headers=headers)
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 3
        # 新→旧
        ids = [i["id"] for i in items]
        assert ids == sorted(ids, reverse=True)

    @pytest.mark.asyncio
    async def test_list_only_unread(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr3")
        ids = await _seed(eid, uid, 3)
        # 第 0 条标已读
        await repo.amark_read(enterprise_id=eid, user_id=uid, notif_id=ids[0])
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"only_unread": True},
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 2
        for it in items:
            assert it["status"] == "unread"

    @pytest.mark.asyncio
    async def test_list_category_filter(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr4")
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="document", severity="info",
                code="d.1", title="d",
            ),
        )
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="system", severity="info",
                code="s.1", title="s",
            ),
        )
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"category": "system"},
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["category"] == "system"

    @pytest.mark.asyncio
    async def test_list_severity_filter(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr5")
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="document", severity="critical",
                code="c.1", title="c",
            ),
        )
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="document", severity="info",
                code="i.1", title="i",
            ),
        )
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"severity": "critical"},
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["severity"] == "critical"

    @pytest.mark.asyncio
    async def test_list_cursor_pagination_has_more(self, async_client: AsyncClient):
        """limit 小于总数时 has_more=True + next_before_id 是末尾 id。"""
        headers, eid, uid = await _bootstrap(async_client, "usr6")
        await _seed(eid, uid, 5)
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"limit": 2},
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["items"]) == 2
        assert body["has_more"] is True
        assert body["next_before_id"] is not None
        # 用 next_before_id 取下一页
        cursor = body["next_before_id"]
        r2 = await async_client.get(
            "/v1/notifications", headers=headers,
            params={"limit": 2, "before_id": cursor},
        )
        assert r2.status_code == 200
        body2 = r2.json()
        # 所有 page2 id < cursor
        for it in body2["items"]:
            assert it["id"] < cursor

    @pytest.mark.asyncio
    async def test_list_since_id_returns_only_newer(self, async_client: AsyncClient):
        """since_id=N 仅返回 id > N 的条目（按 id DESC）。"""
        headers, eid, uid = await _bootstrap(async_client, "usr_since_1")
        ids = await _seed(eid, uid, 3)  # ids 升序：[id0, id1, id2]
        # 取中间 id 作 since_id，期望仅返回它之后（更大）的 1 条
        middle = ids[1]
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"since_id": middle},
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == ids[2]
        assert all(it["id"] > middle for it in items)

    @pytest.mark.asyncio
    async def test_list_since_id_with_zero_returns_all(self, async_client: AsyncClient):
        """since_id=0 等价 id > 0，即全部返回（与不传 since_id 行为一致）。"""
        headers, eid, uid = await _bootstrap(async_client, "usr_since_2")
        await _seed(eid, uid, 3)
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"since_id": 0},
        )
        assert r.status_code == 200
        assert len(r.json()["items"]) == 3

    @pytest.mark.asyncio
    async def test_list_since_id_tenant_isolated(self, async_client: AsyncClient):
        """eid=2 GET ?since_id=0 看不到 eid=1 的通知（即使 id 更大）。

        租户隔离：WHERE enterprise_id 自动过滤，跨租户 0 泄漏。
        """
        # 企业 1：seed 3 条
        h1, eid1, uid1 = await _bootstrap(async_client, "usr_since_t1")
        await _seed(eid1, uid1, 3)
        # 企业 2：独立用户
        h2, eid2, uid2 = await _bootstrap(async_client, "usr_since_t2")
        # eid2 用户拉 ?since_id=0 → 只能看到自己的 0 条
        r = await async_client.get(
            "/v1/notifications", headers=h2, params={"since_id": 0},
        )
        assert r.status_code == 200
        assert r.json()["items"] == []


# ============ unread-count ============
class TestUnreadCount:
    @pytest.mark.asyncio
    async def test_empty(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr7")
        r = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["unread"] == 0

    @pytest.mark.asyncio
    async def test_multi(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr8")
        await _seed(eid, uid, 3)
        r = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r.json()["unread"] == 3

    @pytest.mark.asyncio
    async def test_decreases_after_mark_read(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr9")
        ids = await _seed(eid, uid, 3)
        await async_client.post(
            f"/v1/notifications/{ids[0]}/read", headers=headers,
        )
        r = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r.json()["unread"] == 2


# ============ mark_read ============
class TestMarkRead:
    @pytest.mark.asyncio
    async def test_single_read_204(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr10")
        ids = await _seed(eid, uid, 1)
        r = await async_client.post(
            f"/v1/notifications/{ids[0]}/read", headers=headers,
        )
        assert r.status_code == 204

    @pytest.mark.asyncio
    async def test_already_read_idempotent_204(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr11")
        ids = await _seed(eid, uid, 1)
        r1 = await async_client.post(
            f"/v1/notifications/{ids[0]}/read", headers=headers,
        )
        r2 = await async_client.post(
            f"/v1/notifications/{ids[0]}/read", headers=headers,
        )
        assert r1.status_code == 204
        assert r2.status_code == 204

    @pytest.mark.asyncio
    async def test_nonexistent_404(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr12")
        r = await async_client.post(
            "/v1/notifications/9999999/read", headers=headers,
        )
        assert r.status_code == 404

    @pytest.mark.asyncio
    async def test_cross_tenant_404(self, async_client: AsyncClient):
        """A 用户的通知，B 用户访问 → 404（不泄露存在性）。"""
        h1, eid1, uid1 = await _bootstrap(async_client, "usr13a")
        ids = await _seed(eid1, uid1, 1)

        h2, _, _ = await _bootstrap(async_client, "usr13b")
        r = await async_client.post(
            f"/v1/notifications/{ids[0]}/read", headers=h2,
        )
        assert r.status_code == 404
        # 原 A 用户视角下仍 unread
        fresh = await repo.aget_for_user(
            enterprise_id=eid1, user_id=uid1, notif_id=ids[0],
        )
        assert fresh is not None
        assert fresh.status == "unread"

    @pytest.mark.asyncio
    async def test_unauth_401(self, async_client: AsyncClient):
        r = await async_client.post("/v1/notifications/1/read")
        assert r.status_code == 401


# ============ mark_all_read ============
class TestMarkAllRead:
    @pytest.mark.asyncio
    async def test_batch(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr14")
        await _seed(eid, uid, 5)
        r = await async_client.post(
            "/v1/notifications/read-all", headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["updated"] == 5
        # 二次校验 unread 计数
        r2 = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r2.json()["unread"] == 0

    @pytest.mark.asyncio
    async def test_empty_set(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr15")
        r = await async_client.post(
            "/v1/notifications/read-all", headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["updated"] == 0

    @pytest.mark.asyncio
    async def test_already_read_not_affected(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "usr16")
        ids = await _seed(eid, uid, 3)
        await repo.amark_read(enterprise_id=eid, user_id=uid, notif_id=ids[0])
        r = await async_client.post(
            "/v1/notifications/read-all", headers=headers,
        )
        assert r.json()["updated"] == 2


# ============ Auth ============
class TestAuth:
    @pytest.mark.asyncio
    async def test_no_token_returns_401(self, async_client: AsyncClient):
        for path in ["/v1/notifications", "/v1/notifications/unread-count"]:
            r = await async_client.get(path)
            assert r.status_code == 401, f"{path} 应 401"

    @pytest.mark.asyncio
    async def test_invalid_token_returns_401(self, async_client: AsyncClient):
        r = await async_client.get(
            "/v1/notifications",
            headers={"Authorization": "Bearer invalid.token.here"},
        )
        assert r.status_code == 401


# ============ Validation ============
class TestValidation:
    @pytest.mark.asyncio
    async def test_limit_out_of_range_422(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr17")
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"limit": 0},
        )
        assert r.status_code == 422
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"limit": 1000},
        )
        assert r.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_category_422(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "usr18")
        r = await async_client.get(
            "/v1/notifications", headers=headers, params={"category": "foo"},
        )
        assert r.status_code == 422


# ============ GET /pending-popups（待弹出集合，弹出记录真相源） ============
class TestPendingPopups:
    @pytest.mark.asyncio
    async def test_pending_then_empty_after_displayed(
        self, async_client: AsyncClient,
    ):
        """主 bug 回归：历史消息上报「已弹出」后 pending 清空（列表仍可见）。"""
        headers, eid, uid = await _bootstrap(async_client, "puser1")
        await _seed(eid, uid, 3)

        r = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
        )
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert len(items) == 3
        # NotificationOut 含 displayed_at 字段（初始 null）
        assert all(it["displayed_at"] is None for it in items)

        ids = [it["id"] for it in items]
        r2 = await async_client.post(
            "/v1/notifications/displayed", headers=headers, json={"ids": ids},
        )
        assert r2.status_code == 200
        assert r2.json()["marked"] == 3

        # pending 清空（不再重弹），但列表消息仍可见（弹出≠已读）
        r3 = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
        )
        assert r3.status_code == 200
        assert r3.json()["items"] == []
        r4 = await async_client.get("/v1/notifications", headers=headers)
        assert len(r4.json()["items"]) == 3

    @pytest.mark.asyncio
    async def test_severe_catchup_matrix(self, async_client: AsyncClient):
        """SEVERE 弹过+unread 仅 include_severe_undismissed=true 时重弹；人工处理后不弹。"""
        headers, eid, uid = await _bootstrap(async_client, "puser2")
        row = await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="system", severity="error",  # type: ignore[arg-type]
                code="system.parse.failed", title="解析失败",
            ),
        )
        await repo.amark_displayed(enterprise_id=eid, user_id=uid, ids=[row.id])

        # 默认（在线增量口径）：弹过不重弹
        r = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
        )
        assert r.json()["items"] == []

        # include_severe_undismissed=true（登录 catch-up 口径）：重弹
        r2 = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
            params={"include_severe_undismissed": True},
        )
        items2 = r2.json()["items"]
        assert len(items2) == 1
        assert items2[0]["id"] == row.id

        # 人工处理（markRead）后：永不重弹
        await repo.amark_read(enterprise_id=eid, user_id=uid, notif_id=row.id)
        r3 = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
            params={"include_severe_undismissed": True},
        )
        assert r3.json()["items"] == []

    @pytest.mark.asyncio
    async def test_pending_limit_out_of_range_422(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "puser3")
        for bad in (0, 21):
            r = await async_client.get(
                "/v1/notifications/pending-popups", headers=headers,
                params={"limit": bad},
            )
            assert r.status_code == 422, f"limit={bad} 应 422，实际 {r.status_code}"

    @pytest.mark.asyncio
    async def test_pending_limit_takes_newest(self, async_client: AsyncClient):
        """limit=2 时只取最新 2 条（防 toast 轰炸）。"""
        headers, eid, uid = await _bootstrap(async_client, "puser4")
        await _seed(eid, uid, 5)
        r = await async_client.get(
            "/v1/notifications/pending-popups", headers=headers,
            params={"limit": 2},
        )
        items = r.json()["items"]
        assert len(items) == 2
        ids = [it["id"] for it in items]
        assert ids == sorted(ids, reverse=True)  # 新→旧

    @pytest.mark.asyncio
    async def test_pending_unauth_401(self, async_client: AsyncClient):
        r = await async_client.get("/v1/notifications/pending-popups")
        assert r.status_code == 401


# ============ POST /displayed（批量上报已弹出） ============
class TestDisplayed:
    @pytest.mark.asyncio
    async def test_marked_idempotent(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "duser1p")
        ids = await _seed(eid, uid, 3)
        r1 = await async_client.post(
            "/v1/notifications/displayed", headers=headers, json={"ids": ids},
        )
        assert r1.status_code == 200
        assert r1.json()["marked"] == 3
        # 幂等重报返 0
        r2 = await async_client.post(
            "/v1/notifications/displayed", headers=headers, json={"ids": ids},
        )
        assert r2.status_code == 200
        assert r2.json()["marked"] == 0

    @pytest.mark.asyncio
    async def test_cross_tenant_not_hit(self, async_client: AsyncClient):
        """B 用户上报 A 的通知 id → marked=0，A 的 displayed_at 不被篡改。"""
        h1, eid1, uid1 = await _bootstrap(async_client, "duser2pa")
        ids = await _seed(eid1, uid1, 2)

        h2, _, _ = await _bootstrap(async_client, "duser2pb")
        r = await async_client.post(
            "/v1/notifications/displayed", headers=h2, json={"ids": ids},
        )
        assert r.status_code == 200
        assert r.json()["marked"] == 0
        for i in ids:
            fresh = await repo.aget_for_user(
                enterprise_id=eid1, user_id=uid1, notif_id=i,
            )
            assert fresh is not None and fresh.displayed_at is None

    @pytest.mark.asyncio
    async def test_empty_ids_422(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "duser3p")
        r = await async_client.post(
            "/v1/notifications/displayed", headers=headers, json={"ids": []},
        )
        assert r.status_code == 422

    @pytest.mark.asyncio
    async def test_over_200_ids_422(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "duser4p")
        r = await async_client.post(
            "/v1/notifications/displayed", headers=headers,
            json={"ids": list(range(1, 202))},
        )
        assert r.status_code == 422

    @pytest.mark.asyncio
    async def test_unauth_401(self, async_client: AsyncClient):
        r = await async_client.post(
            "/v1/notifications/displayed", json={"ids": [1]},
        )
        assert r.status_code == 401


# ============ SSE 限流 ============
class TestSSEGate:
    @pytest.mark.asyncio
    async def test_concurrent_sse_429(self, async_client: AsyncClient):
        """单用户第 2 条 SSE 应 429（Redis SET NX 守护）。"""
        import asyncio
        from app.db.redis.clients import str_redis_client
        headers, eid, uid = await _bootstrap(async_client, "usr19")
        sem_key = f"notif:sse_sem:{eid}:{uid}"
        await str_redis_client.delete(sem_key)  # 清掉残留 sem

        # 第 1 条 SSE 占用
        async def hold():
            async with async_client.stream(
                "GET", "/v1/notifications/stream", headers=headers,
            ) as r:
                # 读到 hello 事件再放行
                async for chunk in r.aiter_raw():
                    if b"hello" in chunk:
                        break
                await asyncio.sleep(2)
        task = asyncio.create_task(hold())
        await asyncio.sleep(0.8)  # 等 task 建立订阅

        try:
            r2 = await async_client.get(
                "/v1/notifications/stream", headers=headers, timeout=3,
            )
            # 第 2 条应 429
            assert r2.status_code == 429
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            await str_redis_client.delete(sem_key)  # 测试结束清理

    @pytest.mark.skip(reason="SSE 长连接阻塞 session-scoped event loop，已在 test_notifications_sse_integration.py 验证")
    @pytest.mark.asyncio
    async def test_sse_hello_event(self, async_client: AsyncClient):
        """SSE 连接首次推送应是 event: hello（用 streaming client 验证）。"""
        pass


# ============ POST /v1/notifications（v2 新增：客户端发起） ============
class TestCreate:
    @pytest.mark.asyncio
    async def test_create_returns_201_and_persists(self, async_client: AsyncClient):
        """POST 后 GET list 能看到该条；eid/uid 从 ctx 注入。"""
        headers, eid, uid = await _bootstrap(async_client, "cuser1")
        r = await async_client.post(
            "/v1/notifications",
            headers=headers,
            json={
                "category": "workspace",
                "severity": "success",
                "code": "workspace.document.deleted",
                "title": "已删除",
                "body": "文档已删除",
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["category"] == "workspace"
        assert body["severity"] == "success"
        assert body["title"] == "已删除"
        assert body["id"] > 0

        # GET list 能看到
        r2 = await async_client.get("/v1/notifications", headers=headers)
        items = r2.json()["items"]
        assert any(it["id"] == body["id"] for it in items)

    @pytest.mark.asyncio
    async def test_create_all_severities_accepted(self, async_client: AsyncClient):
        """所有 5 级 severity 都能创建（全量持久化）。"""
        headers, _, _ = await _bootstrap(async_client, "cuser2")
        for sev in ("info", "success", "warning", "error", "critical"):
            r = await async_client.post(
                "/v1/notifications",
                headers=headers,
                json={
                    "category": "system",
                    "severity": sev,
                    "code": f"system.test.{sev}",
                    "title": f"test-{sev}",
                },
            )
            assert r.status_code == 201, f"severity={sev} 应 201，实际 {r.status_code}: {r.text}"

    @pytest.mark.asyncio
    async def test_create_all_categories_accepted(self, async_client: AsyncClient):
        """所有 5 类 category 都能创建。"""
        headers, _, _ = await _bootstrap(async_client, "cuser3")
        for cat in ("auth", "workspace", "chat", "document", "system"):
            r = await async_client.post(
                "/v1/notifications",
                headers=headers,
                json={
                    "category": cat,
                    "severity": "info",
                    "code": f"{cat}.test",
                    "title": f"test-{cat}",
                },
            )
            assert r.status_code == 201, f"category={cat} 应 201，实际 {r.status_code}: {r.text}"

    @pytest.mark.asyncio
    async def test_create_rejects_invalid_category(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "cuser4")
        r = await async_client.post(
            "/v1/notifications",
            headers=headers,
            json={
                "category": "foo",
                "severity": "info",
                "code": "x",
                "title": "x",
            },
        )
        assert r.status_code == 422

    @pytest.mark.asyncio
    async def test_create_rejects_invalid_severity(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "cuser5")
        r = await async_client.post(
            "/v1/notifications",
            headers=headers,
            json={
                "category": "system",
                "severity": "foo",
                "code": "x",
                "title": "x",
            },
        )
        assert r.status_code == 422

    @pytest.mark.asyncio
    async def test_create_rejects_extra_fields(self, async_client: AsyncClient):
        """body 含 enterprise_id / user_id 等敏感字段 → 422（extra='forbid'）。"""
        headers, _, _ = await _bootstrap(async_client, "cuser6")
        r = await async_client.post(
            "/v1/notifications",
            headers=headers,
            json={
                "category": "system",
                "severity": "info",
                "code": "x",
                "title": "x",
                "enterprise_id": 999,  # 伪造
                "user_id": 999,
            },
        )
        assert r.status_code == 422


# ============ read-all 仅 info/success（v2 改造） ============
class TestMarkAllReadFiltered:
    @pytest.mark.asyncio
    async def test_read_all_only_marks_info_success(self, async_client: AsyncClient):
        """插入 5 类各 1 条未读 → read-all → 仅 info/success 变 read；warning/error/critical 仍 unread。"""
        headers, eid, uid = await _bootstrap(async_client, "rcuser1")
        for sev in ("info", "success", "warning", "error", "critical"):
            await repo.acreate(
                enterprise_id=eid, user_id=uid,
                payload=NotificationCreate(
                    category="system", severity=sev,  # type: ignore[arg-type]
                    code=f"system.test.{sev}", title=f"msg-{sev}",
                ),
            )

        r = await async_client.post(
            "/v1/notifications/read-all", headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["updated"] == 2  # 仅 info + success

        # 验证：unread 计数应为 3（warning/error/critical）
        r2 = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r2.json()["unread"] == 3

    @pytest.mark.asyncio
    async def test_read_all_idempotent(self, async_client: AsyncClient):
        """连续两次 read-all，第二次 updated_count=0。"""
        headers, eid, uid = await _bootstrap(async_client, "rcuser2")
        await _seed(eid, uid, 3, severity="info")

        r1 = await async_client.post("/v1/notifications/read-all", headers=headers)
        assert r1.json()["updated"] == 3
        r2 = await async_client.post("/v1/notifications/read-all", headers=headers)
        assert r2.json()["updated"] == 0

    @pytest.mark.asyncio
    async def test_read_all_mixed_severity_counts_correct(self, async_client: AsyncClient):
        """混合 5 类 severity，read-all 仅返 info/success 的精确数量。"""
        headers, eid, uid = await _bootstrap(async_client, "rcuser3")
        # 3 info + 2 success + 1 warning + 4 error + 1 critical = 11 总数
        for _ in range(3):
            await repo.acreate(
                enterprise_id=eid, user_id=uid,
                payload=NotificationCreate(
                    category="workspace", severity="info",
                    code="w.i", title="i",
                ),
            )
        for _ in range(2):
            await repo.acreate(
                enterprise_id=eid, user_id=uid,
                payload=NotificationCreate(
                    category="workspace", severity="success",
                    code="w.s", title="s",
                ),
            )
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="workspace", severity="warning", code="w.w", title="w",
            ),
        )
        for _ in range(4):
            await repo.acreate(
                enterprise_id=eid, user_id=uid,
                payload=NotificationCreate(
                    category="workspace", severity="error", code="w.e", title="e",
                ),
            )
        await repo.acreate(
            enterprise_id=eid, user_id=uid,
            payload=NotificationCreate(
                category="workspace", severity="critical", code="w.c", title="c",
            ),
        )

        r = await async_client.post("/v1/notifications/read-all", headers=headers)
        # 3 info + 2 success = 5
        assert r.json()["updated"] == 5

        # 剩 6 条 unread（1w + 4e + 1c）
        r2 = await async_client.get(
            "/v1/notifications/unread-count", headers=headers,
        )
        assert r2.json()["unread"] == 6


# ============ DELETE /v1/notifications/{id}（v2 新增） ============
class TestDelete:
    @pytest.mark.asyncio
    async def test_delete_removes_notification(self, async_client: AsyncClient):
        """DELETE 后 GET list 看不到；DB 行被硬删除。"""
        headers, eid, uid = await _bootstrap(async_client, "duser1")
        ids = await _seed(eid, uid, 2)
        target_id = ids[0]

        r = await async_client.delete(
            f"/v1/notifications/{target_id}", headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is True
        assert r.json()["id"] == target_id

        # GET list 不应再有该 id
        r2 = await async_client.get("/v1/notifications", headers=headers)
        ids_after = [it["id"] for it in r2.json()["items"]]
        assert target_id not in ids_after
        # 另一条仍在
        assert ids[1] in ids_after

        # DB 层面也确认硬删
        fresh = await repo.aget_for_user(
            enterprise_id=eid, user_id=uid, notif_id=target_id,
        )
        assert fresh is None

    @pytest.mark.asyncio
    async def test_delete_tenant_isolated(self, async_client: AsyncClient):
        """A 用户的通知，B 用户 DELETE → 404（不泄露存在性）。"""
        h1, eid1, uid1 = await _bootstrap(async_client, "duser2a")
        ids = await _seed(eid1, uid1, 1)
        target_id = ids[0]

        h2, _, _ = await _bootstrap(async_client, "duser2b")
        r = await async_client.delete(
            f"/v1/notifications/{target_id}", headers=h2,
        )
        assert r.status_code == 404

        # A 用户视角下仍存在
        fresh = await repo.aget_for_user(
            enterprise_id=eid1, user_id=uid1, notif_id=target_id,
        )
        assert fresh is not None

    @pytest.mark.asyncio
    async def test_delete_nonexistent_returns_404(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "duser3")
        r = await async_client.delete(
            "/v1/notifications/9999999", headers=headers,
        )
        assert r.status_code == 404
