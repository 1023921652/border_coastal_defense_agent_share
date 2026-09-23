"""TTL 月度自动删除测试。

覆盖：
- chat_ttl_months=0 禁用
- 单条消息按 created_at 过期
- 级联资产 ref_count--（=0 删文件 / >0 保留）
- 缩略图联动删除
- 跨租户隔离
- 部分失败异常隔离
- 空 session 清理开关
- GC loop task 可被 cancel
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import uuid
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import settings
from app.core.time import now_bj_naive
from app.tests.conftest import _bootstrap_enterprise


# ============ helper ============
def _make_jpeg_bytes(size: tuple[int, int] = (50, 50)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (80, 120, 200)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def _bootstrap(client: AsyncClient, username: str = "ttl-user"):
    r = await client.post(
        "/v1/auth/register",
        json={"username": username, "email": f"{username}@x.com",
              "password": "Pass1234"},
    )
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]
    async with _bootstrap_enterprise(uid, "TTLTest", f"ttl-{username}") as eid:
        r = await client.post(
            "/v1/auth/login/enterprise",
            json={"enterprise_id": eid, "identifier": username,
                  "password": "Pass1234"},
        )
        assert r.status_code == 200, r.text
        token = r.json()["access_token"]
        return ({"Authorization": f"Bearer {token}"}, eid, uid)


async def _ainsert_message(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message_uuid: str | None = None,
    role: str = "user",
    content_text: str = "hello",
    raw_payload: dict | None = None,
    created_at=None,
):
    """直接走 repository 插消息（绕过 service 层 _deferred_persist）。"""
    from app.chat.history.repository import ainsert_message

    return await ainsert_message(
        enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
        message_uuid=message_uuid or f"msg-{uuid.uuid4().hex}",
        role=role, content_text=content_text,
        raw_payload=raw_payload, created_at=created_at,
    )


async def _ainsert_asset_row(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message_uuid: str | None,
    ref_count: int = 1,
    content: bytes | None = None,
    with_thumbs: bool = False,
) -> str:
    """直接构造一行 chat_assets（写文件 + DB 行），返 asset_id。

    用法：测试模拟「资产已绑定到某消息」的状态。
    """
    import secrets
    from app.chat.history.repository import ainsert_asset
    from app.chat.history.storage import build_asset_key, get_storage_backend

    content = content or _make_jpeg_bytes()
    sha = hashlib.sha256(content).hexdigest()
    asset_id = secrets.token_urlsafe(22)
    backend = get_storage_backend()
    key = build_asset_key(enterprise_id, user_id, sha, asset_id)
    await backend.put(key, content)

    # 可选缩略图（独立 asset 行，message_uuid 占位防 orphan GC）
    thumb_small = None
    thumb_large = None
    if with_thumbs:
        for tag, target in (("small", (20, 20)), ("large", (40, 40))):
            thumb_bytes = _make_jpeg_bytes(target)
            thumb_sha = hashlib.sha256(thumb_bytes).hexdigest()
            thumb_id = secrets.token_urlsafe(22)
            thumb_key = build_asset_key(enterprise_id, user_id, thumb_sha, thumb_id)
            await backend.put(thumb_key, thumb_bytes)
            await ainsert_asset({
                "id": thumb_id,
                "enterprise_id": enterprise_id,
                "user_id": user_id,
                "thread_id": thread_id,
                "message_uuid": f"_THUMB_{asset_id}",
                "sha256": thumb_sha,
                "mime": "image/jpeg",
                "size_bytes": len(thumb_bytes),
                "width": target[0],
                "height": target[1],
                "duration_ms": None,
                "thumb_small": None,
                "thumb_large": None,
                "ref_count": 1,
            })
            if tag == "small":
                thumb_small = thumb_id
            else:
                thumb_large = thumb_id

    await ainsert_asset({
        "id": asset_id,
        "enterprise_id": enterprise_id,
        "user_id": user_id,
        "thread_id": thread_id,
        "message_uuid": message_uuid,
        "sha256": sha,
        "mime": "image/jpeg",
        "size_bytes": len(content),
        "width": 50,
        "height": 50,
        "duration_ms": None,
        "thumb_small": thumb_small,
        "thumb_large": thumb_large,
        "ref_count": ref_count,
    })
    return asset_id


# ============ 测试用例 ============

async def test_ttl_disabled_when_zero():
    """chat_ttl_months=0 → GC 跳过，无删除。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-disable")
        tid = f"thread-disable-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="very old", created_at=old,
        )

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 0
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 0
            assert result["assets_deleted"] == 0
        finally:
            settings.chat_ttl_months = orig


