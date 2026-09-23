"""工作空间文件夹（Folder）CRUD + 1 层嵌套 + 跨租户隔离测试。

覆盖：
- 创建 / 列表 / 详情 / 改 / 删
- 同 (eid, cat, parent, name) 冲突 → 409
- parent_folder_id 嵌套超 1 层 → 400
- parent_folder_id 不属于目标 category → 400
- 删 folder：旗下文档 folder_id 自动 SET NULL（回退到知识库根）
- 跨租户访问 folder → 404

策略：进程内 ASGI + dependency_overrides 切 tenant；repository 走真 MySQL（dev 自动建表）。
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
    """每个测试前后清 mineru_folders + mineru_documents + mineru_categories。"""
    from sqlalchemy import delete
    from app.agent.rag.mineru_rag.models import (
        MineruCategory, MineruDocument, MineruFolder,
    )
    from app.db.mysql.session import async_session_factory

    async def _purge():
        async with async_session_factory() as s:
            async with s.begin():
                # 顺序：先文档（FK→folder/category），再 folder（self FK + FK→cat），再 cat
                await s.execute(delete(MineruDocument))
                await s.execute(delete(MineruFolder))
                await s.execute(delete(MineruCategory))

    await _purge()
    yield
    await _purge()


@pytest.fixture
async def seed_category(app_client, clean_workspace):
    """建一个 category 返 {id, code}；默认 visibility=private, owner=当前 user。"""
    app_client.use_tenant(1)
    r = await app_client.post(
        "/v1/mineru_rag/categories",
        json={"name": "测试库"},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ==========================================
# Folder CRUD
# ==========================================
class TestFolderCRUD:
    async def test_create_then_list_then_get_then_delete(
        self, app_client, seed_category,
    ):
        cat_id = seed_category["id"]

        # create（根级 folder）
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_id,
                "parent_folder_id": None,
                "name": "folder_a",
            },
        )
        assert r.status_code == 201, r.text
        folder = r.json()
        assert folder["name"] == "folder_a"
        assert folder["category_id"] == cat_id
        assert folder["parent_folder_id"] is None
        # folder 继承父 category 的 visibility（seed_category 默认 private）
        assert folder["visibility"] == "private"
        folder_id = folder["id"]

        # list（按 category_id + parent_folder_id=None）
        r = await app_client.get(
            f"/v1/mineru_rag/folders?category_id={cat_id}",
        )
        assert r.status_code == 200
        items = r.json()
        assert any(f["id"] == folder_id for f in items)

        # get
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 200
        assert r.json()["id"] == folder_id

        # patch（仅改名；visibility 已不可单独改）
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{folder_id}",
            json={"name": "folder_a_renamed"},
        )
        assert r.status_code == 200
        assert r.json()["name"] == "folder_a_renamed"
        # visibility 保持继承值（private）
        assert r.json()["visibility"] == "private"

        # delete
        r = await app_client.delete(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 200
        assert r.json()["deleted"] is True

        # 删后 get → 404
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 404

    async def test_create_duplicate_name_returns_409(
        self, app_client, seed_category,
    ):
        cat_id = seed_category["id"]
        body = {"category_id": cat_id, "name": "dup_folder"}

        r1 = await app_client.post("/v1/mineru_rag/folders", json=body)
        assert r1.status_code == 201

        r2 = await app_client.post("/v1/mineru_rag/folders", json=body)
        assert r2.status_code == 409


# ==========================================
# 1 层嵌套约束
# ==========================================
class TestFolderNesting:
    async def test_two_level_nesting_rejected(
        self, app_client, seed_category,
    ):
        """parent_folder_id 自己已是子文件夹时，再创建子文件夹 → 400。"""
        cat_id = seed_category["id"]

        # 根 folder
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root_folder"},
        )
        assert r.status_code == 201
        root_id = r.json()["id"]

        # 在 root 下建 sub folder（合法，1 层嵌套）
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_id,
                "parent_folder_id": root_id,
                "name": "sub_folder",
            },
        )
        assert r.status_code == 201
        sub_id = r.json()["id"]

        # 在 sub 下再建 subsub → 应被拒（嵌套超 1 层）
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_id,
                "parent_folder_id": sub_id,
                "name": "sub_sub_folder",
            },
        )
        assert r.status_code == 400

    async def test_parent_from_other_category_rejected(
        self, app_client, seed_category,
    ):
        """parent_folder_id 属于其他 category → 400。"""
        cat_a = seed_category["id"]
        # 建第二个 category
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "库B"},
        )
        assert r.status_code == 201
        cat_b = r.json()["id"]

        # 在 cat_a 下建 folder
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_a, "name": "folder_in_a"},
        )
        assert r.status_code == 201
        folder_in_a = r.json()["id"]

        # 在 cat_b 下建 folder，parent 指向 cat_a 的 folder → 400
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_b,
                "parent_folder_id": folder_in_a,
                "name": "cross_cat_sub",
            },
        )
        assert r.status_code == 400


# ==========================================
# 跨租户隔离
# ==========================================
class TestFolderTenantIsolation:
    async def test_cross_tenant_folder_returns_404(self, app_client, clean_workspace):
        """eid=1 建的 folder，eid=2 直接访问 / patch / delete 全部 404。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "机密库"},
        )
        assert r.status_code == 201
        cat_id_eid1 = r.json()["id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id_eid1, "name": "secret_folder"},
        )
        assert r.status_code == 201
        folder_id = r.json()["id"]

        # 切到 eid=2
        app_client.use_tenant(2)
        # get → 404
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 404
        # patch → 404
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{folder_id}",
            json={"name": "偷改"},
        )
        assert r.status_code == 404
        # delete → 404
        r = await app_client.delete(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 404
        # list 拿不到
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id_eid1}")
        # category 跨租户也 404（service 内抛 _CategoryNotFoundError → 404）
        assert r.status_code == 404


# ==========================================
# 删除 cascade / SET NULL 行为
# ==========================================
class TestFolderDeletion:
    async def test_delete_root_cascades_to_sub(
        self, app_client, seed_category,
    ):
        """删根 folder → 子 folder CASCADE 删除。"""
        cat_id = seed_category["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root"},
        )
        root_id = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_id,
                "parent_folder_id": root_id,
                "name": "sub",
            },
        )
        sub_id = r.json()["id"]

        # 删根
        r = await app_client.delete(f"/v1/mineru_rag/folders/{root_id}")
        assert r.status_code == 200

        # 子也消失
        r = await app_client.get(f"/v1/mineru_rag/folders/{sub_id}")
        assert r.status_code == 404
