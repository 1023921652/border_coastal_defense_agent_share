"""Mineru RAG 分类管理 + 多租户隔离测试（v2 新增）。

覆盖：
- 分类 CRUD（create / list / patch / delete）
- code 自动生成（cat_<8位hex> 形如 ^cat_[a-f0-9]{8}$）
- 跨租户访问 category / document → 404
- seed-defaults 幂等
- code 不可改（PATCH 拒绝）
- 文档分类调整 + 批量
- search category_ids 校验（伪造 ID 自动过滤）

策略：进程内 ASGI + dependency_overrides 切换 tenant_id 模拟多租户；
      repository_mysql 走真 MySQL（dev 自动建表）。
"""
from __future__ import annotations

import re

import pytest
from httpx import ASGITransport, AsyncClient


# ==========================================
# mock auth 工具
# ==========================================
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
    """单 ASGI 客户端；测试内调 use_tenant(1) / use_tenant(2) 切换 tenant。"""
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    class _ClientWrapper:
        def __init__(self, c: AsyncClient):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def use_tenant(self, tenant_id: int, user_id: int = 1):
            """切换后续请求的 tenant_id（重设 dependency_overrides）。"""
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=10) as c:
            yield _ClientWrapper(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def client_eid1(app_client):
    """单 tenant_id=1 客户端（兼容不需要切换的场景）。"""
    app_client.use_tenant(1)
    return app_client


@pytest.fixture
async def clean_categories():
    """每个测试前后清 mineru_categories + mineru_documents（仅 eid=1 + eid=2 范围）。"""
    from sqlalchemy import delete
    from app.agent.rag.mineru_rag.models import MineruCategory, MineruDocument
    from app.db.mysql.session import async_session_factory

    async with async_session_factory() as s:
        async with s.begin():
            await s.execute(delete(MineruDocument))
            await s.execute(delete(MineruCategory))
    yield
    async with async_session_factory() as s:
        async with s.begin():
            await s.execute(delete(MineruDocument))
            await s.execute(delete(MineruCategory))


# ==========================================
# 分类 CRUD
# ==========================================
class TestCategoryCRUD:
    async def test_create_then_list_then_get_then_delete(
        self, client_eid1: AsyncClient, clean_categories
    ):
        # create（不传 code；后端自动生成 cat_<8位hex>）
        r = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "法规类", "sort_order": 10},
        )
        assert r.status_code == 201, r.text
        cat = r.json()
        assert re.match(r"^cat_[a-f0-9]{8}$", cat["code"]), \
            f"自动生成的 code 应形如 cat_<8位hex>，实际: {cat['code']}"
        assert cat["name"] == "法规类"
        original_code = cat["code"]
        cat_id = cat["id"]

        # list
        r = await client_eid1.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        items = r.json()
        assert any(c["id"] == cat_id for c in items)

        # get
        r = await client_eid1.get(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200
        assert r.json()["id"] == cat_id

        # patch
        r = await client_eid1.patch(
            f"/v1/mineru_rag/categories/{cat_id}",
            json={"name": "法规类（更新）", "sort_order": 20},
        )
        assert r.status_code == 200
        assert r.json()["name"] == "法规类（更新）"
        assert r.json()["sort_order"] == 20
        # code 不可改
        assert r.json()["code"] == original_code

        # delete
        r = await client_eid1.delete(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200
        assert r.json()["deleted"] is True

        # 删后 get → 404
        r = await client_eid1.get(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 404

    async def test_create_without_code_auto_generates(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """不传 code 时自动生成；连续两次创建得到不同的 code。"""
        r1 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "库A"},
        )
        assert r1.status_code == 201
        code1 = r1.json()["code"]
        assert re.match(r"^cat_[a-f0-9]{8}$", code1)

        r2 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "库B"},
        )
        assert r2.status_code == 201
        code2 = r2.json()["code"]
        assert code1 != code2  # 两次生成的 code 应不同

    async def test_create_with_explicit_code_still_works(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """显式传 code 时按传入值创建（向后兼容 embed 调用方）。"""
        r = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"code": "custom_lib", "name": "自定义库"},
        )
        assert r.status_code == 201
        assert r.json()["code"] == "custom_lib"

    async def test_create_duplicate_explicit_code_returns_409(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """显式传 code 时，重复 code → 409（保持旧行为）。"""
        r1 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"code": "plan", "name": "预案类"},
        )
        assert r1.status_code == 201
        r2 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"code": "plan", "name": "预案类2"},
        )
        assert r2.status_code == 409


