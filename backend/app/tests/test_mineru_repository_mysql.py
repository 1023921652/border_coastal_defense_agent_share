"""Mineru RAG MySQL DAO 单元测试（v2 新增）。

直接走真 MySQL（dev 自动建表），不经过 HTTP 链路，验证 repository_mysql.py
16 个 async DAO 函数的语义正确性 + 边界 + 跨租户隔离。

覆盖维度：
- Category CRUD 往返（acreate/aget/aget_by_code/alist/aupdate/adelete）
- (eid, code) 唯一冲突 → IntegrityError
- 跨租户访问返 None / 0 / 空列表
- avalidate_category_ids 过滤伪造 ID
- aupsert_document INSERT/UPDATE 双路径 + 幂等
- aupdate_documents_category_batch 部分命中
- acount_documents_group_by_category 聚合 + NULL 不计入
- aset_documents_category_null_by_category 批量重置

依赖：conftest.py 的 session-scoped _create_tables 自动建表 +
      _reset_db 每测试前 TRUNCATE 全表。
"""
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from app.agent.rag.mineru_rag import repository_mysql as dao


# ==========================================
# 公共 fixture
# ==========================================
@pytest.fixture
async def clean_categories_and_docs():
    """每个测试前后清 mineru_documents + mineru_categories 全表。"""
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
# Category CRUD
# ==========================================
class TestCategoryCRUD:
    """分类 CRUD 往返测试。"""

    async def test_acreate_then_aget_roundtrip(self, clean_categories_and_docs):
        """acreate_category 写入 → aget_category 回读字段一致。"""
        cat = await dao.acreate_category(
            enterprise_id=1,
            code="regulation",
            name="法规类",
            description="国家法律法规",
            sort_order=10,
            created_by_user_id=42,
        )
        assert cat.id > 0
        assert cat.enterprise_id == 1
        assert cat.code == "regulation"
        assert cat.name == "法规类"
        assert cat.description == "国家法律法规"
        assert cat.sort_order == 10
        assert cat.created_by_user_id == 42
        assert cat.created_at is not None
        assert cat.updated_at is not None

        # 按 id 回读
        fetched = await dao.aget_category(enterprise_id=1, category_id=cat.id)
        assert fetched is not None
        assert fetched.id == cat.id
        assert fetched.code == "regulation"
        assert fetched.name == "法规类"

    async def test_aget_category_returns_none_for_cross_tenant(
        self, clean_categories_and_docs
    ):
        """跨租户按 id 取分类返 None（防存在性泄露）。"""
        cat = await dao.acreate_category(
            enterprise_id=1, code="regulation", name="法规"
        )
        # eid=2 访问 eid=1 创建的分类
        fetched = await dao.aget_category(enterprise_id=2, category_id=cat.id)
        assert fetched is None

    async def test_aget_category_by_code(self, clean_categories_and_docs):
        """按 (eid, code) 取分类（seed-defaults 幂等用）。"""
        await dao.acreate_category(enterprise_id=1, code="plan", name="预案")
        fetched = await dao.aget_category_by_code(enterprise_id=1, code="plan")
        assert fetched is not None
        assert fetched.code == "plan"

        # code 不存在
        miss = await dao.aget_category_by_code(enterprise_id=1, code="not_exists")
        assert miss is None

        # 跨租户同 code 不冲突
        await dao.acreate_category(enterprise_id=2, code="plan", name="预案B")
        fetched_b = await dao.aget_category_by_code(enterprise_id=2, code="plan")
        assert fetched_b is not None
        assert fetched_b.enterprise_id == 2
        assert fetched_b.id != fetched.id

    async def test_alist_categories_sorted_by_sort_order_then_id(
        self, clean_categories_and_docs
    ):
        """列表按 sort_order ASC, id ASC 排序。"""
        # 故意乱序插入
        c1 = await dao.acreate_category(
            enterprise_id=1, code="c1", name="1", sort_order=10
        )
        c2 = await dao.acreate_category(
            enterprise_id=1, code="c2", name="2", sort_order=5
        )
        c3 = await dao.acreate_category(
            enterprise_id=1, code="c3", name="3", sort_order=5
        )
        # 跨租户不应出现
        await dao.acreate_category(enterprise_id=2, code="other", name="other")

        result = await dao.alist_categories(enterprise_id=1)
        assert [c.id for c in result] == [c2.id, c3.id, c1.id]

    async def test_alist_categories_empty_for_unknown_enterprise(
        self, clean_categories_and_docs
    ):
        """无分类的企业返空列表。"""
        await dao.acreate_category(enterprise_id=1, code="x", name="x")
        result = await dao.alist_categories(enterprise_id=999)
        assert result == []

    async def test_aupdate_category_returns_rowcount(self, clean_categories_and_docs):
        """aupdate 返 rowcount；字段写入成功；code 不可改。"""
        cat = await dao.acreate_category(
            enterprise_id=1, code="tech", name="技术", sort_order=0
        )

        rowcount = await dao.aupdate_category(
            enterprise_id=1,
            category_id=cat.id,
            name="技术类更新",
            description="新增描述",
            sort_order=99,
        )
        assert rowcount == 1

        fetched = await dao.aget_category(enterprise_id=1, category_id=cat.id)
        assert fetched.name == "技术类更新"
        assert fetched.description == "新增描述"
        assert fetched.sort_order == 99
        # code 不可改
        assert fetched.code == "tech"

    async def test_aupdate_category_cross_tenant_returns_zero(
        self, clean_categories_and_docs
    ):
        """跨租户 update rowcount=0（不抛错，与 NotFound 一致）。"""
        cat = await dao.acreate_category(enterprise_id=1, code="x", name="x")
        rowcount = await dao.aupdate_category(
            enterprise_id=2, category_id=cat.id, name="hacked"
        )
        assert rowcount == 0

        # 原 name 未变
        fetched = await dao.aget_category(enterprise_id=1, category_id=cat.id)
        assert fetched.name == "x"

    async def test_aupdate_category_ignores_invalid_fields(
        self, clean_categories_and_docs
    ):
        """非法字段（code / unknown_field）被忽略；无 allowed 字段时返 0 不更新。"""
        cat = await dao.acreate_category(enterprise_id=1, code="orig", name="orig")
        # 全是非法字段 → updates 空 → 早返 0
        rowcount = await dao.aupdate_category(
            enterprise_id=1,
            category_id=cat.id,
            code="hacked",  # allowed 不含 code
            unknown_field="foo",  # allowed 不含
        )
        assert rowcount == 0
        fetched = await dao.aget_category(enterprise_id=1, category_id=cat.id)
        assert fetched.code == "orig"

    async def test_adelete_category_returns_rowcount(self, clean_categories_and_docs):
        """删除返 rowcount=1；二次删除返 0；跨租户删除返 0。"""
        cat = await dao.acreate_category(enterprise_id=1, code="tmp", name="tmp")

        rc1 = await dao.adelete_category(enterprise_id=1, category_id=cat.id)
        assert rc1 == 1

        rc2 = await dao.adelete_category(enterprise_id=1, category_id=cat.id)
        assert rc2 == 0

        # 跨租户
        cat2 = await dao.acreate_category(enterprise_id=1, code="t2", name="t2")
        rc3 = await dao.adelete_category(enterprise_id=2, category_id=cat2.id)
        assert rc3 == 0