async def test_ttl_deletes_only_aged_messages():
    """插 3 条（1 超龄 / 2 新），跑 GC → 仅删超龄那条。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_messages_by_thread

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-mixed")
        tid = f"thread-mixed-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="aged", created_at=old,
        )
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="fresh1",
        )
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="fresh2",
        )

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1, f"期望删 1 条，实际 {result}"
        finally:
            settings.chat_ttl_months = orig

        msgs, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 2
        contents = {m.content_text for m in msgs}
        assert contents == {"fresh1", "fresh2"}


async def test_ttl_cascades_assets_ref_count_zero():
    """超龄消息含 asset（ref_count=1）→ GC 后 chat_assets 行删 + 文件删。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_asset_by_id
    from app.chat.history.storage import build_asset_key, get_storage_backend

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-asset0")
        tid = f"thread-asset0-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        muuid = f"msg-{uuid.uuid4().hex}"
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, content_text="with asset",
            created_at=old,
        )
        asset_id = await _ainsert_asset_row(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, ref_count=1,
        )

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1
            assert result["assets_deleted"] == 1
        finally:
            settings.chat_ttl_months = orig

        # DB 行已删
        gone = await afetch_asset_by_id(enterprise_id=eid, asset_id=asset_id)
        assert gone is None, "asset DB 行应已删"

        # 文件已删
        backend = get_storage_backend()
        # SHA 已知（_make_jpeg_bytes 的 sha），重新算
        sha = hashlib.sha256(_make_jpeg_bytes()).hexdigest()
        key = build_asset_key(eid, uid, sha, asset_id)
        with pytest.raises(FileNotFoundError):
            await backend.get(key)


async def test_ttl_keeps_assets_with_other_refs():
    """超龄消息 + 另一未超龄消息共享 asset（ref_count=2）→ GC 后 ref_count=1，文件保留。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_asset_by_sha

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-shared")
        tid = f"thread-shared-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        muuid_old = f"msg-old-{uuid.uuid4().hex}"
        muuid_new = f"msg-new-{uuid.uuid4().hex}"
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid_old, content_text="aged",
            created_at=old,
        )
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid_new, content_text="fresh",
        )

        # 用同 sha + 不同 asset_id 测试「ref_count 共享」语义
        # 注：实际上 (enterprise_id, sha256) 是 UNIQUE，所以共享资产必须用同一行
        # 这里直接造 ref_count=2 的资产行 + 绑定到「超龄」消息（message_uuid=muuid_old）
        # 模拟场景：资产被两个消息引用，但因 UNIQUE 约束 DB 只有一行（ref_count=2）
        # 删超龄消息时 ref_count-=1 → 1，保留文件
        asset_id = await _ainsert_asset_row(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid_old, ref_count=2,
        )

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1
            assert result["assets_deleted"] == 0
            assert result["assets_kept"] == 1
        finally:
            settings.chat_ttl_months = orig

        # 资产仍存在，ref_count=1
        sha = hashlib.sha256(_make_jpeg_bytes()).hexdigest()
        asset = await afetch_asset_by_sha(enterprise_id=eid, sha256=sha)
        assert asset is not None
        assert asset.ref_count == 1


async def test_ttl_deletes_thumbnails_with_parent():
    """超龄消息含 asset + 两个缩略图 → GC 后缩略图行也删。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_asset_by_id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-thumb")
        tid = f"thread-thumb-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        muuid = f"msg-{uuid.uuid4().hex}"
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, content_text="with thumbs",
            created_at=old,
        )
        asset_id = await _ainsert_asset_row(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, ref_count=1, with_thumbs=True,
        )
        # 取缩略图 id 用于后续校验
        from app.chat.history.repository import afetch_asset_by_id as _af
        before = await _af(enterprise_id=eid, asset_id=asset_id)
        assert before is not None
        thumb_small_id = before.thumb_small
        thumb_large_id = before.thumb_large
        assert thumb_small_id and thumb_large_id

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1
            assert result["assets_deleted"] == 1
        finally:
            settings.chat_ttl_months = orig

        # 主资产 + 两个缩略图都删
        assert await _af(enterprise_id=eid, asset_id=asset_id) is None
        assert await _af(enterprise_id=eid, asset_id=thumb_small_id) is None
        assert await _af(enterprise_id=eid, asset_id=thumb_large_id) is None