# ==========================================
# 同企业 name 唯一（bug 修复：同名知识库拦截）
# ==========================================
class TestNameUniqueness:
    async def test_create_duplicate_name_returns_409(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """同企业同名创建（code 自动生成，绕过 code 唯一）→ 409 category_name_taken。"""
        r1 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "法规库"},
        )
        assert r1.status_code == 201, r1.text

        r2 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "法规库"},
        )
        assert r2.status_code == 409
        assert r2.json()["detail"]["code"] == "category_name_taken"

    async def test_create_name_with_surrounding_spaces_stripped(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """schema 层 strip 归一化：「 法规库 」与已有「法规库」视为同名 → 409。"""
        r1 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "法规库"},
        )
        assert r1.status_code == 201
        assert r1.json()["name"] == "法规库"

        r2 = await client_eid1.post(
            "/v1/mineru_rag/categories",
            json={"name": "  法规库  "},
        )
        assert r2.status_code == 409
        assert r2.json()["detail"]["code"] == "category_name_taken"

    async def test_rename_to_existing_name_returns_409(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """改名撞另一库同名 → 409；改回自身原名（no-op）→ 200。"""
        r1 = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "库A"}
        )
        assert r1.status_code == 201
        id_a = r1.json()["id"]

        r2 = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "库B"}
        )
        assert r2.status_code == 201

        # A 改名为 B 的名字 → 409
        r = await client_eid1.patch(
            f"/v1/mineru_rag/categories/{id_a}", json={"name": "库B"}
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "category_name_taken"

        # A 改回自身原名（值未变，行与自身不构成重复）→ 200
        r = await client_eid1.patch(
            f"/v1/mineru_rag/categories/{id_a}", json={"name": "库A"}
        )
        assert r.status_code == 200
        assert r.json()["name"] == "库A"

    async def test_seed_defaults_coexists_with_user_same_name(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """用户先建同名「法规类」后 seed-defaults：regulation 跳过不 500。"""
        r = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "法规类"}
        )
        assert r.status_code == 201

        r = await client_eid1.post("/v1/mineru_rag/categories/seed-defaults")
        assert r.status_code == 200, r.text
        body = r.json()
        # regulation 因同名被跳过；plan / technical 正常创建
        assert "regulation" in body["skipped"]
        assert {c["code"] for c in body["created"]} == {"plan", "technical"}


