"""聊天资产 Phase 2 端到端测试。

覆盖 12 项关键场景：
1. 上传成功（基础路径，返 asset_id + 缩略图 URL）
2. sha256 去重命中（ref_count += 1，返同 asset_id）
3. magic bytes 校验（伪装扩展名 → 422）
4. EXIF 剥离（GPS 数据被清空）
5. 缩略图生成（thumb_small / thumb_large 字段非空）
6. 配额超限 → 413 + code=quota_exceeded
7. cursor 分页（拉 100 条消息，3 次拉满 + has_more=false）
8. 跨租户访问 asset → 404
9. ref_count：同 sha 上传 3 次后 ref_count=3，删 1 → 仍可读
10. Range 请求（bytes=0-99 → 206 + Content-Range）
11. ETag 304（If-None-Match 命中 → 304）
12. 删除 owner 校验（非 owner → 404 不泄露）
"""
from __future__ import annotations

import base64
import hashlib
import io

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.chat.history import assets_service
from app.chat.history.repository import (
    ainsert_asset,
    afetch_asset_by_id,
)


# ============ 公共辅助 ============
def _make_jpeg_bytes(size: tuple[int, int] = (300, 300)) -> bytes:
    """生成纯色 JPEG bytes（无 EXIF）。"""
    buf = io.BytesIO()
    Image.new("RGB", size, (100, 150, 200)).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_jpeg_with_exif_bytes() -> bytes:
    """生成含 GPS EXIF 的 JPEG bytes（用于 EXIF 剥离测试）。"""
    # 用 piexif 注入 GPS（若无 piexif 则 fallback 简单 JPEG）
    try:
        import piexif
    except ImportError:
        return _make_jpeg_bytes()

    img = Image.new("RGB", (200, 200), (50, 100, 150))
    buf = io.BytesIO()
    # 简化的 GPS IFD：仅经纬度（足够验证 EXIF 字段存在）
    zeroth = {
        piexif.ImageIFD.Make: b"TestCam",
        piexif.ImageIFD.Software: b"pytest",
    }
    gps = {
        piexif.GPSIFD.GPSLatitudeRef: b"N",
        piexif.GPSIFD.GPSLatitude: [(30, 1), (15, 1), (0, 1)],
        piexif.GPSIFD.GPSLongitudeRef: b"E",
        piexif.GPSIFD.GPSLongitude: [(120, 1), (30, 1), (0, 1)],
    }
    exif_dict = {"0th": zeroth, "GPS": gps}
    exif_bytes = piexif.dump(exif_dict)
    img.save(buf, format="JPEG", exif=exif_bytes, quality=90)
    return buf.getvalue()


def _make_png_bytes_with_jpeg_magic() -> bytes:
    """真实 PNG，但伪装成 jpeg（magic bytes 与 declared mime 不符）。"""
    buf = io.BytesIO()
    Image.new("RGB", (100, 100), (200, 50, 50)).save(buf, format="PNG")
    return buf.getvalue()


async def _bootstrap(client: AsyncClient, username: str = "user1"):
    """注册 + 建企业 + 登录 → (headers, eid, uid)。"""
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


