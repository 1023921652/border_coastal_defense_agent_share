"""工作空间可见性（visibility）+ 跨租户零泄露测试。

覆盖：
- private category：仅 owner 可见，同企业其他用户不可见
- public category：同企业全员可见
- seed-defaults 强制 visibility=public + owner_user_id=NULL
- 跨租户访问 private / public 都看不到
- folder visibility 同语义
"""
from __future__ import annotations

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
        async with AsyncClient(transport=transport, base_url="http://test", timeout=10) as c:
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


# ==========================================
# Category visibility
# ==========================================
class TestCategoryVisibility:
    async def test_private_category_invisible_to_others(
        self, app_client, clean_workspace,
    ):
        """user_a 建的 private category，同企业 user_b 看不到。"""
        # user_a (eid=1, uid=10) 建 private category
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "我的私有",
                "visibility": "private",
            },
        )
        assert r.status_code == 201
        cat_id = r.json()["id"]
        assert r.json()["visibility"] == "private"
        assert r.json()["owner_user_id"] == 10

        # user_b (eid=1, uid=20) list 看不到
        app_client.use_tenant(1, user_id=20)
        r = await app_client.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        assert all(c["id"] != cat_id for c in r.json())

        # 切回 user_a 仍可见
        app_client.use_tenant(1, user_id=10)
        r = await app_client.get("/v1/mineru_rag/categories")
        assert any(c["id"] == cat_id for c in r.json())

    async def test_public_category_visible_to_all_in_enterprise(
        self, app_client, clean_workspace,
    ):
        """user_a 建的 public category，同企业 user_b 也能看到。"""
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "全员共享",
                "visibility": "public",
            },
        )
        assert r.status_code == 201
        cat_id = r.json()["id"]

        # user_b (同企业不同 user) 可见
        app_client.use_tenant(1, user_id=20)
        r = await app_client.get("/v1/mineru_rag/categories")
        assert any(c["id"] == cat_id for c in r.json())

        # 跨企业 user_c (eid=2) 仍不可见
        app_client.use_tenant(2, user_id=30)
        r = await app_client.get("/v1/mineru_rag/categories")
        assert all(c["id"] != cat_id for c in r.json())

    async def test_default_visibility_is_private(
        self, app_client, clean_workspace,
    ):
        """不传 visibility 时默认 private。"""
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "默认"},
        )
        assert r.status_code == 201
        assert r.json()["visibility"] == "private"


# ==========================================
# seed-defaults 强制 public
# ==========================================
class TestSeedDefaultsVisibility:
    async def test_seed_creates_public_categories(
        self, app_client, clean_workspace,
    ):
        """seed-defaults 建的 3 个公共库必须 visibility=public + owner=NULL。"""
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post("/v1/mineru_rag/categories/seed-defaults")
        assert r.status_code == 200
        assert len(r.json()["created"]) == 3

        r = await app_client.get("/v1/mineru_rag/categories")
        items = r.json()
        for c in items:
            assert c["visibility"] == "public"
            assert c["owner_user_id"] is None


# ==========================================
# Folder visibility（同语义）
# ==========================================
class TestFolderVisibility:
    async def test_folder_inherits_private_category_visibility(
        self, app_client, clean_workspace,
    ):
        """user_a private category 下建 folder → folder 自动 private；
        user_b 看不到 category，更看不到 folder（继承语义）。"""
        # user_a 建 private category
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "私有可视性测试库",
                "visibility": "private",
            },
        )
        cat_id = r.json()["id"]

        # 不传 visibility，folder 应自动继承 category 的 private
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "inherited_folder"},
        )
        assert r.status_code == 201
        folder = r.json()
        assert folder["visibility"] == "private"  # 继承

        # user_b 看不到 category（private），list folders 应 404
        app_client.use_tenant(1, user_id=20)
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert r.status_code == 404

        # user_a 自己仍能看到
        app_client.use_tenant(1, user_id=10)
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert any(f["id"] == folder["id"] for f in r.json())

    async def test_folder_inherits_public_category_visibility(
        self, app_client, clean_workspace,
    ):
        """user_a public category 下建 folder → folder 自动 public；
        user_b 可见。验证 cascade：改 category 为 private 后 folder 同步 private。"""
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "公开可视性测试库",
                "visibility": "public",
            },
        )
        cat_id = r.json()["id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "inherited_pub_folder"},
        )
        folder = r.json()
        assert folder["visibility"] == "public"  # 继承

        # user_b 可见
        app_client.use_tenant(1, user_id=20)
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert any(f["id"] == folder["id"] for f in r.json())

        # user_a 改 category 为 private → cascade 同步 folder
        app_client.use_tenant(1, user_id=10)
        r = await app_client.patch(
            f"/v1/mineru_rag/categories/{cat_id}",
            json={"visibility": "private"},
        )
        assert r.status_code == 200

        # user_b 现在看不到 category 和 folder
        app_client.use_tenant(1, user_id=20)
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert r.status_code == 404

        # user_a 仍能看到，且 folder.visibility 已 cascade 为 private
        app_client.use_tenant(1, user_id=10)
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder['id']}")
        assert r.json()["visibility"] == "private"  # cascade 生效