# ==========================================
# 唯一约束 + 异常
# ==========================================
class TestUniqueConstraint:
    async def test_duplicate_eid_code_raises_integrity_error(
        self, clean_categories_and_docs
    ):
        """同 (eid, code) 唯一约束触发 IntegrityError（caller 翻 409）。"""
        await dao.acreate_category(enterprise_id=1, code="dup", name="第一")
        with pytest.raises(IntegrityError):
            await dao.acreate_category(enterprise_id=1, code="dup", name="第二")

    async def test_same_code_different_eid_ok(self, clean_categories_and_docs):
        """跨企业同 code 合法（每个企业独立分类命名空间）。"""
        a = await dao.acreate_category(enterprise_id=1, code="share", name="A")
        b = await dao.acreate_category(enterprise_id=2, code="share", name="B")
        assert a.id != b.id
        assert a.enterprise_id != b.enterprise_id


# ==========================================
# avalidate_category_ids
# ==========================================
class TestValidateCategoryIds:
    async def test_filters_cross_tenant_ids(self, clean_categories_and_docs):
        """伪造的 category_id 自动过滤；保序去重。"""
        c1 = await dao.acreate_category(enterprise_id=1, code="c1", name="1")
        c2 = await dao.acreate_category(enterprise_id=1, code="c2", name="2")
        # eid=2 的分类
        await dao.acreate_category(enterprise_id=2, code="other", name="other")

        # 传 [c1, c2, 99999（不存在）]，应只保留 c1, c2
        result = await dao.avalidate_category_ids(
            enterprise_id=1, category_ids=[c1.id, c2.id, 99999]
        )
        assert result == [c1.id, c2.id]

    async def test_preserves_order_and_dedup(self, clean_categories_and_docs):
        """保序 + 去重。"""
        c1 = await dao.acreate_category(enterprise_id=1, code="c1", name="1")
        c2 = await dao.acreate_category(enterprise_id=1, code="c2", name="2")

        # [c2, c1, c2, c1] → [c2, c1]
        result = await dao.avalidate_category_ids(
            enterprise_id=1, category_ids=[c2.id, c1.id, c2.id, c1.id]
        )
        assert result == [c2.id, c1.id]

    async def test_filters_non_positive_ids(self, clean_categories_and_docs):
        """<=0 的 id 视作非法自动过滤。"""
        c1 = await dao.acreate_category(enterprise_id=1, code="c1", name="1")
        result = await dao.avalidate_category_ids(
            enterprise_id=1, category_ids=[c1.id, 0, -1, -100]
        )
        assert result == [c1.id]

    async def test_empty_input_returns_empty(self, clean_categories_and_docs):
        """空列表 / 全非法值输入返 []。"""
        assert await dao.avalidate_category_ids(enterprise_id=1, category_ids=[]) == []
        assert await dao.avalidate_category_ids(
            enterprise_id=1, category_ids=[0, -1, -2]
        ) == []


