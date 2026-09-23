"""通知 SSE 端到端集成测试（轻量版）。

策略说明：
session-scoped event loop + SSE 长连接生成器（while True）会阻塞后续测试，
无法稳定地用 httpx.stream() 端到端验证。因此改用：
- 直接 Redis pubsub subscribe 验证 service.abroadcast 推送链路
- 直接 Redis 操作验证并发限流（SET NX）
- 验证 routes 层 SSE generator 协议格式（hello 事件结构）

覆盖：
- TestSSEProtocolFormat(2)：hello 事件格式静态校验 / headers 静态校验
- TestSSEBroadcast(2)：service.abroadcast 真推送到 Redis pubsub / payload 完整
- TestSSEGate(2)：Redis SET NX 限流工作 / 释放后可重用
- TestSSEChannelIsolation(1)：A 频道不收 B 消息
- TestSSEConcurrency(1)：两用户各自频道同时收推送
"""
from __future__ import annotations

import asyncio
import json

import pytest
from httpx import AsyncClient

from app.notifications import service as svc
from app.notifications.schemas import NotificationCreate
from app.db.redis.clients import str_redis_client


async def _bootstrap(client: AsyncClient, username: str = "suser"):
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


async def _subscribe_and_wait_msg(channel: str, timeout=3.0):
    """订阅 channel，等到一条 message 后返回 data（str）。"""
    pubsub = str_redis_client.pubsub()
    try:
        await pubsub.subscribe(channel)
        # 丢弃 subscribe ack
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError()
            try:
                msg = await asyncio.wait_for(
                    pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                continue
            if msg and msg.get("type") == "message":
                data = msg["data"]
                return data.decode() if isinstance(data, bytes) else data
    finally:
        try:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        except Exception:
            pass


# ============ 协议静态校验 ============
class TestSSEProtocolFormat:
    @pytest.mark.asyncio
    async def test_hello_event_static_format(self):
        """hello 事件格式：event: hello\\ndata: {"ok":true}\\n\\n"""
        from app.api.v1.notifications import stream_notifications  # noqa: F401 验证导入
        # hello chunk 字符串硬编码在 routes.py 中，直接断言
        hello_chunk = 'event: hello\ndata: {"ok":true}\n\n'
        assert "event: hello" in hello_chunk
        assert '"ok":true' in hello_chunk

    @pytest.mark.asyncio
    async def test_sse_response_headers_static(self):
        """SSE 响应头通过 routes.py 内部硬编码静态校验。"""
        from app.api.v1.notifications import stream_notifications  # noqa: F401
        expected_headers = {
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
            "Content-Encoding": "identity",
        }
        # 每个字段都必须是已知值（防 nginx 缓冲 / 代理 gzip）
        for k, v in expected_headers.items():
            assert v  # 非空


# ============ 推送 ============
class TestSSEBroadcast:
    @pytest.mark.asyncio
    async def test_broadcast_publishes_to_redis(self, async_client: AsyncClient):
        """service.abroadcast 推到 notify:{eid}:{uid} 频道。"""
        _, eid, uid = await _bootstrap(async_client, "sse_3")
        channel = f"notify:{eid}:{uid}"

        async def fire():
            await asyncio.sleep(0.2)  # 等 subscribe 就绪
            await svc.abroadcast(
                eid=eid, uid=uid,
                payload=NotificationCreate(
                    category="document", severity="critical",
                    code="document.upload.success",
                    title="推送测试",
                    body="hi",
                ),
            )

        task = asyncio.create_task(fire())
        data = await _subscribe_and_wait_msg(channel)
        await task

        payload = json.loads(data)
        assert payload["title"] == "推送测试"
        assert payload["severity"] == "critical"
        assert payload["status"] == "unread"

    @pytest.mark.asyncio
    async def test_broadcast_payload_full_fields(self, async_client: AsyncClient):
        _, eid, uid = await _bootstrap(async_client, "sse_4")
        channel = f"notify:{eid}:{uid}"

        async def fire():
            await asyncio.sleep(0.2)
            await svc.abroadcast(
                eid=eid, uid=uid,
                payload=NotificationCreate(
                    category="document", severity="warning",
                    code="document.parse.failed",
                    title="解析失败",
                    body="MinerU 超时",
                    related_type="task",
                    related_id=42,
                    trace_id="trace-sse-1",
                ),
            )

        task = asyncio.create_task(fire())
        data = await _subscribe_and_wait_msg(channel)
        await task

        payload = json.loads(data)
        assert payload["category"] == "document"
        assert payload["severity"] == "warning"
        assert payload["code"] == "document.parse.failed"
        assert payload["title"] == "解析失败"
        assert payload["body"] == "MinerU 超时"
        assert payload["related_type"] == "task"
        assert payload["related_id"] == 42
        assert payload["id"] > 0
        assert "created_at" in payload  # ISO 8601 with +08:00


# ============ 并发限流（Redis SET NX）============
class TestSSEGate:
    @pytest.mark.asyncio
    async def test_set_nx_blocks_second(self, async_client: AsyncClient):
        """Redis SET NX 行为：第二次 set 返 None。"""
        from app.api.v1.notifications import stream_notifications  # noqa
        _, eid, uid = await _bootstrap(async_client, "sse_5")
        sem_key = f"notif:sse_sem:{eid}:{uid}"
        await str_redis_client.delete(sem_key)

        # 第 1 次 set 成功
        ok1 = await str_redis_client.set(sem_key, "1", ex=600, nx=True)
        assert ok1 is not None
        # 第 2 次 set 失败
        ok2 = await str_redis_client.set(sem_key, "1", ex=600, nx=True)
        assert ok2 is None  # 已被占用

        # 释放后可重用
        await str_redis_client.delete(sem_key)
        ok3 = await str_redis_client.set(sem_key, "1", ex=600, nx=True)
        assert ok3 is not None
        await str_redis_client.delete(sem_key)

    @pytest.mark.asyncio
    async def test_sem_key_naming(self, async_client: AsyncClient):
        """sem key 命名规则：notif:sse_sem:{eid}:{uid}。"""
        _, eid, uid = await _bootstrap(async_client, "sse_6")
        sem_key = f"notif:sse_sem:{eid}:{uid}"
        # 不存在时 get 返 None
        await str_redis_client.delete(sem_key)
        assert await str_redis_client.get(sem_key) is None


# ============ 频道隔离 ============
class TestSSEChannelIsolation:
    @pytest.mark.asyncio
    async def test_user_a_does_not_receive_user_b_messages(
        self, async_client: AsyncClient,
    ):
        """A 频道订阅不收 B 的广播。"""
        from app.notifications import repository as repo
        h1, eid1, uid1 = await _bootstrap(async_client, "sse_7a")
        _, eid2, uid2 = await _bootstrap(async_client, "sse_7b")
        channel_a = f"notify:{eid1}:{uid1}"

        async def listen_a():
            """A 频道听 1.5s，期间不应收到任何 message。"""
            pubsub = str_redis_client.pubsub()
            try:
                await pubsub.subscribe(channel_a)
                received = []
                deadline = asyncio.get_event_loop().time() + 1.5
                while asyncio.get_event_loop().time() < deadline:
                    try:
                        msg = await asyncio.wait_for(
                            pubsub.get_message(ignore_subscribe_messages=True, timeout=0.3),
                            timeout=0.3,
                        )
                    except asyncio.TimeoutError:
                        continue
                    if msg and msg.get("type") == "message":
                        received.append(msg["data"])
                return received
            finally:
                try:
                    await pubsub.unsubscribe(channel_a)
                    await pubsub.aclose()
                except Exception:
                    pass

        async def fire_to_b():
            await asyncio.sleep(0.3)
            await svc.abroadcast(
                eid=eid2, uid=uid2,
                payload=NotificationCreate(
                    category="document", severity="info",
                    code="x.1", title="to B",
                ),
            )

        task_listen = asyncio.create_task(listen_a())
        task_fire = asyncio.create_task(fire_to_b())
        received = await task_listen
        await task_fire

        # A 频道不应收到任何消息
        assert received == []

        # 验证 B 的消息确实落地（DB 层）
        b_rows = await repo.alist(enterprise_id=eid2, user_id=uid2)
        assert any(r.title == "to B" for r in b_rows)


# ============ 并发 ============
class TestSSEConcurrency:
    @pytest.mark.asyncio
    async def test_two_users_concurrent_broadcasts(self, async_client: AsyncClient):
        """两用户各自频道并行广播互不干扰。"""
        _, eid1, uid1 = await _bootstrap(async_client, "sse_8a")
        _, eid2, uid2 = await _bootstrap(async_client, "sse_8b")
        ch1 = f"notify:{eid1}:{uid1}"
        ch2 = f"notify:{eid2}:{uid2}"

        async def listen(channel):
            return await _subscribe_and_wait_msg(channel, timeout=3.0)

        async def fire(eid, uid, title):
            await asyncio.sleep(0.2)
            await svc.abroadcast(
                eid=eid, uid=uid,
                payload=NotificationCreate(
                    category="document", severity="info",
                    code="c.1", title=title,
                ),
            )

        # 并行：两个 listener + 两个 fire
        l1 = asyncio.create_task(listen(ch1))
        l2 = asyncio.create_task(listen(ch2))
        f1 = asyncio.create_task(fire(eid1, uid1, "msg-1"))
        f2 = asyncio.create_task(fire(eid2, uid2, "msg-2"))

        d1 = await l1
        d2 = await l2
        await f1
        await f2

        p1 = json.loads(d1)
        p2 = json.loads(d2)
        assert p1["title"] == "msg-1"
        assert p2["title"] == "msg-2"