# ==========================================
# 跨租户隔离
# ==========================================
class TestTenantIsolation:
    async def test_category_invisible_to_other_tenant(
        self, app_client, clean_categories
    ):
        app_client.use_tenant(1)
        # eid=1 建一个分类（不传 code）
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "企业1机密"},
        )
        assert r.status_code == 201
        cat_id = r.json()["id"]

        # eid=2 列表看不到
        app_client.use_tenant(2)
        r = await app_client.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        assert all(c["id"] != cat_id for c in r.json())

        # eid=2 直接访问 → 404（不泄露存在性）
        r = await app_client.get(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 404

        # eid=2 PATCH 同 ID → 404
        r = await app_client.patch(
            f"/v1/mineru_rag/categories/{cat_id}",
            json={"name": "偷改"},
        )
        assert r.status_code == 404

        # eid=2 DELETE 同 ID → 404
        r = await app_client.delete(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 404

        # eid=1 仍能看到原貌（没被改/删）
        app_client.use_tenant(1)
        r = await app_client.get(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200
        assert r.json()["name"] == "企业1机密"

    async def test_create_same_name_in_different_tenants_ok(
        self, app_client, clean_categories
    ):
        """两个企业用同样 name 创建分类都成功（code 后端各自自动生成）。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "共享库"},
        )
        assert r.status_code == 201, r.text

        app_client.use_tenant(2)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "共享库"},
        )
        assert r.status_code == 201, r.text


# ==========================================
# seed-defaults 幂等
# ==========================================
class TestSeedDefaults:
    async def test_seed_creates_three_then_skips(
        self, client_eid1: AsyncClient, clean_categories
    ):
        r1 = await client_eid1.post("/v1/mineru_rag/categories/seed-defaults")
        assert r1.status_code == 200
        body1 = r1.json()
        assert len(body1["created"]) == 3
        assert body1["skipped"] == []

        r2 = await client_eid1.post("/v1/mineru_rag/categories/seed-defaults")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["created"] == []
        assert sorted(body2["skipped"]) == ["plan", "regulation", "technical"]


# ==========================================
# 文档分类调整
# ==========================================
class TestDocumentCategory:
    async def test_batch_update_unknown_documents_returns_failed(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """批量改分类：不存在的 doc_id 全部进 failed 列表，不抛错。"""
        r = await client_eid1.post(
            "/v1/mineru_rag/documents/batch-category",
            json={
                "document_ids": [99999, 99998],
                "category_id": None,
            },
        )
        assert r.status_code == 200
        body = r.json()
        # MySQL 行不存在 → rowcount=0 → 全部 failed
        assert body["updated_count"] == 0
        assert body["failed_count"] == 2

    async def test_update_document_category_unknown_cat_returns_404(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """category_id 不属于当前 enterprise → 404。"""
        r = await client_eid1.patch(
            "/v1/mineru_rag/documents/12345/category",
            json={"category_id": 99999},
        )
        assert r.status_code == 404


# ==========================================
# search category_ids 校验
# ==========================================
class TestSearchCategoryFilter:
    async def test_search_accepts_category_ids_field(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """SearchRequest 接受 category_ids 字段；Milvus 不可达时 503，但 schema 已校验。"""
        r = await client_eid1.post(
            "/v1/mineru_rag/search",
            json={"query": "测试", "category_ids": [1, 2]},
        )
        # Milvus 不可达 → _ensure_ready 抛 503；如果 Milvus 可达则 500/200
        # 这里只验证 422 不会发生（schema 接受 category_ids）
        assert r.status_code != 422

    async def test_search_with_empty_category_ids(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """空 list 视为不传（None）。"""
        r = await client_eid1.post(
            "/v1/mineru_rag/search",
            json={"query": "测试", "category_ids": []},
        )
        assert r.status_code != 422


# ==========================================
# 虚拟「未分类」条目 + uncategorized 过滤
# ==========================================
class TestVirtualUncategorized:
    """A 阶段：category_id IS NULL 文档的 UI 入口（虚拟条目 + uncategorized 过滤）。

    覆盖：
    - 无 category_id=NULL 文档 → 列表不注入虚拟条目
    - 有 category_id=NULL 文档 → 列表末尾注入虚拟条目（id=0/code=uncategorized/is_virtual=True）
    - 注入失败不阻塞主分类列表（异常隔离）
    - documents?uncategorized=true 仅返 category_id IS NULL 的文档
    """

    async def _insert_doc(
        self,
        *,
        enterprise_id: int,
        document_id: int,
        document_title: str,
        category_id: int | None,
    ) -> None:
        """直接 INSERT 一行 mineru_documents（绕开 Milvus，单测不需要向量库）。"""
        from app.agent.rag.mineru_rag.models import MineruDocument
        from app.db.mysql.session import async_session_factory

        async with async_session_factory() as s:
            async with s.begin():
                s.add(
                    MineruDocument(
                        enterprise_id=enterprise_id,
                        document_id=document_id,
                        document_title=document_title,
                        chapter_count=1,
                        category_id=category_id,
                        folder_id=None,
                        owner_user_id=1,
                        visibility="public",
                        content_sha256=f"sha-{enterprise_id}-{document_id}",
                    )
                )

    async def test_list_categories_no_virtual_when_no_null_docs(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """无 category_id=NULL 文档时，列表不注入虚拟条目。"""
        # 建一个空分类
        r = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "正常分类"}
        )
        assert r.status_code == 201

        r = await client_eid1.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        items = r.json()
        # 不应有 is_virtual=True 的条目
        assert all(not c.get("is_virtual") for c in items)
        # 不应有 id=0 的条目
        assert all(c["id"] != 0 for c in items)

    async def test_list_categories_includes_virtual_when_null_docs_exist(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """有 category_id=NULL 文档时，列表末尾注入虚拟「未分类」条目。"""
        # 插一行 category_id=NULL 的文档（直接走 ORM，绕开 Milvus）
        await self._insert_doc(
            enterprise_id=1,
            document_id=1001,
            document_title="orphan_doc",
            category_id=None,
        )

        r = await client_eid1.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        items = r.json()

        # 末尾应出现虚拟条目
        virtual = [c for c in items if c.get("is_virtual")]
        assert len(virtual) == 1, f"应有且仅有 1 个虚拟条目，实际: {len(virtual)}"
        v = virtual[0]
        assert v["id"] == 0
        assert v["code"] == "uncategorized"
        assert v["name"] == "未分类"
        assert v["document_count"] == 1
        assert v["visibility"] == "public"
        assert v["owner_user_id"] is None

    async def test_list_categories_virtual_injection_failure_does_not_break_list(
        self, client_eid1: AsyncClient, clean_categories, monkeypatch
    ):
        """acount_uncategorized_documents 抛错时，主分类列表仍正常返回（异常隔离）。"""
        from app.agent.rag.mineru_rag import repository_mysql

        # 建一个正常分类，期望它一定出现在结果里
        r = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "正常分类"}
        )
        assert r.status_code == 201
        normal_id = r.json()["id"]

        # 让 acount_uncategorized_documents 抛错（模拟 MySQL 故障）
        async def _boom(*args, **kwargs):
            raise RuntimeError("simulated mysql failure")

        monkeypatch.setattr(
            repository_mysql, "acount_uncategorized_documents", _boom
        )

        r = await client_eid1.get("/v1/mineru_rag/categories")
        assert r.status_code == 200  # 主路径不挂
        items = r.json()
        # 正常分类仍在
        assert any(c["id"] == normal_id for c in items)
        # 虚拟条目因异常未注入
        assert all(not c.get("is_virtual") for c in items)

    async def test_list_documents_uncategorized_filter(
        self, client_eid1: AsyncClient, clean_categories
    ):
        """documents?uncategorized=true 仅返 category_id IS NULL 的文档。"""
        # 插两行：一行有 category，一行无
        # 1) 建分类 + 关联文档
        r = await client_eid1.post(
            "/v1/mineru_rag/categories", json={"name": "已归类"}
        )
        assert r.status_code == 201
        cat_id = r.json()["id"]

        await self._insert_doc(
            enterprise_id=1,
            document_id=2001,
            document_title="categorized_doc",
            category_id=cat_id,
        )
        # 2) 一行 category_id=NULL
        await self._insert_doc(
            enterprise_id=1,
            document_id=2002,
            document_title="uncategorized_doc",
            category_id=None,
        )

        # uncategorized=true → 仅返 orphan_doc
        r = await client_eid1.get("/v1/mineru_rag/documents?uncategorized=true")
        assert r.status_code == 200
        docs = r.json()
        titles = [d["document_title"] for d in docs]
        assert "uncategorized_doc" in titles
        assert "categorized_doc" not in titles
        # 对外契约：未分类文档 category_id=None（-1 仅 Milvus 内部哨兵，不得泄漏到 HTTP 层）
        by_title = {d["document_title"]: d for d in docs}
        assert by_title["uncategorized_doc"]["category_id"] is None

        # category_id=<cat_id> → 仅返 categorized_doc（确认 uncategorized 与 category_id 互斥）
        r = await client_eid1.get(f"/v1/mineru_rag/documents?category_id={cat_id}")
        assert r.status_code == 200
        docs = r.json()
        titles = [d["document_title"] for d in docs]
        assert "categorized_doc" in titles
        assert "uncategorized_doc" not in titles
        # 已归类文档照常透传数字 category_id（防误伤）
        by_title = {d["document_title"]: d for d in docs}
        assert by_title["categorized_doc"]["category_id"] == cat_id
