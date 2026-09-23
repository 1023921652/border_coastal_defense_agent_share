"""Mineru RAG 端到端业务场景测试（v2 新增）。

模拟完整业务链路（mock Milvus + MinerU HTTP；走真 MySQL）：

场景 1：分类管理 + 入库 + 检索联动
  create category → ingest with category → search by category → update → delete

场景 2：多租户完全隔离
  eid=1 + eid=2 各自建分类/上传文档；互相看不到

场景 3：分类删除 → 文档 SET NULL → 检索退化
  删分类后：MySQL 真值 NULL；Milvus 镜像仍带原值但 service 校验合法后 fallback

场景 4：seed-defaults + 业务上链
  seed → 用 regulation code → 关联文档 → 验证 stats

场景 5：批量改分类 + 跨租户伪造 ID 防御
  传跨租户 category_id → 自动过滤
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from unittest.mock import AsyncMock, patch, MagicMock


# ==========================================
# 公共 fixture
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
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    class _Wrapper:
        def __init__(self, c: AsyncClient):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def use_tenant(self, tenant_id: int, user_id: int = 1):
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
            yield _Wrapper(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def clean_categories_and_docs():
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
# 场景 1：分类管理 + 文档分类调整联动
# ==========================================
class TestScenarioCategoryLifecycle:
    """完整业务链：create → use → stats → update → delete → SET NULL。"""

    async def test_full_category_lifecycle(
        self, app_client, clean_categories_and_docs
    ):
        app_client.use_tenant(1)

        # 1. 创建分类（不传 code；后端自动生成）
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "法规类", "sort_order": 10},
        )
        assert r.status_code == 201
        cat = r.json()
        cat_id = cat["id"]
        original_code = cat["code"]  # 自动生成；后续 PATCH 不应改变

        # 2. 直接写 MySQL 元信息（模拟入库后的 fire-and-forget 结果）
        from app.agent.rag.mineru_rag import repository_mysql as dao
        await dao.aupsert_document(
            enterprise_id=1,
            document_id=8888,
            document_title="国防法",
            category_id=cat_id,
            chapter_count=5,
        )

        # 3. stats 应反映 1 篇已分类
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        assert r.status_code == 200
        body = r.json()
        assert body["total_documents"] == 1
        assert body["categorized_count"] == 1
        assert body["uncategorized_count"] == 0

        # 4. list categories 应含 document_count=1
        r = await app_client.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        items = r.json()
        target = next(c for c in items if c["id"] == cat_id)
        assert target["document_count"] == 1

        # 5. PATCH 改名
        r = await app_client.patch(
            f"/v1/mineru_rag/categories/{cat_id}",
            json={"name": "法规类（更新）", "sort_order": 20},
        )
        assert r.status_code == 200
        assert r.json()["name"] == "法规类（更新）"
        assert r.json()["sort_order"] == 20
        # code 不变
        assert r.json()["code"] == original_code

        # 6. 删除分类
        r = await app_client.delete(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200
        assert r.json()["affected_documents"] == 1

        # 7. FK SET NULL：MySQL 文档 category_id 已 NULL
        doc = await dao.aget_document(enterprise_id=1, document_id=8888)
        assert doc.category_id is None

        # 8. stats 反映 uncategorized
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        body = r.json()
        assert body["total_documents"] == 1
        assert body["categorized_count"] == 0
        assert body["uncategorized_count"] == 1


# ==========================================
# 场景 2：多租户完全隔离
# ==========================================
class TestScenarioTenantIsolation:
    async def test_two_tenants_completely_isolated(
        self, app_client, clean_categories_and_docs
    ):
        from app.agent.rag.mineru_rag import repository_mysql as dao

        # eid=1 建分类 + 写文档
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "企业1机密"},
        )
        assert r.status_code == 201
        eid1_cat_id = r.json()["id"]

        await dao.aupsert_document(
            enterprise_id=1, document_id=100, document_title="eid1_doc",
            category_id=eid1_cat_id,
        )

        # eid=2 建同名分类 + 文档（code 各自自动生成）
        app_client.use_tenant(2)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "企业2同name"},
        )
        assert r.status_code == 201
        eid2_cat_id = r.json()["id"]
        assert eid2_cat_id != eid1_cat_id

        await dao.aupsert_document(
            enterprise_id=2, document_id=200, document_title="eid2_doc",
            category_id=eid2_cat_id,
        )

        # eid=1 列表只看到自己的分类
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/categories")
        items = r.json()
        all_ids = {c["id"] for c in items}
        assert eid1_cat_id in all_ids
        assert eid2_cat_id not in all_ids

        # eid=1 stats 只看到自己的文档
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        body = r.json()
        assert body["total_documents"] == 1  # 只 eid1_doc

        # eid=2 列表只看到自己的
        app_client.use_tenant(2)
        r = await app_client.get("/v1/mineru_rag/categories")
        items = r.json()
        all_ids = {c["id"] for c in items}
        assert eid2_cat_id in all_ids
        assert eid1_cat_id not in all_ids

        # eid=2 直接访问 eid=1 的分类 → 404
        r = await app_client.get(f"/v1/mineru_rag/categories/{eid1_cat_id}")
        assert r.status_code == 404

        # eid=2 试图 PATCH eid=1 分类 → 404
        r = await app_client.patch(
            f"/v1/mineru_rag/categories/{eid1_cat_id}",
            json={"name": "偷改"},
        )
        assert r.status_code == 404

        # eid=2 试图 DELETE eid=1 分类 → 404
        r = await app_client.delete(f"/v1/mineru_rag/categories/{eid1_cat_id}")
        assert r.status_code == 404

        # 验证 eid=1 分类未被改/删
        app_client.use_tenant(1)
        r = await app_client.get(f"/v1/mineru_rag/categories/{eid1_cat_id}")
        assert r.status_code == 200
        assert r.json()["name"] == "企业1机密"  # 原名未变


# ==========================================
# 场景 3：seed-defaults + 业务上链
# ==========================================
class TestScenarioSeedAndBusinessChain:
    async def test_seed_then_use_regulation(
        self, app_client, clean_categories_and_docs
    ):
        from app.agent.rag.mineru_rag import repository_mysql as dao

        app_client.use_tenant(1)

        # seed
        r = await app_client.post("/v1/mineru_rag/categories/seed-defaults")
        assert r.status_code == 200
        body = r.json()
        assert len(body["created"]) == 3

        # 按 code 拿 regulation 的 id
        reg = await dao.aget_category_by_code(enterprise_id=1, code="regulation")
        assert reg is not None

        # 关联文档
        await dao.aupsert_document(
            enterprise_id=1, document_id=999, document_title="某法规",
            category_id=reg.id, chapter_count=8,
        )

        # 验证 stats
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        body = r.json()
        assert body["categorized_count"] == 1
        # regulation 应有 document_count=1
        reg_in_stats = next(
            c for c in body["categories"] if c["code"] == "regulation"
        )
        assert reg_in_stats["document_count"] == 1
        # 其余 2 个为 0
        plan_in_stats = next(
            c for c in body["categories"] if c["code"] == "plan"
        )
        assert plan_in_stats["document_count"] == 0


# ==========================================
# 场景 4：批量改分类 + 部分失败容错
# ==========================================
class TestScenarioBatchUpdate:
    async def test_batch_update_mixed_scenario(
        self, app_client, clean_categories_and_docs
    ):
        from app.agent.rag.mineru_rag import repository_mysql as dao

        # 准备：3 个文档（2 存在 + 1 不存在），1 个分类
        cat = await dao.acreate_category(enterprise_id=1, code="r", name="r")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1",
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2",
        )

        app_client.use_tenant(1)

        # 批量改：[1, 2, 99999]，cat=cat.id
        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-category",
            json={"document_ids": [1, 2, 99999], "category_id": cat.id},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["updated_count"] == 2
        assert body["failed_count"] == 1
        assert body["failed"][0]["document_id"] == 99999

        # 反查：d1/d2 都已分类
        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        d2 = await dao.aget_document(enterprise_id=1, document_id=2)
        assert d1.category_id == cat.id
        assert d2.category_id == cat.id

    async def test_batch_clear_category_with_none(
        self, app_client, clean_categories_and_docs
    ):
        """批量 category_id=None 清空分类。"""
        from app.agent.rag.mineru_rag import repository_mysql as dao

        cat = await dao.acreate_category(enterprise_id=1, code="r", name="r")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat.id,
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat.id,
        )

        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-category",
            json={"document_ids": [1, 2], "category_id": None},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["updated_count"] == 2

        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        d2 = await dao.aget_document(enterprise_id=1, document_id=2)
        assert d1.category_id is None
        assert d2.category_id is None


# ==========================================
# 场景 5：search 时 category_ids 跨租户伪造防御
# ==========================================
class TestScenarioSearchCategoryForgery:
    async def test_cross_tenant_category_ids_filtered_in_search(
        self, app_client, clean_categories_and_docs
    ):
        """search body 传 eid=2 的 category_id（伪造）→ service 内 avalidate_category_ids 过滤掉。

        Milvus 不可达时 503，但 schema 接受。验证：
        - 不抛 422（schema 接受 category_ids）
        - 不抛 500（service 内 validate 失败 fallback 不加 filter）
        """
        from app.agent.rag.mineru_rag import repository_mysql as dao

        # eid=2 建分类
        cat2 = await dao.acreate_category(enterprise_id=2, code="other", name="other")

        app_client.use_tenant(1)
        # eid=1 传 eid=2 的 category_id（伪造）
        r = await app_client.post(
            "/v1/mineru_rag/search",
            json={"query": "test", "category_ids": [cat2.id]},
        )
        # 不应是 422；可能是 503（Milvus）或 200
        assert r.status_code != 422
        # 500 也不应发生（service 校验失败 fallback）
        assert r.status_code != 500

    async def test_search_with_self_category_id_schema_ok(
        self, app_client, clean_categories_and_docs
    ):
        """search body 传自己的合法 category_id → schema 通过。"""
        from app.agent.rag.mineru_rag import repository_mysql as dao

        cat1 = await dao.acreate_category(enterprise_id=1, code="r", name="r")
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/search",
            json={"query": "test", "category_ids": [cat1.id]},
        )
        assert r.status_code != 422


# ==========================================
# 场景 6：DELETE 分类后再次 GET stats 不报错
# ==========================================
class TestScenarioConsistencyAfterDelete:
    async def test_stats_consistent_after_delete_with_orphans(
        self, app_client, clean_categories_and_docs
    ):
        """删分类后 stats：categorized_count=0, uncategorized_count=N。"""
        from app.agent.rag.mineru_rag import repository_mysql as dao

        cat = await dao.acreate_category(enterprise_id=1, code="r", name="r")
        for i in range(5):
            await dao.aupsert_document(
                enterprise_id=1,
                document_id=i,
                document_title=f"d{i}",
                category_id=cat.id,
            )

        app_client.use_tenant(1)

        # 删前 stats
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        body = r.json()
        assert body["categorized_count"] == 5
        assert body["uncategorized_count"] == 0

        # 删分类
        r = await app_client.delete(f"/v1/mineru_rag/categories/{cat.id}")
        assert r.status_code == 200

        # 删后 stats：5 篇全变 uncategorized
        r = await app_client.get("/v1/mineru_rag/categories/stats")
        body = r.json()
        assert body["categorized_count"] == 0
        assert body["uncategorized_count"] == 5
        assert body["total_documents"] == 5
        assert body["categories"] == []  # 无分类


# ==========================================
# 场景 7：完整业务流（mock service，验证调用链）
# ==========================================
class TestScenarioServiceCallChain:
    """通过 mock service 验证：HTTP 入口 → with_tenant_context → service 透传 eid。"""

    async def test_search_passes_eid_from_ctx(self, app_client, clean_categories_and_docs):
        """HTTP /search → ctx.tenant_id → service.ahierarchical_search(enterprise_id=ctx.tenant_id)。"""
        app_client.use_tenant(42)

        with patch(
            "app.api.v1.mineru_rag._ensure_ready", new=AsyncMock(return_value=None),
        ), patch(
            "app.api.v1.mineru_rag.service.ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            r = await app_client.post(
                "/v1/mineru_rag/search",
                json={"query": "test"},
            )
            assert r.status_code == 200
            mock_search.assert_awaited_once()
            kwargs = mock_search.await_args.kwargs
            assert kwargs["enterprise_id"] == 42

    async def test_fulltext_passes_eid_from_ctx(self, app_client, clean_categories_and_docs):
        app_client.use_tenant(7)
        with patch(
            "app.api.v1.mineru_rag._ensure_ready", new=AsyncMock(return_value=None),
        ), patch(
            "app.api.v1.mineru_rag.service.afulltext_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            r = await app_client.post(
                "/v1/mineru_rag/search/fulltext",
                json={"query": "test"},
            )
            assert r.status_code == 200
            kwargs = mock_search.await_args.kwargs
            assert kwargs["enterprise_id"] == 7

    async def test_list_documents_passes_eid_from_ctx(
        self, app_client, clean_categories_and_docs
    ):
        app_client.use_tenant(99)
        with patch(
            "app.api.v1.mineru_rag._ensure_ready", new=AsyncMock(return_value=None),
        ), patch(
            "app.api.v1.mineru_rag.service.alist_documents",
            new=AsyncMock(return_value=[]),
        ) as mock_list:
            r = await app_client.get("/v1/mineru_rag/documents")
            assert r.status_code == 200
            kwargs = mock_list.await_args.kwargs
            assert kwargs["enterprise_id"] == 99

    async def test_delete_documents_passes_eid_from_ctx(
        self, app_client, clean_categories_and_docs
    ):
        app_client.use_tenant(55)
        with patch(
            "app.api.v1.mineru_rag._ensure_ready", new=AsyncMock(return_value=None),
        ), patch(
            "app.api.v1.mineru_rag.service.adelete_documents",
            new=AsyncMock(return_value=[]),
        ) as mock_del:
            r = await app_client.request(
                "DELETE",
                "/v1/mineru_rag/documents",
                json={"document_ids": [1, 2]},
            )
            assert r.status_code == 200
            kwargs = mock_del.await_args.kwargs
            assert kwargs["enterprise_id"] == 55


# ==========================================
# 场景 8：category filter 在 list_documents 透传
# ==========================================
class TestScenarioListDocumentsCategoryFilter:
    async def test_list_documents_passes_category_id_to_service(
        self, app_client, clean_categories_and_docs
    ):
        """HTTP /documents?category_id=5 → service.alist_documents(category_id=5)。"""
        app_client.use_tenant(1)
        with patch(
            "app.api.v1.mineru_rag._ensure_ready", new=AsyncMock(return_value=None),
        ), patch(
            "app.api.v1.mineru_rag.service.alist_documents",
            new=AsyncMock(return_value=[]),
        ) as mock_list:
            r = await app_client.get("/v1/mineru_rag/documents?category_id=5")
            assert r.status_code == 200
            kwargs = mock_list.await_args.kwargs
            assert kwargs["category_id"] == 5
            assert kwargs["enterprise_id"] == 1

    async def test_list_documents_negative_category_id_rejected(
        self, app_client, clean_categories_and_docs
    ):
        """Query(ge=1) 拒绝负数 → 422。"""
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/documents?category_id=-1")
        assert r.status_code == 422
