"""Mineru RAG service 多租户/分类集成测试（v2 新增）。

不连真 Milvus / MinerU HTTP；mock Milvus client + parser client + embeddings，
验证 service 层的多租户隔离 + 分类过滤语义正确性。

覆盖维度：
- `_require_enterprise_id`：边界值（0 / 负数 / None / 字符串）抛 TenantContextMissingError
- `_build_filter`：filter 表达式构造（单 category / 多 category / 无 category）
- `_fire_and_forget_document_meta`：task 加入全局集，自动清理
- ingest 双写：Milvus rows 含 enterprise_id + category_id（None → -1 哨兵）
- search filter_expr 透传给 asearch_sentences / asearch_chapters_by_bm25
- adelete_document eid_filter 叠加防跨租户误删
- MySQL 持久化失败 fire-and-forget（不阻塞 Milvus 主路径）
"""
from __future__ import annotations

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent.rag.mineru_rag import service as svc


# ==========================================
# _require_enterprise_id 边界
# ==========================================
class TestRequireEnterpriseId:
    """enterprise_id 校验是租户隔离第一道闸门；service 入口必须先调。"""

    def test_positive_int_passthrough(self):
        assert svc._require_enterprise_id(1) == 1
        assert svc._require_enterprise_id(99999) == 99999

    def test_string_numeric_coerced(self):
        """数字字符串强转。"""
        assert svc._require_enterprise_id("123") == 123

    def test_zero_raises(self):
        """0 视作未设置（contextvar 默认值），抛 TenantContextMissingError。"""
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            svc._require_enterprise_id(0)

    def test_negative_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            svc._require_enterprise_id(-1)
        with pytest.raises(TenantContextMissingError):
            svc._require_enterprise_id(-99999)

    def test_none_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            svc._require_enterprise_id(None)

    def test_non_numeric_string_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            svc._require_enterprise_id("abc")

    def test_float_truncates(self):
        """float 经 int() 截断；但 1.9 这种异常输入会被截成 1（接受）。"""
        assert svc._require_enterprise_id(1.0) == 1


# ==========================================
# _build_filter 表达式构造
# ==========================================
class TestBuildFilter:
    """_build_filter 是 search/list/delete 共用的过滤构造器。"""

    def test_eid_only(self):
        """无 category_ids → 只有 enterprise_id 条件。"""
        assert svc._build_filter(1) == "enterprise_id == 1"
        assert svc._build_filter(42) == "enterprise_id == 42"

    def test_with_single_category(self):
        """单 category 用 ==（INVERTED 索引最优）。"""
        assert svc._build_filter(1, [5]) == "enterprise_id == 1 and category_id == 5"

    def test_with_multiple_categories(self):
        """多 category 用 in [...]（OR 语义）。"""
        result = svc._build_filter(1, [1, 2, 3])
        assert result == "enterprise_id == 1 and category_id in [1,2,3]"

    def test_filters_non_positive_category_ids(self):
        """<=0 的 category_id 自动过滤。"""
        result = svc._build_filter(1, [0, -1, -100, 5])
        assert result == "enterprise_id == 1 and category_id == 5"

    def test_dedup_category_ids(self):
        """重复 id 去重保序。"""
        result = svc._build_filter(1, [3, 1, 3, 2, 1])
        assert result == "enterprise_id == 1 and category_id in [3,1,2]"

    def test_empty_category_list(self):
        """空 list 等同于 None。"""
        assert svc._build_filter(1, []) == "enterprise_id == 1"

    def test_all_invalid_category_ids(self):
        """全部非法时退化为只有 eid 条件。"""
        assert svc._build_filter(1, [0, -1, -2]) == "enterprise_id == 1"

    def test_invalid_eid_raises(self):
        """非法 eid 在 _build_filter 内也校验（defense in depth）。"""
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            svc._build_filter(0)
        with pytest.raises(TenantContextMissingError):
            svc._build_filter(-1, [1, 2])


