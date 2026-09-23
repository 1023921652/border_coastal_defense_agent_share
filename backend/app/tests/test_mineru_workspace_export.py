"""工作空间导出（category / folder zip）测试。

覆盖：
- 导出空 category → 200 + application/zip + manifest.json 内 documents=[]
- 导出空 folder → 同上
- 跨租户 category → 404
- 跨租户 folder → 404
- 文档超过 100 → 400（略，依赖大规模 seed）

策略：用 io.BytesIO 解 zip；不依赖磁盘文件。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from httpx import ASGITransport, AsyncClient


def _make_auth_ctx(tenant_id: int = 1, user_id: int = 1):
    from app.auth.deps import AuthContext
    return AuthContext(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["owner"],
        scopes=[
            "enterprise:read", "user:read", "role:read", "member:read",
            "defense:read", "defense:assess", "zone:read", "target:read",
            "device:read", "assessment:read",
        ],
        jti=f"test-jti-{tenant_id}-{user_id}",
        exp=9999999999,
    )


@pytest.fixture
async def app_client():
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    class _W:
        def __init__(self, c: AsyncClient):
            self._c = c

        def __getattr__(self, n):
            return getattr(self._c, n)

        def use_tenant(self, tenant_id: int, user_id: int = 1):
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
            yield _W(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def clean_workspace():
    from sqlalchemy import delete
    from app.agent.rag.mineru_rag.models import (
        MineruCategory, MineruDocument, MineruFolder,
    )
    from app.db.mysql.session import async_session_factory

    async def _purge():
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(delete(MineruDocument))
                await s.execute(delete(MineruFolder))
                await s.execute(delete(MineruCategory))

    await _purge()
    yield
    await _purge()


def _parse_zip(content: bytes) -> dict[str, bytes]:
    """解 zip；返 {name: bytes}。"""
    buf = io.BytesIO(content)
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(buf, "r") as zf:
        for info in zf.infolist():
            out[info.filename] = zf.read(info.filename)
    return out


# ==========================================
# category 导出
# ==========================================
class TestExportCategory:
    async def test_export_empty_category(self, app_client, clean_workspace):
        """空知识库导出 → 200 + zip + manifest.json documents=[]。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "导出库"},
        )
        assert r.status_code == 201
        cat_id = r.json()["id"]

        r = await app_client.get(f"/v1/mineru_rag/categories/{cat_id}/export")
        assert r.status_code == 200, r.text
        assert "application/zip" in r.headers.get("content-type", "")
        files = _parse_zip(r.content)
        assert "manifest.json" in files
        manifest = json.loads(files["manifest.json"])
        assert manifest["documents"] == []
        assert manifest["category"]["id"] == cat_id

    async def test_export_cross_tenant_returns_404(
        self, app_client, clean_workspace,
    ):
        """eid=1 建 category；eid=2 导出 → 404。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "机密"},
        )
        cat_id = r.json()["id"]

        app_client.use_tenant(2)
        r = await app_client.get(f"/v1/mineru_rag/categories/{cat_id}/export")
        assert r.status_code == 404


# ==========================================
# folder 导出
# ==========================================
class TestExportFolder:
    async def test_export_empty_folder(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "文件夹导出库"},
        )
        cat_id = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "empty_folder"},
        )
        folder_id = r.json()["id"]

        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}/export")
        assert r.status_code == 200, r.text
        files = _parse_zip(r.content)
        manifest = json.loads(files["manifest.json"])
        assert manifest["documents"] == []
        assert manifest["folder"]["id"] == folder_id

    async def test_export_cross_tenant_folder_returns_404(
        self, app_client, clean_workspace,
    ):
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "跨租户"},
        )
        cat_id = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "secret_folder"},
        )
        folder_id = r.json()["id"]

        app_client.use_tenant(2)
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}/export")
        assert r.status_code == 404