async def test_ttl_respects_enterprise_isolation():
    """A 企业超龄消息 + B 企业新消息 → 仅删 A 的。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_messages_by_thread

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers_a, eid_a, uid_a = await _bootstrap(c, "ttl-iso-a")
        headers_b, eid_b, uid_b = await _bootstrap(c, "ttl-iso-b")
        assert eid_a != eid_b

        tid_a = f"thread-iso-a-{uuid.uuid4().hex[:8]}"
        tid_b = f"thread-iso-b-{uuid.uuid4().hex[:8]}"
        old = now_bj_naive() - timedelta(days=400)

        await _ainsert_message(
            enterprise_id=eid_a, user_id=uid_a, thread_id=tid_a,
            content_text="A aged", created_at=old,
        )
        await _ainsert_message(
            enterprise_id=eid_b, user_id=uid_b, thread_id=tid_b,
            content_text="B fresh", created_at=old,  # B 也超龄但跑 A 企业 GC
        )

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            # 仅跑 A 企业的 GC
            result = await adelete_expired_messages(enterprise_id=eid_a)
            assert result["messages"] == 1
        finally:
            settings.chat_ttl_months = orig

        # B 的消息不受影响
        msgs_b, total_b = await afetch_messages_by_thread(
            enterprise_id=eid_b, user_id=uid_b, thread_id=tid_b,
        )
        assert total_b == 1


async def test_ttl_partial_failure_isolation():
    """mock 资产删除抛异常 → 消息仍删（资产孤儿由后续 GC 兜底）。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history import repository as repo

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-fail")
        tid = f"thread-fail-{uuid.uuid4().hex[:8]}"

        old = now_bj_naive() - timedelta(days=400)
        muuid = f"msg-{uuid.uuid4().hex}"
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, content_text="fail asset",
            created_at=old,
        )
        await _ainsert_asset_row(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            message_uuid=muuid, ref_count=1,
        )

        # 让 adecrement_asset_ref 抛异常（模拟资产清理失败）
        orig_dec = repo.adecrement_asset_ref
        async def _boom(*args, **kwargs):
            raise RuntimeError("mocked fail")
        repo.adecrement_asset_ref = _boom  # type: ignore

        orig = settings.chat_ttl_months
        settings.chat_ttl_months = 6
        try:
            # 消息删除不应被资产失败阻塞
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1, "消息删除应不受资产失败影响"
            # 资产计数为 0（异常路径），但函数不抛
            assert result["assets_deleted"] == 0
        finally:
            settings.chat_ttl_months = orig
            repo.adecrement_asset_ref = orig_dec  # type: ignore


async def test_ttl_empty_session_cleanup_disabled_by_default():
    """session 所有消息超龄，chat_ttl_delete_empty_session=False（默认）→ session 行保留。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_session
    from app.chat.history.legacy import _upsert_session_index

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-empty-off")
        tid = f"thread-empty-off-{uuid.uuid4().hex[:8]}"

        # 必须先建 session 行（_upsert_session_index 写 chat_sessions）
        await _upsert_session_index(
            thread_id=tid, enterprise_id=eid, user_id=uid,
            user_msg="aged", assistant_msg="resp",
        )
        old = now_bj_naive() - timedelta(days=400)
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="aged", created_at=old,
        )

        orig = settings.chat_ttl_months
        orig_del_empty = settings.chat_ttl_delete_empty_session
        settings.chat_ttl_months = 6
        settings.chat_ttl_delete_empty_session = False
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1
            assert result["sessions_deleted"] == 0
        finally:
            settings.chat_ttl_months = orig
            settings.chat_ttl_delete_empty_session = orig_del_empty

        sess = await afetch_session(enterprise_id=eid, user_id=uid, thread_id=tid)
        assert sess is not None, "session 行应保留"


async def test_ttl_empty_session_cleanup_when_enabled():
    """session 所有消息超龄 + chat_ttl_delete_empty_session=True → session 行删。"""
    from app.main import app
    from app.chat.history.service import adelete_expired_messages
    from app.chat.history.repository import afetch_session
    from app.chat.history.legacy import _upsert_session_index

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30) as c:
        headers, eid, uid = await _bootstrap(c, "ttl-empty-on")
        tid = f"thread-empty-on-{uuid.uuid4().hex[:8]}"

        await _upsert_session_index(
            thread_id=tid, enterprise_id=eid, user_id=uid,
            user_msg="aged", assistant_msg="resp",
        )
        old = now_bj_naive() - timedelta(days=400)
        await _ainsert_message(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            content_text="aged", created_at=old,
        )

        orig = settings.chat_ttl_months
        orig_del_empty = settings.chat_ttl_delete_empty_session
        settings.chat_ttl_months = 6
        settings.chat_ttl_delete_empty_session = True
        try:
            result = await adelete_expired_messages(enterprise_id=eid)
            assert result["messages"] == 1
            assert result["sessions_deleted"] == 1
        finally:
            settings.chat_ttl_months = orig
            settings.chat_ttl_delete_empty_session = orig_del_empty

        sess = await afetch_session(enterprise_id=eid, user_id=uid, thread_id=tid)
        assert sess is None, "session 行应已删"


async def test_ttl_gc_loop_can_be_cancelled():
    """启动 _chat_ttl_gc_loop task → cancel → 不抛异常退出。"""
    from app.core.lifespan import _chat_ttl_gc_loop

    # 立即 cancel（不等 120s 启动延迟）
    task = asyncio.create_task(_chat_ttl_gc_loop())
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass  # 期望行为
    except Exception as e:
        pytest.fail(f"_chat_ttl_gc_loop 被 cancel 时不应抛 {type(e).__name__}: {e}")