# ==========================================
# Document upsert + 查询
# ==========================================
class TestDocumentUpsert:
    async def test_insert_path_returns_id(self, clean_categories_and_docs):
        """新 (eid, did) 走 INSERT 路径，返回真实主键。"""
        # 第一次 upsert
        pk1 = await dao.aupsert_document(
            enterprise_id=1,
            document_id=12345,
            document_title="国防法",
            original_filename="defense.pdf",
            size_bytes=1024,
            content_sha256="abc",
            mime_type="application/pdf",
            chapter_count=10,
        )
        assert pk1 > 0

        # 反查
        doc = await dao.aget_document(enterprise_id=1, document_id=12345)
        assert doc is not None
        assert doc.id == pk1
        assert doc.document_title == "国防法"
        assert doc.original_filename == "defense.pdf"
        assert doc.chapter_count == 10

    async def test_update_path_idempotent(self, clean_categories_and_docs):
        """同 (eid, did) 二次 upsert 走 UPDATE 路径，复用同一行。"""
        pk1 = await dao.aupsert_document(
            enterprise_id=1,
            document_id=999,
            document_title="初版",
            chapter_count=5,
        )
        # 第二次：title 不变（on_duplicate 不更新 title），chapter_count 更新
        pk2 = await dao.aupsert_document(
            enterprise_id=1,
            document_id=999,
            document_title="初版",
            chapter_count=8,
            original_filename="v2.pdf",
        )
        # 同一行（INSERT 路径 lastrowid > 0；UPDATE 路径反查得同 id）
        assert pk1 == pk2

        doc = await dao.aget_document(enterprise_id=1, document_id=999)
        assert doc is not None
        assert doc.chapter_count == 8  # 更新
        assert doc.original_filename == "v2.pdf"
        # title on_duplicate 未列入 update_payload → 保持不变
        assert doc.document_title == "初版"

    async def test_upsert_category_id_only_when_explicit(
        self, clean_categories_and_docs
    ):
        """category_id 显式非 None 才更新；None = 不改。"""
        cat = await dao.acreate_category(enterprise_id=1, code="r", name="r")

        # 首次入库带 category_id=None（不指定）
        pk = await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="doc", category_id=None
        )
        doc = await dao.aget_document(enterprise_id=1, document_id=1)
        assert doc.category_id is None

        # 二次 upsert 仍传 None（不改）
        await dao.aupsert_document(
            enterprise_id=1,
            document_id=1,
            document_title="doc",
            category_id=None,
            chapter_count=3,
        )
        doc = await dao.aget_document(enterprise_id=1, document_id=1)
        assert doc.category_id is None

        # 三次显式传 cat.id → 更新
        await dao.aupsert_document(
            enterprise_id=1,
            document_id=1,
            document_title="doc",
            category_id=cat.id,
        )
        doc = await dao.aget_document(enterprise_id=1, document_id=1)
        assert doc.category_id == cat.id

    async def test_aget_document_cross_tenant_returns_none(
        self, clean_categories_and_docs
    ):
        """跨租户访问文档返 None。"""
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d"
        )
        miss = await dao.aget_document(enterprise_id=2, document_id=1)
        assert miss is None

    async def test_alist_documents_with_category_filter(
        self, clean_categories_and_docs
    ):
        """alist_documents 按 category_id 过滤；跨租户不返回。"""
        cat_a = await dao.acreate_category(enterprise_id=1, code="a", name="A")
        cat_b = await dao.acreate_category(enterprise_id=1, code="b", name="B")

        # 3 篇文档：2 篇 cat_a，1 篇 cat_b
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=3, document_title="d3", category_id=cat_b.id
        )
        # 跨租户文档
        await dao.aupsert_document(
            enterprise_id=2, document_id=1, document_title="other"
        )

        # 不带 filter：返回 eid=1 全部 3 篇（顺序由 updated_at DESC，秒级精度内不定）
        all_docs = await dao.alist_documents(enterprise_id=1)
        assert {d.document_id for d in all_docs} == {1, 2, 3}

        # filter cat_a：只返 2 篇
        cat_a_docs = await dao.alist_documents(
            enterprise_id=1, category_id=cat_a.id
        )
        assert {d.document_id for d in cat_a_docs} == {1, 2}

    async def test_alist_documents_limit_offset(self, clean_categories_and_docs):
        """分页参数 limit/offset 生效。"""
        for i in range(1, 6):
            await dao.aupsert_document(
                enterprise_id=1, document_id=i, document_title=f"d{i}"
            )
            import asyncio
            await asyncio.sleep(0.005)

        page1 = await dao.alist_documents(enterprise_id=1, limit=2, offset=0)
        page2 = await dao.alist_documents(enterprise_id=1, limit=2, offset=2)

        assert len(page1) == 2
        assert len(page2) == 2
        # 不重叠
        ids1 = {d.document_id for d in page1}
        ids2 = {d.document_id for d in page2}
        assert ids1.isdisjoint(ids2)


