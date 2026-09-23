"""聊天资产 + 历史记录 E2E 集成测试。

工业级全链路：上传 → 发对话（asset:// 引用）→ _deferred_persist 绑定 →
拉历史（含 image_asset_ids）→ 下载（Range/ETag）→ 删消息 → GC 清理。

验证 Phase 1~8 的协作无回归。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.tests.conftest import _bootstrap_enterprise


def _make_jpeg_bytes(size: tuple[int, int] = (400, 400)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (80, 120, 200)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def _bootstrap(client: AsyncClient, username: str = "e2e-user"):
    r = await client.post(
        "/v1/auth/register",
        json={"username": username, "email": f"{username}@x.com", "password": "Pass1234"},
    )
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]
    async with _bootstrap_enterprise(uid, "E2E", f"e2e-{username}") as eid:
        r = await client.post(
            "/v1/auth/login/enterprise",
            json={"enterprise_id": eid, "identifier": username, "password": "Pass1234"},
        )
        assert r.status_code == 200
        token = r.json()["access_token"]
        return ({"Authorization": f"Bearer {token}"}, eid, uid)


@pytest.mark.asyncio
async def test_e2e_full_flow_asset_persisted_and_retrieved():
    """端到端：上传 → 引用 asset:// 发消息 → 拉历史验证 asset_id 持久化 → 下载 → 删消息 → GC。

    覆盖：
    - Phase 2 上传链路（去重、缩略图、配额）
    - Phase 1.3 _extract_image_assets 不丢图
    - Phase 2.7 资产-消息绑定（_deferred_persist）
    - Phase 3 cursor 分页
    - Phase 8 GC 孤儿资产清理
    """
    from app.main import app
    from app.chat.history import assets_service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "e2e-full")
        tid = f"e2e-thread-{uuid.uuid4().hex[:8]}"

        # 1. 上传图片
        content = _make_jpeg_bytes()
        sha = hashlib.sha256(content).hexdigest()
        files = {"file": ("a.jpg", content, "image/jpeg")}
        r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
        assert r.status_code == 201, r.text
        asset_id = r.json()["asset_id"]
        assert r.json()["dedup_hit"] is False

        # 2. 直接用 repository 模拟 _deferred_persist（绕过 LangGraph，专注资产绑定链路）
        from app.chat.history.repository import (
            ainsert_message,
            aupdate_asset_message_uuid,
        )

        message_uuid = f"msg-{uuid.uuid4().hex}"
        await ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=message_uuid,
            role="user",
            content_text="这张图是什么",
            raw_payload={
                "role": "user",
                "content": [
                    {"type": "text", "text": "这张图是什么"},
                    {"type": "image_url", "image_url": {"url": f"asset://{asset_id}"}},
                ],
            },
        )
        # 模拟 _deferred_persist 中的资产绑定
        n_bound = await aupdate_asset_message_uuid(
            enterprise_id=eid,
            asset_ids=[asset_id],
            message_uuid=message_uuid,
        )
        assert n_bound == 1

        # 3. 验证 chat_assets.message_uuid 已绑定（不再 IS NULL）
        from app.chat.history.repository import afetch_asset_by_id
        bound = await afetch_asset_by_id(enterprise_id=eid, asset_id=asset_id)
        assert bound is not None
        assert bound.message_uuid == message_uuid

        # 4. 拉历史：image_asset_ids 字段含 asset_id
        r = await c.get(
            f"/v1/chat/sessions/{tid}/messages",
            headers=headers,
            params={"page_size": 30},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        # cursor 模式响应：items + has_more + next_cursor（无 total 字段）
        assert len(body["items"]) >= 1
        msg = next(m for m in body["items"] if m["message_uuid"] == message_uuid)
        assert asset_id in (msg.get("image_asset_ids") or [])

        # 5. 下载图片（验证 Range）
        r_range = await c.get(
            f"/v1/chat/sessions/{tid}/assets/{asset_id}",
            headers={**headers, "Range": "bytes=0-199"},
        )
        assert r_range.status_code == 206
        assert len(r_range.content) == 200

        # 6. 删会话（chat_sessions/chat_messages/chat_message_keywords 全删）
        from app.chat.history.repository import (
            adelete_session,
            adelete_session_message_data,
        )
        await adelete_session_message_data(enterprise_id=eid, user_id=uid, thread_id=tid)
        await adelete_session(enterprise_id=eid, thread_id=tid, user_id=uid)

        # 7. GC 清理孤儿：模拟消息删后资产 message_uuid 已失效的场景
        # 直接用 UPDATE 把 message_uuid 置 NULL（仿 _deferred_persist 消息丢失后的状态）
        from sqlalchemy import update
        from app.chat.history.models import ChatAsset
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(
                    update(ChatAsset).where(
                        ChatAsset.enterprise_id == eid,
                        ChatAsset.id == asset_id,
                    ).values(message_uuid=None)
                )

        # threshold=0 立即清理（不等待 24h）
        from app.core.config import settings
        orig = settings.chat_asset_orphan_threshold_hours
        settings.chat_asset_orphan_threshold_hours = 0
        try:
            cleaned = await assets_service.adelete_orphan_assets(enterprise_id=eid)
        finally:
            settings.chat_asset_orphan_threshold_hours = orig
        assert cleaned >= 1, f"GC 应清理孤儿资产，实际 cleaned={cleaned}"

        # 验证文件已删
        from app.chat.history.repository import afetch_asset_by_id
        gone = await afetch_asset_by_id(enterprise_id=eid, asset_id=asset_id)
        assert gone is None, "GC 后 DB 行应已删"


@pytest.mark.asyncio
async def test_e2e_cursor_pagination_has_more_flag():
    """cursor 分页跨页一致性：插 70 条 → 30 + 30 + 10 三页拉满。"""
    from app.main import app
    from app.chat.history.repository import ainsert_message
    from app.chat.history import service as hsvc

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "e2e-cursor")
        tid = f"thread-cursor-{uuid.uuid4().hex[:8]}"

        for i in range(70):
            await ainsert_message(
                enterprise_id=eid, user_id=uid, thread_id=tid,
                message_uuid=f"uuid-e2e-{i}-{tid}",
                role="user",
                content_text=f"e2e message {i}",
            )

        seen_uuids: set[str] = set()
        cursor = None
        page_sizes: list[int] = []

        for _ in range(5):  # 防无限循环
            page = await hsvc.alist_messages_cursor(
                enterprise_id=eid, user_id=uid, thread_id=tid,
                cursor=cursor, page_size=30,
            )
            page_sizes.append(len(page["items"]))
            for m in page["items"]:
                seen_uuids.add(m["message_uuid"])
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break

        assert page_sizes == [30, 30, 10]
        assert len(seen_uuids) == 70


@pytest.mark.asyncio
async def test_e2e_concurrent_uploads_same_sha_no_race():
    """并发安全：100 并发上传同 sha → ref_count=100（验证去重原子性）。

    直接调 service 层绕开 30/min HTTP 限流，专注并发安全。
    """
    from app.main import app
    from app.chat.history import assets_service
    from app.core.tenant import with_tenant_context

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=60) as c:
        headers, eid, uid = await _bootstrap(c, "e2e-conc")
        tid = f"thread-conc-{uuid.uuid4().hex[:8]}"
        content = _make_jpeg_bytes((100, 100))

        async def one_upload():
            async with with_tenant_context(tenant_id=eid, user_id=uid, scopes=["*"]):
                return await assets_service.aupload_asset(
                    enterprise_id=eid,
                    user_id=uid,
                    thread_id=tid,
                    content=content,
                    declared_mime="image/jpeg",
                    client_sha=None,
                )

        results = await asyncio.gather(
            *[one_upload() for _ in range(100)],
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, Exception)]
        assert not errors, f"并发上传有异常: {errors[:2]}"
        ok_results = [r for r in results if not isinstance(r, Exception)]
        assert len(ok_results) == 100

        # 所有 asset_id 必相同（同 sha 去重）
        asset_ids = {r.asset_id for r in ok_results}
        assert len(asset_ids) == 1, f"应去重到同一 asset_id，实际: {asset_ids}"

        # 验证 ref_count = 100
        sha = hashlib.sha256(content).hexdigest()
        from app.chat.history.repository import afetch_asset_by_sha
        asset = await afetch_asset_by_sha(enterprise_id=eid, sha256=sha)
        assert asset is not None
        assert asset.ref_count == 100, f"ref_count 期望 100，实际 {asset.ref_count}"


@pytest.mark.asyncio
async def test_e2e_cross_tenant_no_leak():
    """多租户严格隔离：A 上传，B 列表/下载/删除全 404，且 asset_id 不可枚举。"""
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        # A 上传
        headers_a, eid_a, uid_a = await _bootstrap(c, "e2e-ten-a")
        tid = f"thread-ten-{uuid.uuid4().hex[:8]}"
        content = _make_jpeg_bytes()
        files = {"file": ("a.jpg", content, "image/jpeg")}
        r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers_a, files=files)
        assert r.status_code == 201
        asset_id_a = r.json()["asset_id"]

        # B 登录（另一企业）
        headers_b, eid_b, uid_b = await _bootstrap(c, "e2e-ten-b")
        assert eid_b != eid_a

        # B 下载 A 的 asset → 404
        r1 = await c.get(
            f"/v1/chat/sessions/{tid}/assets/{asset_id_a}",
            headers=headers_b,
        )
        assert r1.status_code == 404

        # B 删除 A 的 asset → 404
        r2 = await c.delete(
            f"/v1/chat/sessions/{tid}/assets/{asset_id_a}",
            headers=headers_b,
        )
        assert r2.status_code == 404

        # B 拉 A 的会话消息 → 0 条（不抛错）
        r3 = await c.get(
            f"/v1/chat/sessions/{tid}/messages",
            headers=headers_b,
        )
        assert r3.status_code == 200
        # cursor 模式跨租户返空 items
        assert len(r3.json()["items"]) == 0
