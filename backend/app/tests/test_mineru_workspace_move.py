"""工作空间文档移动（folder + category）测试。

覆盖：
- 单文档移动到 folder（合法）
- 单文档移到知识库根（folder_id=None）
- 批量移动
- folder 不属于 target_category → 400
- 跨租户文档 → 404
- 跨租户 folder → 404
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


async def _seed_doc_direct(*, enterprise_id: int, document_id: int, title: str, category_id=None, folder_id=None) -> None:
    """绕过 ingest，直接 INSERT 一行 MineruDocument 供移动测试用。"""
    from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
    await repo_mysql.aupsert_document(
        enterprise_id=enterprise_id,
        document_id=document_id,
        document_title=title,
        category_id=category_id,
        folder_id=folder_id,
        chapter_count=1,
    )


@pytest.fixture
async def seed_setup(app_client, clean_workspace):
    """建一个 category + 一个 folder + 一篇文档；返 {cat_id, folder_id, doc_id}。"""
    app_client.use_tenant(1)
    r = await app_client.post(
        "/v1/mineru_rag/categories",
        json={"name": "移动测试库"},
    )
    cat_id = r.json()["id"]

    r = await app_client.post(
        "/v1/mineru_rag/folders",
        json={"category_id": cat_id, "name": "target_folder"},
    )
    folder_id = r.json()["id"]

    doc_id = 1234567890
    await _seed_doc_direct(
        enterprise_id=1, document_id=doc_id, title="测试文档", category_id=cat_id,
    )
    return {"cat_id": cat_id, "folder_id": folder_id, "doc_id": doc_id}


# ==========================================
# 单文档移动
# ==========================================
class TestMoveSingle:
    async def test_move_to_folder(self, app_client, seed_setup):
        s = seed_setup
        r = await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={
                "folder_id": s["folder_id"],
                "target_category_id": s["cat_id"],
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["updated"] is True
        assert body["folder_id"] == s["folder_id"]

    async def test_move_to_root(self, app_client, seed_setup):
        """folder_id=None：从 folder 移到知识库根。"""
        s = seed_setup
        # 先把文档移进 folder
        await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={
                "folder_id": s["folder_id"],
                "target_category_id": s["cat_id"],
            },
        )
        # 再移回根
        r = await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={"folder_id": None, "target_category_id": s["cat_id"]},
        )
        assert r.status_code == 200
        assert r.json()["folder_id"] is None

    async def test_folder_from_other_category_returns_400(
        self, app_client, seed_setup,
    ):
        """folder 不属于 target_category → 400。"""
        s = seed_setup
        # 建第二个 category + folder
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "另一库"},
        )
        other_cat_id = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": other_cat_id, "name": "other_folder"},
        )
        other_folder_id = r.json()["id"]

        # 把文档移到 other_folder 但 target_category 传原 cat → 400
        r = await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={
                "folder_id": other_folder_id,
                "target_category_id": s["cat_id"],
            },
        )
        assert r.status_code == 400

    async def test_cross_tenant_document_returns_404(
        self, app_client, seed_setup,
    ):
        """eid=2 移 eid=1 的文档 → 404。"""
        s = seed_setup
        app_client.use_tenant(2)
        r = await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={
                "folder_id": None,
                "target_category_id": s["cat_id"],
            },
        )
        assert r.status_code == 404


# ==========================================
# 文件夹跨分类移动
# ==========================================
class TestMoveFolder:
    async def _seed_folder_tree(self, app_client, seed_setup):
        """在 seed_setup 基础上建子文件夹 + 把文档挂进去；返补充 id。"""
        s = seed_setup
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": s["cat_id"], "name": "sub_folder",
                  "parent_folder_id": s["folder_id"]},
        )
        assert r.status_code == 201, r.text
        sub_folder_id = r.json()["id"]
        # 文档挂到子文件夹下（验证级联 category 同步时 folder_id 不变）
        r = await app_client.patch(
            f"/v1/mineru_rag/documents/{s['doc_id']}/folder",
            json={"folder_id": sub_folder_id, "target_category_id": s["cat_id"]},
        )
        assert r.status_code == 200, r.text
        return {"sub_folder_id": sub_folder_id}

    async def _fetch_folder_row(self, folder_id: int):
        from sqlalchemy import select
        from app.agent.rag.mineru_rag.models import MineruFolder
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            return (await s.execute(
                select(MineruFolder).where(MineruFolder.id == folder_id)
            )).scalar_one_or_none()

    async def _fetch_doc_row(self, document_id: int):
        from sqlalchemy import select
        from app.agent.rag.mineru_rag.models import MineruDocument
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            return (await s.execute(
                select(MineruDocument).where(
                    MineruDocument.document_id == document_id)
            )).scalar_one_or_none()

    async def test_move_folder_to_other_category_root(
        self, app_client, seed_setup,
    ):
        """跨分类移动：自身+子文件夹+文档 category_id 级联；folder_id 不变；
        自身 parent 置 NULL；visibility/owner 继承目标分类。"""
        s = seed_setup
        extra = await self._seed_folder_tree(app_client, seed_setup)
        # 目标分类建成 private，验证 visibility 继承
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "目标库", "visibility": "private"},
        )
        cat2 = r.json()["id"]

        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{s['folder_id']}/category",
            json={"target_category_id": cat2},
        )
        assert r.status_code == 200, r.text
        assert r.json()["updated"] is True

        f_row = await self._fetch_folder_row(s["folder_id"])
        assert f_row.category_id == cat2
        assert f_row.parent_folder_id is None
        assert f_row.visibility == "private"

        sub_row = await self._fetch_folder_row(extra["sub_folder_id"])
        assert sub_row.category_id == cat2
        assert sub_row.parent_folder_id == s["folder_id"]  # parent 不变
        assert sub_row.visibility == "private"

        d_row = await self._fetch_doc_row(s["doc_id"])
        assert d_row.category_id == cat2
        assert d_row.folder_id == extra["sub_folder_id"]  # folder_id 不变

    async def test_move_folder_same_category_idempotent(
        self, app_client, seed_setup,
    ):
        """同分类移动 → updated=False，数据无副作用。"""
        s = seed_setup
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{s['folder_id']}/category",
            json={"target_category_id": s["cat_id"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["updated"] is False
        f_row = await self._fetch_folder_row(s["folder_id"])
        assert f_row.category_id == s["cat_id"]

    async def test_move_folder_target_not_found_400(
        self, app_client, seed_setup,
    ):
        """目标分类不存在 → 400。"""
        s = seed_setup
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{s['folder_id']}/category",
            json={"target_category_id": 99999999},
        )
        assert r.status_code == 400

    async def test_move_folder_name_conflict_400(
        self, app_client, seed_setup,
    ):
        """目标分类根层同名 → 400（NULL parent 不触发 UNIQUE，业务层兜底）。"""
        s = seed_setup
        r = await app_client.post(
            "/v1/mineru_rag/categories", json={"name": "同名目标库"},
        )
        cat2 = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat2, "name": "target_folder"},  # 与源同名
        )
        assert r.status_code == 201, r.text

        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{s['folder_id']}/category",
            json={"target_category_id": cat2},
        )
        assert r.status_code == 400
        # 源文件夹未动
        f_row = await self._fetch_folder_row(s["folder_id"])
        assert f_row.category_id == s["cat_id"]

    async def test_move_folder_cross_tenant_404(
        self, app_client, seed_setup,
    ):
        """eid=2 移 eid=1 的文件夹 → 404。"""
        s = seed_setup
        app_client.use_tenant(2)
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{s['folder_id']}/category",
            json={"target_category_id": s["cat_id"]},
        )
        assert r.status_code == 404


# ==========================================
# 批量移动
# ==========================================
class TestMoveBatch:
    async def test_batch_move_unknown_ids_returns_failed(
        self, app_client, seed_setup,
    ):
        """不存在的 doc_id 全进 failed。"""
        s = seed_setup
        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-folder",
            json={
                "document_ids": [9999991, 9999992],
                "folder_id": s["folder_id"],
                "target_category_id": s["cat_id"],
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["updated_count"] == 0
        assert body["failed_count"] == 2

    async def test_batch_move_known_doc_succeeds(
        self, app_client, seed_setup,
    ):
        s = seed_setup
        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-folder",
            json={
                "document_ids": [s["doc_id"]],
                "folder_id": s["folder_id"],
                "target_category_id": s["cat_id"],
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["updated_count"] == 1
        assert s["doc_id"] in body["updated"]

    async def test_batch_move_cross_category_folder_returns_400(
        self, app_client, seed_setup,
    ):
        s = seed_setup
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "库X"},
        )
        cat_x = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_x, "name": "folder_x"},
        )
        folder_x = r.json()["id"]

        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-folder",
            json={
                "document_ids": [s["doc_id"]],
                "folder_id": folder_x,
                "target_category_id": s["cat_id"],  # 与 folder_x 不匹配
            },
        )
        assert r.status_code == 400