# ==========================================
# Document category 更新
# ==========================================
class TestDocumentCategoryUpdate:
    async def test_aupdate_document_category_single(self, clean_categories_and_docs):
        """单文档 category_id 更新；返 rowcount。"""
        cat = await dao.acreate_category(enterprise_id=1, code="c", name="C")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d"
        )

        rc = await dao.aupdate_document_category(
            enterprise_id=1, document_id=1, category_id=cat.id
        )
        assert rc == 1
        doc = await dao.aget_document(enterprise_id=1, document_id=1)
        assert doc.category_id == cat.id

    async def test_aupdate_document_category_to_null(self, clean_categories_and_docs):
        """category_id=None 表示 SET NULL。"""
        cat = await dao.acreate_category(enterprise_id=1, code="c", name="C")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d", category_id=cat.id
        )

        rc = await dao.aupdate_document_category(
            enterprise_id=1, document_id=1, category_id=None
        )
        assert rc == 1
        doc = await dao.aget_document(enterprise_id=1, document_id=1)
        assert doc.category_id is None

    async def test_aupdate_document_category_cross_tenant_zero(
        self, clean_categories_and_docs
    ):
        """跨租户更新返 0（不抛错）。"""
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d"
        )
        rc = await dao.aupdate_document_category(
            enterprise_id=2, document_id=1, category_id=5
        )
        assert rc == 0

    async def test_batch_update_partial_hit(self, clean_categories_and_docs):
        """批量更新部分命中（不存在 id 自然不命中）。"""
        cat = await dao.acreate_category(enterprise_id=1, code="c", name="C")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1"
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2"
        )

        rc = await dao.aupdate_documents_category_batch(
            enterprise_id=1,
            document_ids=[1, 2, 99998, 99999],  # 后两个不存在
            category_id=cat.id,
        )
        assert rc == 2  # 仅 2 行命中

        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        d2 = await dao.aget_document(enterprise_id=1, document_id=2)
        assert d1.category_id == cat.id
        assert d2.category_id == cat.id

    async def test_batch_update_filters_invalid_ids(self, clean_categories_and_docs):
        """非法 id（<=0 / 重复）去重后执行。"""
        cat = await dao.acreate_category(enterprise_id=1, code="c", name="C")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1"
        )

        rc = await dao.aupdate_documents_category_batch(
            enterprise_id=1,
            document_ids=[1, 1, 0, -1, -1],  # 去重 + 过滤
            category_id=cat.id,
        )
        assert rc == 1

    async def test_batch_update_empty_input(self, clean_categories_and_docs):
        """空列表返 0，不抛错。"""
        rc = await dao.aupdate_documents_category_batch(
            enterprise_id=1, document_ids=[], category_id=1
        )
        assert rc == 0