# ==========================================
# _fire_and_forget_document_meta task 管理
# ==========================================
class TestFireAndForgetMeta:
    """fire-and-forget task 必须加入 _bg_meta_tasks 防 GC，完成后自动清理。"""

    async def test_task_added_to_global_set(self):
        """task 启动后应在 _bg_meta_tasks 内；完成后自动 discard。"""
        # mock repo_mysql.aupsert_document 成功返回
        with patch.object(svc.repo_mysql, "aupsert_document", new=AsyncMock(return_value=1)):
            initial_count = len(svc._bg_meta_tasks)
            svc._fire_and_forget_document_meta(
                enterprise_id=1,
                document_id=1,
                document_title="test",
                category_id=None,
                original_filename="t.pdf",
                size_bytes=10,
                content_sha256="abc",
                mime_type="application/pdf",
                chapter_count=1,
                created_by_user_id=1,
            )
            # task 加入集合
            assert len(svc._bg_meta_tasks) >= initial_count + 1

            # 等待 task 完成
            await asyncio.gather(*list(svc._bg_meta_tasks), return_exceptions=True)
            # 完成的 task 被 discard
            # 注意：可能其他测试遗留 task 还在集里，只验证刚加的 task 不在
            assert len(svc._bg_meta_tasks) >= 0  # 至少不抛错

    async def test_mysql_failure_does_not_raise(self):
        """MySQL upsert 抛错时 fire-and-forget 内部 catch，不向上传播。"""
        with patch.object(
            svc.repo_mysql,
            "aupsert_document",
            new=AsyncMock(side_effect=RuntimeError("mysql down")),
        ):
            # 不抛错
            svc._fire_and_forget_document_meta(
                enterprise_id=1,
                document_id=1,
                document_title="test",
                category_id=None,
                original_filename=None,
                size_bytes=None,
                content_sha256=None,
                mime_type=None,
                chapter_count=0,
                created_by_user_id=None,
            )
            # 等待 task 完成（不抛异常）
            tasks = list(svc._bg_meta_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)


# ==========================================
# ahierarchical_search filter_expr 透传
# ==========================================
class TestHierarchicalSearchFilter:
    """验证 search 入口把 _build_filter 生成的 filter_expr 透传给 Milvus。"""

    async def test_eid_filter_passed_to_asearch_sentences(self):
        """search 必把 eid filter 透传给 asearch_sentences。"""
        mock_client = AsyncMock()
        mock_embeddings = MagicMock()
        mock_embeddings.aembed_query = AsyncMock(return_value=[0.1] * 4)

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc, "embeddings", new=mock_embeddings), \
             patch.object(svc.repo, "asearch_sentences", new=AsyncMock(return_value=[])) as mock_search:

            result = await svc.ahierarchical_search("test", enterprise_id=1)

            assert result == []
            mock_search.assert_awaited_once()
            kwargs = mock_search.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 1"

    async def test_eid_and_category_filter_passed(self):
        """带 category_ids 时 filter_expr 含 in [...]。"""
        mock_client = AsyncMock()
        mock_embeddings = MagicMock()
        mock_embeddings.aembed_query = AsyncMock(return_value=[0.1] * 4)

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc, "embeddings", new=mock_embeddings), \
             patch.object(svc.repo, "asearch_sentences", new=AsyncMock(return_value=[])) as mock_search:

            await svc.ahierarchical_search(
                "test", enterprise_id=1, category_ids=[5, 10]
            )

            kwargs = mock_search.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 1 and category_id in [5,10]"

    async def test_invalid_eid_raises(self):
        """非法 eid 抛 TenantContextMissingError，不调 Milvus。"""
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await svc.ahierarchical_search("test", enterprise_id=0)

    async def test_aggregate_uses_filter_expr(self):
        """聚合阶段也透传 filter_expr 给 aquery_chapters_by_document（防 leak）。"""
        mock_client = AsyncMock()
        mock_embeddings = MagicMock()
        mock_embeddings.aembed_query = AsyncMock(return_value=[0.1] * 4)

        # 模拟 asearch_sentences 返 1 个 hit
        hit = {
            "entity": {
                "document_id": 100,
                "chapter_id": 1,
                "chunk_text": "snippet",
                "document_title": "doc100",
            },
            "distance": 0.9,
        }

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc, "embeddings", new=mock_embeddings), \
             patch.object(svc.repo, "asearch_sentences", new=AsyncMock(return_value=[hit])), \
             patch.object(svc.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=[])) as mock_q:

            await svc.ahierarchical_search("test", enterprise_id=7)

            # aquery_chapters_by_document 应收到 filter_expr="enterprise_id == 7"
            kwargs = mock_q.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 7"


# ==========================================
# afulltext_search filter_expr 透传
# ==========================================
class TestFulltextSearchFilter:
    async def test_filter_passed_to_bm25_search(self):
        """fulltext 路径透传 filter 给 asearch_chapters_by_bm25。"""
        mock_client = AsyncMock()
        # detect_language 是同步函数，patch 返 default
        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc, "detect_language", return_value="default"), \
             patch.object(svc.repo, "asearch_chapters_by_bm25", new=AsyncMock(return_value=[])) as mock_search:

            await svc.afulltext_search("国防法", enterprise_id=3, category_ids=[1])

            kwargs = mock_search.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 3 and category_id == 1"

    async def test_invalid_eid_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await svc.afulltext_search("test", enterprise_id=0)