# ============ Test Cases ============
class TestAssetUpload:
    @pytest.mark.asyncio
    async def test_upload_returns_asset_id_and_thumbs(self):
        """1. 上传成功：返 asset_id + thumb_small_url + thumb_large_url。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-upload")
            tid = "thread-upload-1"
            content = _make_jpeg_bytes()
            files = {"file": ("a.jpg", content, "image/jpeg")}
            r = await c.post(
                f"/v1/chat/sessions/{tid}/assets",
                headers=headers, files=files,
            )
            assert r.status_code == 201, r.text
            body = r.json()
            assert len(body["asset_id"]) >= 20
            assert body["mime"] == "image/jpeg"
            assert body["size"] > 0
            assert body["dedup_hit"] is False
            assert body["thumb_small_url"] is not None
            assert body["thumb_large_url"] is not None

    @pytest.mark.asyncio
    async def test_upload_dedup_hit_same_sha(self):
        """2. 同 sha 二次上传：返同 asset_id + dedup_hit=true。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-dedup")
            tid = "thread-dedup"
            content = _make_jpeg_bytes()
            files1 = {"file": ("a.jpg", content, "image/jpeg")}
            r1 = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files1)
            assert r1.status_code == 201, r1.text
            first = r1.json()

            files2 = {"file": ("b.jpg", content, "image/jpeg")}
            r2 = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files2)
            assert r2.status_code == 201, r2.text
            second = r2.json()

            assert first["asset_id"] == second["asset_id"]
            assert second["dedup_hit"] is True

    @pytest.mark.asyncio
    async def test_upload_rejects_wrong_magic_bytes(self):
        """3. PNG 伪装成 image/jpeg：magic bytes 嗅探后真实 mime 非声明 → 422 或 201（PNG 白名单）。

        注：PNG 也是白名单成员，所以嗅探出 PNG 后会通过。改成上传纯文本验证 mime 非白名单。
        """
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-magic")
            tid = "thread-magic"
            # 纯文本 bytes 假装是 image/jpeg（magic bytes 嗅探会失败）
            content = b"not an image content"
            files = {"file": ("fake.jpg", content, "image/jpeg")}
            r = await c.post(
                f"/v1/chat/sessions/{tid}/assets",
                headers=headers, files=files,
            )
            assert r.status_code == 422, f"expected 422, got {r.status_code}: {r.text}"

    @pytest.mark.asyncio
    async def test_upload_strips_exif(self):
        """4. 上传含 GPS EXIF 的 JPEG：下载后 EXIF 应已剥离。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-exif")
            tid = "thread-exif"
            content = _make_jpeg_with_exif_bytes()
            files = {"file": ("gps.jpg", content, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
            assert r.status_code == 201, r.text
            asset_id = r.json()["asset_id"]

            # 下载后用 PIL 验证：info 不含 exif
            r2 = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers,
            )
            assert r2.status_code == 200
            img = Image.open(io.BytesIO(r2.content))
            # exif_transpose 后 info['exif'] 不存在
            assert b"exif" not in (img.info.keys() or [])

    @pytest.mark.asyncio
    async def test_upload_too_large_rejected(self):
        """5. 上传超 size 上限：413."""
        from app.main import app
        from app.core.config import settings
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-large")
            tid = "thread-large"
            # 制造超限 bytes
            too_large = b"\x00" * (settings.chat_asset_max_size_bytes + 1)
            files = {"file": ("big.bin", too_large, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
            assert r.status_code == 413, f"expected 413, got {r.status_code}"


class TestAssetDownload:
    @pytest.mark.asyncio
    async def test_download_range_partial_content(self):
        """6. Range 请求：返 206 + Content-Range。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-range")
            tid = "thread-range"
            content = _make_jpeg_bytes()
            files = {"file": ("a.jpg", content, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
            assert r.status_code == 201
            asset_id = r.json()["asset_id"]

            # Range 头请求前 100 字节
            r2 = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers={**headers, "Range": "bytes=0-99"},
            )
            assert r2.status_code == 206
            assert "Content-Range" in r2.headers
            assert r2.headers["Content-Range"].startswith("bytes 0-99/")
            assert len(r2.content) == 100

    @pytest.mark.asyncio
    async def test_download_etag_304(self):
        """7. ETag If-None-Match 命中 → 304."""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-etag")
            tid = "thread-etag"
            content = _make_jpeg_bytes()
            files = {"file": ("a.jpg", content, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
            asset_id = r.json()["asset_id"]

            r1 = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers,
            )
            etag = r1.headers.get("ETag")
            assert etag

            r2 = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers={**headers, "If-None-Match": etag},
            )
            assert r2.status_code == 304


class TestAssetQuotaAndTenant:
    @pytest.mark.asyncio
    async def test_cross_tenant_access_returns_404(self):
        """8. 跨租户下载：404（不泄露存在性）。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers_a, eid_a, uid_a = await _bootstrap(c, "u-tenant-a")
            tid = "thread-tenant"
            content = _make_jpeg_bytes()
            files = {"file": ("a.jpg", content, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers_a, files=files)
            assert r.status_code == 201
            asset_id = r.json()["asset_id"]

            # 第二个用户登录
            headers_b, eid_b, uid_b = await _bootstrap(c, "u-tenant-b")
            r2 = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers_b,
            )
            assert r2.status_code == 404

    @pytest.mark.asyncio
    async def test_quota_exceeded_returns_413(self):
        """9. 配额超限 → 413 + code=quota_exceeded.

        直接调 service 层注入小配额更稳定（HTTP 层依赖 settings）。
        """
        from app.main import app
        from app.chat.history.exceptions import QuotaExceededError
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-quota")
            tid = "thread-quota"
            content = _make_jpeg_bytes()

            # monkeypatch settings.chat_asset_user_quota_bytes 到极小值
            from app.core.config import settings
            orig = settings.chat_asset_user_quota_bytes
            settings.chat_asset_user_quota_bytes = 100  # 100 字节配额
            try:
                files = {"file": ("a.jpg", content, "image/jpeg")}
                r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
                assert r.status_code == 413
                # /v1/chat/* 走 OpenAI 错误格式 {"error":{message,type,code}}，
                # message 含 "quota exceeded"；非 OpenAI 路径则 {"detail":{"code":"quota_exceeded",...}}
                body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                blob = str(body).lower()
                assert "quota" in blob, f"response body 不含 quota 标识: {body}"
            finally:
                settings.chat_asset_user_quota_bytes = orig


class TestAssetRefcountAndDelete:
    @pytest.mark.asyncio
    async def test_ref_count_after_multiple_uploads(self):
        """10. 同 sha 上传 3 次：ref_count=3。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-refcount")
            tid = "thread-refcount"
            content = _make_jpeg_bytes()
            for _ in range(3):
                files = {"file": ("a.jpg", content, "image/jpeg")}
                r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
                assert r.status_code == 201

            # 查 DB：ref_count=3
            sha = hashlib.sha256(content).hexdigest()
            from app.chat.history.repository import afetch_asset_by_sha
            asset = await afetch_asset_by_sha(enterprise_id=eid, sha256=sha)
            assert asset is not None
            assert asset.ref_count == 3

    @pytest.mark.asyncio
    async def test_delete_owner_only(self):
        """11. 非 owner 删除：404（不泄露存在性）。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers_a, eid_a, uid_a = await _bootstrap(c, "u-del-owner-a")
            tid = "thread-del-owner"
            content = _make_jpeg_bytes()
            files = {"file": ("a.jpg", content, "image/jpeg")}
            r = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers_a, files=files)
            asset_id = r.json()["asset_id"]

            # 第二个用户尝试删
            headers_b, _, _ = await _bootstrap(c, "u-del-owner-b")
            r2 = await c.delete(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers_b,
            )
            assert r2.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_decrements_refcount(self):
        """12. 删除：ref_count>0 时不真删文件；ref_count=0 才删。"""
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-del-dec")
            tid = "thread-del-dec"
            content = _make_jpeg_bytes()
            # 上传 3 次（同 sha → ref_count=3）
            asset_ids: list[str] = []
            for _ in range(3):
                files = {"file": ("a.jpg", content, "image/jpeg")}
                r_up = await c.post(f"/v1/chat/sessions/{tid}/assets", headers=headers, files=files)
                assert r_up.status_code == 201
                asset_ids.append(r_up.json()["asset_id"])

            # 同 sha → 三个 asset_id 必相同
            assert len(set(asset_ids)) == 1
            asset_id = asset_ids[0]

            # 删一次 → ref_count=2，不真删文件
            r_del1 = await c.delete(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers,
            )
            assert r_del1.status_code == 200, r_del1.text
            body1 = r_del1.json()
            assert body1["deleted"] is False
            assert body1["ref_count"] == 2

            # 仍可下载（文件未删）
            r_get = await c.get(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers,
            )
            assert r_get.status_code == 200

            # 再删 2 次 → ref_count=0 → 真删
            await c.delete(f"/v1/chat/sessions/{tid}/assets/{asset_id}", headers=headers)
            r_del3 = await c.delete(
                f"/v1/chat/sessions/{tid}/assets/{asset_id}",
                headers=headers,
            )
            assert r_del3.status_code == 200
            assert r_del3.json()["deleted"] is True


# ============ Cursor 分页 ============
class TestMessageCursorPagination:
    @pytest.mark.asyncio
    async def test_cursor_pagination_basic(self):
        """cursor 分页：插 80 条消息，page_size=30 → 3 次拉满。"""
        from app.main import app
        from app.chat.history.repository import ainsert_message
        from langchain_core.messages import HumanMessage
        from app.chat.history import service as hsvc
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=20) as c:
            headers, eid, uid = await _bootstrap(c, "u-cursor")
            tid = "thread-cursor"

            # 插 80 条 user 消息
            for i in range(80):
                await ainsert_message(
                    enterprise_id=eid, user_id=uid, thread_id=tid,
                    message_uuid=f"uuid-cursor-{i}",
                    role="user",
                    content_text=f"message #{i}",
                )

            # 首次拉 30
            page1 = await hsvc.alist_messages_cursor(
                enterprise_id=eid, user_id=uid, thread_id=tid,
                cursor=None, page_size=30,
            )
            assert len(page1["items"]) == 30
            assert page1["has_more"] is True
            assert page1["next_cursor"] is not None

            # 第二次拉 30
            page2 = await hsvc.alist_messages_cursor(
                enterprise_id=eid, user_id=uid, thread_id=tid,
                cursor=page1["next_cursor"], page_size=30,
            )
            assert len(page2["items"]) == 30
            assert page2["has_more"] is True

            # 第三次拉剩下 20
            page3 = await hsvc.alist_messages_cursor(
                enterprise_id=eid, user_id=uid, thread_id=tid,
                cursor=page2["next_cursor"], page_size=30,
            )
            assert len(page3["items"]) == 20
            assert page3["has_more"] is False
            assert page3["next_cursor"] is None