# ==========================================
# 统计 + SET NULL
# ==========================================
class TestCountAndReset:
    async def test_acount_documents_total(self, clean_categories_and_docs):
        """统计文档总数（不带 category filter）。"""
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1"
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2"
        )
        # 跨租户不计
        await dao.aupsert_document(
            enterprise_id=2, document_id=1, document_title="other"
        )

        total = await dao.acount_documents(enterprise_id=1)
        assert total == 2

    async def test_acount_documents_with_category_filter(
        self, clean_categories_and_docs
    ):
        """按 category_id 过滤统计；NULL category 不计入指定分类。"""
        cat = await dao.acreate_category(enterprise_id=1, code="c", name="C")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=3, document_title="d3"  # category_id=None
        )

        in_cat = await dao.acount_documents(
            enterprise_id=1, category_id=cat.id
        )
        assert in_cat == 2

        # 不存在的 category_id 返 0
        miss = await dao.acount_documents(enterprise_id=1, category_id=99999)
        assert miss == 0

    async def test_count_group_by_category_excludes_null(
        self, clean_categories_and_docs
    ):
        """按 category 分组统计；NULL category 不计入（前端列表不展示）。"""
        cat_a = await dao.acreate_category(enterprise_id=1, code="a", name="A")
        cat_b = await dao.acreate_category(enterprise_id=1, code="b", name="B")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=3, document_title="d3", category_id=cat_b.id
        )
        # category_id=None（不计入）
        await dao.aupsert_document(
            enterprise_id=1, document_id=4, document_title="d4"
        )
        # 跨租户
        await dao.aupsert_document(
            enterprise_id=2, document_id=1, document_title="other", category_id=cat_a.id
        )

        result = await dao.acount_documents_group_by_category(enterprise_id=1)
        assert result == {cat_a.id: 2, cat_b.id: 1}
        # 没有任何分类时返 {}
        empty = await dao.acount_documents_group_by_category(enterprise_id=999)
        assert empty == {}

    async def test_aset_documents_category_null_by_category(
        self, clean_categories_and_docs
    ):
        """把指定分类下所有文档 category_id 置 NULL。"""
        cat_a = await dao.acreate_category(enterprise_id=1, code="a", name="A")
        cat_b = await dao.acreate_category(enterprise_id=1, code="b", name="B")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat_a.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=3, document_title="d3", category_id=cat_b.id
        )

        rc = await dao.aset_documents_category_null_by_category(
            enterprise_id=1, category_id=cat_a.id
        )
        assert rc == 2

        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        d2 = await dao.aget_document(enterprise_id=1, document_id=2)
        d3 = await dao.aget_document(enterprise_id=1, document_id=3)
        assert d1.category_id is None
        assert d2.category_id is None
        assert d3.category_id == cat_b.id  # 其他分类不动

    async def test_aset_null_cross_tenant_returns_zero(self, clean_categories_and_docs):
        """跨租户 SET NULL 返 0（不影响其他企业）。"""
        cat = await dao.acreate_category(enterprise_id=1, code="a", name="A")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat.id
        )
        rc = await dao.aset_documents_category_null_by_category(
            enterprise_id=2, category_id=cat.id
        )
        assert rc == 0
        # eid=1 的文档不动
        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        assert d1.category_id == cat.id


# ==========================================
# 删分类 FK SET NULL 联动
# ==========================================
class TestDeleteCategorySetNullFK:
    async def test_delete_category_sets_documents_null_via_fk(
        self, clean_categories_and_docs
    ):
        """删除分类时 FK ondelete=SET NULL 自动把旗下文档 category_id 置空。"""
        cat = await dao.acreate_category(enterprise_id=1, code="d", name="D")
        await dao.aupsert_document(
            enterprise_id=1, document_id=1, document_title="d1", category_id=cat.id
        )
        await dao.aupsert_document(
            enterprise_id=1, document_id=2, document_title="d2", category_id=cat.id
        )

        rc = await dao.adelete_category(enterprise_id=1, category_id=cat.id)
        assert rc == 1

        d1 = await dao.aget_document(enterprise_id=1, document_id=1)
        d2 = await dao.aget_document(enterprise_id=1, document_id=2)
        assert d1.category_id is None
        assert d2.category_id is None
