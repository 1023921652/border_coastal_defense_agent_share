"""Mineru RAG Milvus DAO filter_expr 单元测试（v2 新增）。

不依赖真 Milvus，全部 mock AsyncMilvusClient。覆盖：
- `_combine_filter` 单元测试（合并语义 / 边界 / fallback）
- asearch_sentences / asearch_chapters_by_bm25：filter_expr 透传给 client.search
- aquery_chapters_by_document / aquery_all_chapters：filter_expr 合并 document_id 后传 client.query
- adelete_by_document：filter_expr 合并后传 client.delete
- output_fields 常量含 enterprise_id + category_id（v2 关键）
- 空 rows insert 短路 + 同步版镜像

策略：mock client 提供 async search/query/delete/insert 方法，断言调用参数。
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent.rag.mineru_rag import repository as repo
from app.core.config import settings

# 集合名本地别名（config.py 已删，单一真相源 settings）
CHAPTER_COLL = settings.mineru_rag_chapter_coll
SENTENCE_COLL = settings.mineru_rag_sentence_coll


# ==========================================
# _combine_filter 单元测试
# ==========================================
class TestCombineFilter:
    """_combine_filter 是所有 query/delete 路径的核心；语义必须严格。"""

    def test_empty_returns_default(self):
        """无任何条件时返 'document_id >= 0'（与历史行为一致，命中全表）。"""
        assert repo._combine_filter() == "document_id >= 0"

    def test_all_none_or_empty_returns_default(self):
        """全部 None / 空串视为无条件。"""
        assert repo._combine_filter(None, "", "   ") == "document_id >= 0"

    def test_single_condition_passthrough(self):
        """单条件直接返回（strip 后）。"""
        assert repo._combine_filter("enterprise_id == 1") == "enterprise_id == 1"
        # 带 whitespace 被 strip
        assert repo._combine_filter("  enterprise_id == 1  ") == "enterprise_id == 1"

    def test_multiple_conditions_joined_by_and(self):
        """多条件用 ' and ' 连接。"""
        result = repo._combine_filter(
            "enterprise_id == 1",
            "category_id in [1,2]",
        )
        assert result == "enterprise_id == 1 and category_id in [1,2]"

    def test_none_in_middle_ignored(self):
        """中间 None / 空串被忽略。"""
        result = repo._combine_filter(
            "enterprise_id == 1",
            None,
            "",
            "category_id == 5",
        )
        assert result == "enterprise_id == 1 and category_id == 5"

    def test_strips_whitespace(self):
        """每段都被 strip。"""
        result = repo._combine_filter(
            "  enterprise_id == 1  ",
            "  category_id == 2  ",
        )
        assert result == "enterprise_id == 1 and category_id == 2"


# ==========================================
# output_fields 常量校验（v2 关键不变量）
# ==========================================
class TestOutputFieldsConstants:
    """v2 关键：所有 output_fields 必含 enterprise_id + category_id。

    防回归：未来误删字段会导致 filter 后无法回读这两个字段。
    """

    def test_sentence_search_fields(self):
        assert "enterprise_id" in repo._SENTENCE_OUTPUT_FIELDS_SEARCH
        assert "category_id" in repo._SENTENCE_OUTPUT_FIELDS_SEARCH
        # 关键检索字段
        assert "chunk_text" in repo._SENTENCE_OUTPUT_FIELDS_SEARCH
        assert "document_id" in repo._SENTENCE_OUTPUT_FIELDS_SEARCH

    def test_chapter_full_fields(self):
        f = repo._CHAPTER_OUTPUT_FIELDS_FULL
        assert "enterprise_id" in f
        assert "category_id" in f
        # chapter 特有字段（document_rag 没有）
        assert "tables" in f
        assert "images" in f

    def test_chapter_bm25_fields(self):
        f = repo._CHAPTER_OUTPUT_FIELDS_BM25
        assert "enterprise_id" in f
        assert "category_id" in f
        assert "document_id" in f  # 用于聚合

    def test_chapter_list_fields(self):
        f = repo._CHAPTER_OUTPUT_FIELDS_LIST
        assert "enterprise_id" in f
        assert "category_id" in f
        # list 用，不应含长文本
        assert "chapter_text" not in f


# ==========================================
# asearch_sentences filter_expr 透传
# ==========================================
class TestAsyncSearchFilterExpr:
    async def test_asearch_sentences_with_filter(self):
        """filter_expr 非空 → 透传给 client.search 的 filter 参数。"""
        client = AsyncMock()
        client.search.return_value = [[]]  # 空 res

        await repo.asearch_sentences(
            client,
            query_vector=[0.1] * 2048,
            limit=10,
            filter_expr="enterprise_id == 1 and category_id in [1,2]",
        )

        # 验证 client.search 调用参数
        client.search.assert_awaited_once()
        kwargs = client.search.await_args.kwargs
        assert kwargs["filter"] == "enterprise_id == 1 and category_id in [1,2]"
        assert kwargs["collection_name"] == SENTENCE_COLL
        assert kwargs["anns_field"] == "dense_vector"
        assert kwargs["limit"] == 10
        assert "enterprise_id" in kwargs["output_fields"]

    async def test_asearch_sentences_filter_none_passes_empty(self):
        """filter_expr=None → 传 '' 给 client（Milvus 行为：空 filter = 全表）。"""
        client = AsyncMock()
        client.search.return_value = [[]]

        await repo.asearch_sentences(client, [0.1] * 4, limit=5)

        kwargs = client.search.await_args.kwargs
        assert kwargs["filter"] == ""

    async def test_asearch_sentences_filter_empty_string_passes_empty(self):
        """filter_expr='' → 也传 ''（与 None 等价）。"""
        client = AsyncMock()
        client.search.return_value = [[]]

        await repo.asearch_sentences(client, [0.1] * 4, limit=5, filter_expr="")

        kwargs = client.search.await_args.kwargs
        assert kwargs["filter"] == ""

    async def test_asearch_chapters_by_bm25_with_filter(self):
        """BM25 检索 filter_expr 透传。"""
        client = AsyncMock()
        client.search.return_value = [[]]

        await repo.asearch_chapters_by_bm25(
            client,
            query_text="国防法",
            limit=20,
            filter_expr="enterprise_id == 1",
        )

        kwargs = client.search.await_args.kwargs
        assert kwargs["filter"] == "enterprise_id == 1"
        assert kwargs["collection_name"] == CHAPTER_COLL
        assert kwargs["anns_field"] == "sparse_vector"
        # BM25 search_params
        assert kwargs["search_params"]["metric_type"] == "BM25"

    async def test_asearch_chapters_bm25_default_analyzer(self):
        """analyzer_name 默认 'default'。"""
        client = AsyncMock()
        client.search.return_value = [[]]

        await repo.asearch_chapters_by_bm25(client, "test", limit=5)

        kwargs = client.search.await_args.kwargs
        assert kwargs["search_params"]["analyzer_name"] == "default"

    async def test_asearch_chapters_bm25_custom_analyzer(self):
        """analyzer_name 可自定义（chinese/english/icu）。"""
        client = AsyncMock()
        client.search.return_value = [[]]

        await repo.asearch_chapters_by_bm25(
            client, "测试", limit=5, analyzer_name="chinese"
        )

        kwargs = client.search.await_args.kwargs
        assert kwargs["search_params"]["analyzer_name"] == "chinese"


# ==========================================
# aquery_chapters_by_document filter 合并
# ==========================================
class TestAsyncQueryFilterCombine:
    async def test_aquery_chapters_by_document_combines_doc_id_and_filter(self):
        """document_id 条件 + filter_expr 用 AND 合并。"""
        client = AsyncMock()
        client.query.return_value = []

        await repo.aquery_chapters_by_document(
            client,
            document_id=12345,
            filter_expr="enterprise_id == 1",
        )

        kwargs = client.query.await_args.kwargs
        # 合并后：document_id == 12345 and enterprise_id == 1
        assert (
            kwargs["filter"]
            == "document_id == 12345 and enterprise_id == 1"
        )
        assert kwargs["collection_name"] == CHAPTER_COLL

    async def test_aquery_chapters_by_document_no_filter(self):
        """filter_expr=None → 只有 document_id 条件。"""
        client = AsyncMock()
        client.query.return_value = []

        await repo.aquery_chapters_by_document(client, document_id=99)

        kwargs = client.query.await_args.kwargs
        assert kwargs["filter"] == "document_id == 99"

    async def test_aquery_all_chapters_with_filter(self):
        """aquery_all_chapters 透传 filter_expr。"""
        client = AsyncMock()
        client.query.return_value = []

        await repo.aquery_all_chapters(client, filter_expr="enterprise_id == 1")

        kwargs = client.query.await_args.kwargs
        assert kwargs["filter"] == "enterprise_id == 1"

    async def test_aquery_all_chapters_no_filter_fallback(self):
        """filter_expr=None → fallback 'document_id >= 0'。"""
        client = AsyncMock()
        client.query.return_value = []

        await repo.aquery_all_chapters(client)

        kwargs = client.query.await_args.kwargs
        assert kwargs["filter"] == "document_id >= 0"


# ==========================================
# adelete_by_document filter 合并
# ==========================================
class TestAsyncDeleteFilterCombine:
    async def test_adelete_by_document_combines_filter(self):
        """级联删 sentence + chapter，filter_expr 合并 document_id。"""
        client = AsyncMock()

        await repo.adelete_by_document(
            client,
            document_id=42,
            filter_expr="enterprise_id == 1",
        )

        # 应调 2 次 delete：先 sentence 后 chapter
        assert client.delete.await_count == 2

        first_kwargs = client.delete.await_args_list[0].kwargs
        second_kwargs = client.delete.await_args_list[1].kwargs
        expected_filter = "document_id == 42 and enterprise_id == 1"

        assert first_kwargs["filter"] == expected_filter
        assert first_kwargs["collection_name"] == SENTENCE_COLL
        assert second_kwargs["filter"] == expected_filter
        assert second_kwargs["collection_name"] == CHAPTER_COLL

    async def test_adelete_by_document_no_filter(self):
        """无 filter → 只按 document_id 删（v1 兼容）。"""
        client = AsyncMock()

        await repo.adelete_by_document(client, document_id=42)

        assert client.delete.await_count == 2
        kwargs = client.delete.await_args_list[0].kwargs
        assert kwargs["filter"] == "document_id == 42"

    async def test_adelete_chapters_by_document(self):
        """单集合 chapter 删，filter 合并。"""
        client = AsyncMock()

        await repo.adelete_chapters_by_document(
            client, document_id=7, filter_expr="enterprise_id == 2"
        )

        kwargs = client.delete.await_args.kwargs
        assert kwargs["filter"] == "document_id == 7 and enterprise_id == 2"
        assert kwargs["collection_name"] == CHAPTER_COLL

    async def test_adelete_sentences_by_document(self):
        """单集合 sentence 删，filter 合并。"""
        client = AsyncMock()

        await repo.adelete_sentences_by_document(
            client, document_id=7, filter_expr="enterprise_id == 2"
        )

        kwargs = client.delete.await_args.kwargs
        assert kwargs["filter"] == "document_id == 7 and enterprise_id == 2"
        assert kwargs["collection_name"] == SENTENCE_COLL


# ==========================================
# insert 短路 + 集合名
# ==========================================
class TestInsertShortCircuit:
    async def test_ainsert_chapters_empty_rows(self):
        """空 rows → 短路返 0，不调 client.insert。"""
        client = AsyncMock()
        rc = await repo.ainsert_chapters(client, [])
        assert rc == 0
        client.insert.assert_not_awaited()

    async def test_ainsert_sentences_empty_rows(self):
        client = AsyncMock()
        rc = await repo.ainsert_sentences(client, [])
        assert rc == 0
        client.insert.assert_not_awaited()

    async def test_ainsert_chapters_returns_row_count(self):
        """非空 rows → 调 insert，返回 rows 长度。"""
        client = AsyncMock()
        rows = [{"chapter_id": 1, "enterprise_id": 1, "category_id": -1}]
        rc = await repo.ainsert_chapters(client, rows)
        assert rc == 1
        client.insert.assert_awaited_once()
        kwargs = client.insert.await_args.kwargs
        assert kwargs["collection_name"] == CHAPTER_COLL
        assert kwargs["data"] is rows

    async def test_ainsert_sentences_returns_row_count(self):
        client = AsyncMock()
        rows = [
            {"chunk_text": "a", "enterprise_id": 1, "category_id": -1},
            {"chunk_text": "b", "enterprise_id": 1, "category_id": -1},
        ]
        rc = await repo.ainsert_sentences(client, rows)
        assert rc == 2
        kwargs = client.insert.await_args.kwargs
        assert kwargs["collection_name"] == SENTENCE_COLL


# ==========================================
# 同步版镜像（filter_expr 同样支持）
# ==========================================
class TestSyncMirrorFilterExpr:
    """同步版（无 a 前缀）的 filter_expr 透传行为应与 async 版一致。"""

    def test_search_sentences_filter_passthrough(self):
        """同步 search_sentences filter 透传。"""
        client = MagicMock()
        client.search.return_value = [[]]

        repo.search_sentences(
            client,
            query_vector=[0.1] * 4,
            limit=5,
            filter_expr="enterprise_id == 1",
        )

        kwargs = client.search.call_args.kwargs
        assert kwargs["filter"] == "enterprise_id == 1"
        assert kwargs["anns_field"] == "dense_vector"

    def test_search_chapters_bm25_filter_passthrough(self):
        client = MagicMock()
        client.search.return_value = [[]]

        repo.search_chapters_by_bm25(
            client, "test", limit=5, filter_expr="category_id in [1,2]"
        )

        kwargs = client.search.call_args.kwargs
        assert kwargs["filter"] == "category_id in [1,2]"
        assert kwargs["anns_field"] == "sparse_vector"

    def test_query_all_chapters_filter_fallback(self):
        client = MagicMock()
        client.query.return_value = []
        repo.query_all_chapters(client)
        kwargs = client.query.call_args.kwargs
        assert kwargs["filter"] == "document_id >= 0"

    def test_query_all_chapters_filter_passthrough(self):
        client = MagicMock()
        client.query.return_value = []
        repo.query_all_chapters(client, filter_expr="enterprise_id == 9")
        kwargs = client.query.call_args.kwargs
        assert kwargs["filter"] == "enterprise_id == 9"

    def test_delete_by_document_combines_filter(self):
        """同步级联删，filter 合并。"""
        client = MagicMock()
        repo.delete_by_document(client, document_id=10, filter_expr="enterprise_id == 1")

        assert client.delete.call_count == 2
        first_kwargs = client.delete.call_args_list[0].kwargs
        second_kwargs = client.delete.call_args_list[1].kwargs
        expected = "document_id == 10 and enterprise_id == 1"
        assert first_kwargs["filter"] == expected
        assert second_kwargs["filter"] == expected
        # 先 sentence 后 chapter
        assert first_kwargs["collection_name"] == SENTENCE_COLL
        assert second_kwargs["collection_name"] == CHAPTER_COLL


# ==========================================
# collection 管理（轻测试，只验调用）
# ==========================================
class TestCollectionManagement:
    async def test_adrop_collection(self):
        client = AsyncMock()
        await repo.adrop_collection(client, "test_coll")
        kwargs = client.drop_collection.await_args.kwargs
        assert kwargs["collection_name"] == "test_coll"

    async def test_ahas_collection(self):
        """控制面委托 sync 单例（pymilvus 2.5 AsyncMilvusClient 无 has_collection）。"""
        sync_client = MagicMock()
        sync_client.has_collection.return_value = True
        with patch.object(repo, "get_milvus_client", return_value=sync_client):
            result = await repo.ahas_collection(AsyncMock(), "test_coll")
        assert result is True
        assert sync_client.has_collection.call_args.kwargs["collection_name"] == "test_coll"

    async def test_alist_collections(self):
        sync_client = MagicMock()
        sync_client.list_collections.return_value = ["c1", "c2"]
        with patch.object(repo, "get_milvus_client", return_value=sync_client):
            result = await repo.alist_collections(AsyncMock())
        assert result == ["c1", "c2"]

    async def test_aget_collection_row_count(self):
        sync_client = MagicMock()
        sync_client.get_collection_stats.return_value = {"row_count": 42}
        with patch.object(repo, "get_milvus_client", return_value=sync_client):
            rc = await repo.aget_collection_row_count(AsyncMock(), "c1")
        assert rc == 42

    async def test_aget_collection_row_count_default(self):
        """stats 缺 row_count 时返 0。"""
        sync_client = MagicMock()
        sync_client.get_collection_stats.return_value = {}
        with patch.object(repo, "get_milvus_client", return_value=sync_client):
            rc = await repo.aget_collection_row_count(AsyncMock(), "c1")
        assert rc == 0