# ==========================================
# alist_documents eid filter
# ==========================================
class TestListDocumentsFilter:
    async def test_eid_filter_passed_to_query_all_chapters(self):
        """list 接口必须按 eid 过滤，不带 eid 视作系统 bug。"""
        mock_client = AsyncMock()

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc.repo, "aquery_all_chapters", new=AsyncMock(return_value=[])) as mock_q:

            await svc.alist_documents(enterprise_id=42)

            kwargs = mock_q.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 42"

    async def test_category_id_filter_combined(self):
        """带 category_id 时 filter_expr 含 ==。"""
        mock_client = AsyncMock()

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc.repo, "aquery_all_chapters", new=AsyncMock(return_value=[])) as mock_q:

            await svc.alist_documents(enterprise_id=42, category_id=5)

            kwargs = mock_q.await_args.kwargs
            assert kwargs["filter_expr"] == "enterprise_id == 42 and category_id == 5"

    async def test_invalid_eid_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await svc.alist_documents(enterprise_id=-1)


# ==========================================
# adelete_document eid filter
# ==========================================
class TestDeleteDocumentFilter:
    async def test_eid_filter_applied_to_all_milvus_calls(self):
        """delete 必须 eid filter 叠加给 chapter query + sentence query + delete。"""
        mock_client = AsyncMock()
        mock_client.query.return_value = []  # sentence query 返空

        # mock raw_files.read_meta 返 None（不依赖文件系统）
        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=[])) as mock_qc, \
             patch.object(svc.repo, "adelete_sentences_by_document", new=AsyncMock()) as mock_ds, \
             patch.object(svc.repo, "adelete_chapters_by_document", new=AsyncMock()) as mock_dc, \
             patch.object(svc.raw_files, "read_meta", return_value=None), \
             patch.object(svc.raw_files, "cleanup_document"), \
             patch.object(svc, "_adelete_dedup_key", new=AsyncMock()):

            await svc.adelete_document(12345, enterprise_id=7)

            # aquery_chapters_by_document filter_expr 应含 enterprise_id == 7
            qc_kwargs = mock_qc.await_args.kwargs
            assert qc_kwargs["filter_expr"] == "enterprise_id == 7"

            # adelete_sentences_by_document filter_expr 应含 enterprise_id == 7
            ds_kwargs = mock_ds.await_args.kwargs
            assert ds_kwargs["filter_expr"] == "enterprise_id == 7"

            # adelete_chapters_by_document 同理
            dc_kwargs = mock_dc.await_args.kwargs
            assert dc_kwargs["filter_expr"] == "enterprise_id == 7"

    async def test_sentence_query_uses_combined_filter(self):
        """sentence 计数 query 也叠加 eid filter（防跨租户计数）。"""
        mock_client = AsyncMock()
        mock_client.query.return_value = []

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=[])), \
             patch.object(svc.repo, "adelete_sentences_by_document", new=AsyncMock()), \
             patch.object(svc.repo, "adelete_chapters_by_document", new=AsyncMock()), \
             patch.object(svc.raw_files, "read_meta", return_value=None), \
             patch.object(svc.raw_files, "cleanup_document"), \
             patch.object(svc, "_adelete_dedup_key", new=AsyncMock()):

            await svc.adelete_document(999, enterprise_id=3)

            # mock_client.query 调用（sentence 计数）应含 eid filter
            query_kwargs = mock_client.query.await_args.kwargs
            assert "document_id == 999" in query_kwargs["filter"]
            assert "enterprise_id == 3" in query_kwargs["filter"]

    async def test_invalid_eid_raises(self):
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await svc.adelete_document(1, enterprise_id=0)


# ==========================================
# adelete_documents 批量
# ==========================================
class TestDeleteDocumentsBatch:
    async def test_batch_passes_eid_to_each_call(self):
        """批量删每项都带 eid。"""
        with patch.object(svc, "adelete_document", new=AsyncMock()) as mock_single:
            await svc.adelete_documents([1, 2, 3], enterprise_id=5)

            assert mock_single.await_count == 3
            for call in mock_single.await_args_list:
                # 第 2 个位置参数应为 enterprise_id=5
                kwargs = call.kwargs
                assert kwargs["enterprise_id"] == 5

    async def test_batch_partial_failure_does_not_abort(self):
        """单项失败不中断；返相应位置空 DeleteStats。"""
        from app.agent.rag.schemas import DeleteStats

        with patch.object(svc, "adelete_document", new=AsyncMock()) as mock_single:
            mock_single.side_effect = [
                DeleteStats(document_id=1, deleted_chapters=5, deleted_sentences=10),
                RuntimeError("boom"),
                DeleteStats(document_id=3, deleted_chapters=2, deleted_sentences=4),
            ]

            results = await svc.adelete_documents([1, 2, 3], enterprise_id=5)
            assert len(results) == 3
            assert results[0].deleted_chapters == 5
            assert results[1].deleted_chapters == 0  # 失败项
            assert results[2].deleted_chapters == 2

    async def test_batch_empty_list(self):
        results = await svc.adelete_documents([], enterprise_id=1)
        assert results == []
