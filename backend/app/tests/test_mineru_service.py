"""MinerU RAG service 层测试。

覆盖关键业务路径（所有外部依赖用 AsyncMock 模拟）：
- `aparse_preview`：正常路径 + 上传闸门 + 空 chapter
- `aparse_and_ingest`：幂等命中 + 正常入库 + 任一步失败回滚
- `ahierarchical_search` / `afulltext_search`：聚合 + seq 排序
- `_aaggregate`：小文档返回全部 / 大文档返回 top-N
- `tasks` 状态机：set_state / get_task / dedup 命中
- `rollback_ingest`：调 repo delete + raw_files cleanup
"""
from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _build_mineru_zip(
    content_list: list[dict],
    images: dict[str, bytes] | None = None,
    stem: str = "doc",
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{stem}_content_list.json",
            json.dumps(content_list, ensure_ascii=False),
        )
        for sha, blob in (images or {}).items():
            zf.writestr(f"images/{sha}.jpg", blob)
    return buf.getvalue()


# ==========================================
# aparse_preview
# ==========================================
class TestAparsePreview:
    async def test_happy_path_returns_preview_response(self):
        from app.agent.rag.mineru_rag import service

        zip_bytes = _build_mineru_zip(
            [
                {"type": "text", "text": "前言内容"},
                {"type": "text", "text": "第一章", "text_level": 1},
                {"type": "text", "text": "第一章正文"},
                {
                    "type": "table",
                    "table_body": "<table></table>",
                    "table_caption": ["表一 标题"],
                    "page_idx": 2,
                },
            ]
        )
        with patch.object(service, "call_mineru", new=AsyncMock(return_value=zip_bytes)):
            result = await service.aparse_preview(
                file_bytes=b"%PDF-1.4",
                filename="x.pdf",
                mime="application/pdf",
                document_title="测试文档",
            )

        assert result.document_title == "测试文档"
        # chapter 0（前言）有 paragraphs 不被丢弃；chapter 1 是 text_level=1 触发的新章节
        assert len(result.chapters) == 2
        ch = result.chapters[1]
        assert ch.chapter_title == "第一章"
        assert "第一章正文" in ch.paragraphs
        # v10：chapter_text = "\n".join(paragraphs)，便于前端直接展示
        assert ch.chapter_text == "\n".join(ch.paragraphs)
        assert "第一章正文" in ch.chapter_text
        # 前言 chapter 的 chapter_text 也应为 join 结果
        preface = result.chapters[0]
        assert preface.chapter_text == "\n".join(preface.paragraphs)
        assert len(ch.tables) == 1
        assert ch.tables[0].table_title == "表一 标题"
        assert result.table_count == 1

    async def test_rejects_bad_mime_with_415(self):
        from fastapi import HTTPException
        from app.agent.rag.mineru_rag import service

        with pytest.raises(HTTPException) as exc:
            await service.aparse_preview(
                file_bytes=b"hello",
                filename="x.txt",
                mime="text/plain",
                document_title="x",
            )
        assert exc.value.status_code == 415

    async def test_propagates_mineru_failure(self):
        from app.agent.rag.mineru_rag import service

        with patch.object(
            service, "call_mineru", new=AsyncMock(side_effect=RuntimeError("boom"))
        ):
            with pytest.raises(RuntimeError, match="boom"):
                await service.aparse_preview(
                    file_bytes=b"%PDF-1.4",
                    filename="x.pdf",
                    mime="application/pdf",
                    document_title="x",
                )


# ==========================================
# aparse_and_ingest
# ==========================================
class TestAparseAndIngest:
    async def test_idempotent_hit_returns_already_ingested(self):
        """content_sha256 命中 Redis dedup → 立即返回，不调 call_mineru。"""
        from app.agent.rag.mineru_rag import service

        mock_call_mineru = AsyncMock()
        mock_get_dedup = AsyncMock(return_value=42)
        mock_set_dedup = AsyncMock()

        with (
            patch.object(service, "call_mineru", new=mock_call_mineru),
            patch.object(service.task_store, "get_dedup_document_id", new=mock_get_dedup),
            patch.object(service.task_store, "set_dedup_document_id", new=mock_set_dedup),
        ):
            result = await service.aparse_and_ingest(
                file_bytes=b"%PDF-1.4",
                filename="x.pdf",
                mime="application/pdf",
                document_title="x",
                enterprise_id=1,
            )

        assert result.already_ingested is True
        assert result.inserted_chapters == 0
        mock_call_mineru.assert_not_awaited()
        mock_set_dedup.assert_not_awaited()

    async def test_happy_path_persists_and_indexes(self):
        """正常入库：按序调 save_original → call_mineru → repo.ainsert_chapters
        → embeddings.aembed_documents → repo.ainsert_sentences → finalize_meta
        → set_dedup_document_id。"""
        from app.agent.rag.mineru_rag import service

        zip_bytes = _build_mineru_zip(
            [{"type": "text", "text": "一段正文"}]
        )

        mock_call_mineru = AsyncMock(return_value=zip_bytes)
        mock_get_dedup = AsyncMock(return_value=None)
        mock_set_dedup = AsyncMock()
        mock_get_client = AsyncMock(return_value=MagicMock())
        mock_ensure = AsyncMock()
        mock_save_orig = MagicMock()
        mock_save_images = MagicMock(return_value=[("sha1", "rel/path")])
        mock_finalize = MagicMock()
        mock_ainsert_chapters = AsyncMock(return_value=1)
        mock_ainsert_sentences = AsyncMock(return_value=5)
        mock_embeddings = MagicMock()
        mock_embeddings.aembed_documents = AsyncMock(return_value=[[0.1] * 2048])

        with (
            patch.object(service, "call_mineru", new=mock_call_mineru),
            patch.object(service.task_store, "get_dedup_document_id", new=mock_get_dedup),
            patch.object(service.task_store, "set_dedup_document_id", new=mock_set_dedup),
            patch.object(service, "get_async_milvus_client", new=mock_get_client),
            patch.object(service, "aensure_collections", new=mock_ensure),
            patch.object(service.raw_files, "save_original", new=mock_save_orig),
            patch.object(service.raw_files, "save_images", new=mock_save_images),
            patch.object(service.raw_files, "finalize_meta", new=mock_finalize),
            patch.object(service.repo, "ainsert_chapters", new=mock_ainsert_chapters),
            patch.object(service.repo, "ainsert_sentences", new=mock_ainsert_sentences),
            patch.object(service, "embeddings", new=mock_embeddings),
        ):
            result = await service.aparse_and_ingest(
                file_bytes=b"%PDF-1.4",
                filename="x.pdf",
                mime="application/pdf",
                document_title="my doc",
                enterprise_id=1,
            )

        assert result.already_ingested is False
        assert result.inserted_chapters == 1
        assert result.inserted_sentences == 5
        mock_call_mineru.assert_awaited_once()
        mock_ainsert_chapters.assert_awaited_once()
        mock_embeddings.aembed_documents.assert_awaited_once()
        mock_ainsert_sentences.assert_awaited_once()
        mock_set_dedup.assert_awaited_once()
        mock_finalize.assert_called_once()

    async def test_rolls_back_on_repo_failure(self):
        """repo.ainsert_sentences 抛异常 → 必须 trigger rollback + 重抛。"""
        from app.agent.rag.mineru_rag import service

        zip_bytes = _build_mineru_zip([{"type": "text", "text": "x"}])
        rollback_calls: list[int] = []

        async def fake_rollback(doc_id, *, drop_files=True):
            rollback_calls.append(doc_id)

        with (
            patch.object(service, "call_mineru", new=AsyncMock(return_value=zip_bytes)),
            patch.object(service.task_store, "get_dedup_document_id", new=AsyncMock(return_value=None)),
            patch.object(service.task_store, "set_dedup_document_id", new=AsyncMock()),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service, "aensure_collections", new=AsyncMock()),
            patch.object(service.raw_files, "save_original", new=MagicMock()),
            patch.object(service.raw_files, "save_images", new=MagicMock(return_value=[])),
            patch.object(service.raw_files, "finalize_meta", new=MagicMock()),
            patch.object(service.repo, "ainsert_chapters", new=AsyncMock(return_value=1)),
            patch.object(
                service.repo,
                "ainsert_sentences",
                new=AsyncMock(side_effect=RuntimeError("milvus down")),
            ),
            patch.object(service, "embeddings", new=MagicMock(
                aembed_documents=AsyncMock(return_value=[[0.1] * 2048])
            )),
            patch.object(service, "rollback_ingest", new=fake_rollback),
        ):
            with pytest.raises(RuntimeError, match="milvus down"):
                await service.aparse_and_ingest(
                    file_bytes=b"%PDF-1.4",
                    filename="x.pdf",
                    mime="application/pdf",
                    document_title="rb doc",
                    enterprise_id=1,
                )

        assert len(rollback_calls) == 1, "rollback must be triggered on failure"

    async def test_raises_when_adapter_produces_zero_chapters(self):
        """adapter 兜底：若 adapt 返回空 chapters 列表，service 必须 RuntimeError。

        v10.1 后 adapter 总会保留 preface chapter，此路径在正常调用下不可达；
        但 service 的兜底检查仍保留，用 mock 模拟 adapt 返回空列表来覆盖该分支。
        """
        from app.agent.rag.mineru_rag import service

        empty_parse_result = MagicMock()
        empty_parse_result.chapters = []
        empty_parse_result.images_zip_bytes = {}
        empty_parse_result.document_title = "empty doc"

        with (
            patch.object(service, "call_mineru", new=AsyncMock(return_value=b"zip")),
            patch.object(service, "adapt", new=MagicMock(return_value=empty_parse_result)),
            patch.object(service.task_store, "get_dedup_document_id", new=AsyncMock(return_value=None)),
            patch.object(service.raw_files, "save_original", new=MagicMock()),
        ):
            with pytest.raises(RuntimeError, match="0 non-empty chapters"):
                await service.aparse_and_ingest(
                    file_bytes=b"%PDF-1.4",
                    filename="x.pdf",
                    mime="application/pdf",
                    document_title="empty doc",
                    enterprise_id=1,
                )


# ==========================================
# ahierarchical_search / afulltext_search
# ==========================================
class TestSearch:
    async def test_dense_search_returns_chapters_sorted_with_tables(self):
        """sentence 命中 → 聚合 chapter → tables 按 seq 升序。"""
        from app.agent.rag.mineru_rag import service
        from app.core.config import settings

        CHAR_COUNT_THRESHOLD = settings.rag_char_count_threshold
        TOP_CHAPTERS = settings.rag_top_chapters

        doc_id = 12345
        # 大文档：总字数 >= CHAR_COUNT_THRESHOLD 触发 top-N 分支
        big_text = "x" * (CHAR_COUNT_THRESHOLD + 100)
        tables_json = json.dumps(
            [
                {"seq": 5, "table_title": "T5", "table_html": "<a/>", "table_markdown": "", "page_idx": 0},
                {"seq": 1, "table_title": "T1", "table_html": "<b/>", "table_markdown": "", "page_idx": 1},
            ]
        )

        sentence_hits = [
            {
                "entity": {
                    "document_id": doc_id,
                    "chapter_id": 2,
                    "chunk_text": "...",
                    "document_title": "Doc",
                },
                "distance": 0.88,
            }
        ]
        # 给 3 个 chapter，只有 C2 有 sentence hit；TOP_CHAPTERS=2 → 返回 C2 + 另一个
        chapter_rows = [
            {
                "chapter_id": 2,
                "document_id": doc_id,
                "document_title": "Doc",
                "chapter_title": "C2",
                "chapter_text": big_text,
                "char_count": len(big_text),
                "tables": tables_json,
                "images": "[]",
            },
            {
                "chapter_id": 1,
                "document_id": doc_id,
                "document_title": "Doc",
                "chapter_title": "C1",
                "chapter_text": "x" * 100,
                "char_count": 100,
                "tables": "[]",
                "images": "[]",
            },
            {
                "chapter_id": 3,
                "document_id": doc_id,
                "document_title": "Doc",
                "chapter_title": "C3",
                "chapter_text": "y" * 100,
                "char_count": 100,
                "tables": "[]",
                "images": "[]",
            },
        ]

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=sentence_hits)),
            patch.object(service.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=chapter_rows)),
        ):
            results = await service.ahierarchical_search("test", enterprise_id=1)

        assert len(results) == 1
        doc = results[0]
        assert doc.document_id == doc_id
        assert doc.document_score == 0.88
        # 大文档 → top-N chapter
        assert len(doc.chapters) == TOP_CHAPTERS
        # C2 因为 sentence hit 排第一（按 chap_score 降序）
        ch_c2 = next(c for c in doc.chapters if c.chapter_id == 2)
        # tables 按 seq 升序
        assert [t.seq for t in ch_c2.tables] == [1, 5]
        # sentence_hits 带回前端
        assert len(doc.sentence_hits) == 1

    async def test_dense_search_empty_hits_returns_empty_list(self):
        from app.agent.rag.mineru_rag import service

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=[])),
        ):
            results = await service.ahierarchical_search("nothing", enterprise_id=1)

        assert results == []

    async def test_fulltext_search_returns_chapters_without_sentence_hits(self):
        """BM25 路径不返回 sentence_hits。"""
        from app.agent.rag.mineru_rag import service
        from app.core.config import settings

        CHAR_COUNT_THRESHOLD = settings.rag_char_count_threshold

        doc_id = 999
        big_text = "y" * (CHAR_COUNT_THRESHOLD + 50)
        bm25_hits = [
            {
                "entity": {
                    "document_id": doc_id,
                    "chapter_id": 1,
                    "document_title": "Doc",
                },
                "distance": 1.5,
            }
        ]
        chapter_rows = [
            {
                "chapter_id": 1,
                "document_id": doc_id,
                "document_title": "Doc",
                "chapter_title": "C1",
                "chapter_text": big_text,
                "char_count": len(big_text),
                "tables": "[]",
                "images": "[]",
            }
        ]

        with (
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_chapters_by_bm25", new=AsyncMock(return_value=bm25_hits)),
            patch.object(service.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=chapter_rows)),
        ):
            results = await service.afulltext_search("test", enterprise_id=1)

        assert len(results) == 1
        assert results[0].sentence_hits == []

    async def test_small_doc_returns_all_chapters(self):
        """doc_char_count < CHAR_COUNT_THRESHOLD → 返回所有 chapter（按 chapter_id 升序）。"""
        from app.agent.rag.mineru_rag import service
        from app.core.config import settings

        CHAR_COUNT_THRESHOLD = settings.rag_char_count_threshold

        doc_id = 1
        sentence_hits = [
            {
                "entity": {"document_id": doc_id, "chapter_id": 2, "document_title": "D", "chunk_text": "..."},
                "distance": 0.5,
            }
        ]
        # 3 个 chapter 都很小，总字数 < 阈值
        chapter_rows = [
            {"chapter_id": 3, "document_id": doc_id, "document_title": "D", "chapter_title": "C3", "chapter_text": "x" * 30, "char_count": 30, "tables": "[]", "images": "[]"},
            {"chapter_id": 1, "document_id": doc_id, "document_title": "D", "chapter_title": "C1", "chapter_text": "y" * 30, "char_count": 30, "tables": "[]", "images": "[]"},
            {"chapter_id": 2, "document_id": doc_id, "document_title": "D", "chapter_title": "C2", "chapter_text": "z" * 30, "char_count": 30, "tables": "[]", "images": "[]"},
        ]
        assert sum(c["char_count"] for c in chapter_rows) < CHAR_COUNT_THRESHOLD

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=sentence_hits)),
            patch.object(service.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=chapter_rows)),
        ):
            results = await service.ahierarchical_search("x", enterprise_id=1)

        assert len(results) == 1
        chapters = results[0].chapters
        assert [c.chapter_id for c in chapters] == [1, 2, 3]


# ==========================================
# 相关性阈值过滤（_filter_docs_by_threshold）
# ==========================================
def _threshold_hits(specs: list[tuple[int, int, float]]) -> list[dict]:
    """构造 Milvus hit：specs = [(doc_id, chapter_id, distance), ...]"""
    return [
        {
            "entity": {
                "document_id": d,
                "chapter_id": c,
                "chunk_text": "x",
                "document_title": f"doc{d}",
            },
            "distance": s,
        }
        for d, c, s in specs
    ]


def _threshold_chapter_rows(doc_ids: list[int]) -> list[dict]:
    """每个 doc 一个小 chapter（字数 < CHAR_COUNT_THRESHOLD 走整篇返回模式）。"""
    return [
        {
            "chapter_id": 1,
            "document_id": d,
            "document_title": f"doc{d}",
            "chapter_title": f"C{d}",
            "chapter_text": "x" * 100,
            "char_count": 100,
            "tables": "[]",
            "images": "[]",
        }
        for d in doc_ids
    ]


class TestThresholdFiltering:
    """dense / BM25 文档级相关性阈值过滤。"""

    async def test_threshold_zero_keeps_all(self):
        """threshold=0 不过滤（向后兼容），mode 不含过滤字样。"""
        from app.agent.rag.mineru_rag import service

        hits = _threshold_hits([(1, 1, 0.88), (2, 1, 0.60), (3, 1, 0.30)])

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=hits)),
            patch.object(service.repo, "aquery_chapters_by_document",
                         new=AsyncMock(return_value=_threshold_chapter_rows([1, 2, 3]))),
            patch.object(service, "DENSE_SCORE_THRESHOLD", 0.0),
            patch.object(service, "TOP_DOCS", 3),
        ):
            results = await service.ahierarchical_search("test", enterprise_id=1)

        assert {r.document_id for r in results} == {1, 2, 3}
        assert all("过滤" not in r.retrieval_mode for r in results)

    async def test_threshold_filters_noise_docs(self):
        """0.40 阈值：0.505 保留，0.364 / 0.228 被滤；mode 含阈值与保留数。"""
        from app.agent.rag.mineru_rag import service

        hits = _threshold_hits([(1, 1, 0.505), (2, 1, 0.364), (3, 1, 0.228)])

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=hits)),
            patch.object(service.repo, "aquery_chapters_by_document",
                         new=AsyncMock(return_value=_threshold_chapter_rows([1]))),
            patch.object(service, "DENSE_SCORE_THRESHOLD", 0.40),
        ):
            results = await service.ahierarchical_search("test", enterprise_id=1)

        assert len(results) == 1
        assert results[0].document_id == 1
        assert results[0].document_score == pytest.approx(0.505)
        assert "阈值0.40" in results[0].retrieval_mode
        assert "保留1篇" in results[0].retrieval_mode

    async def test_all_below_threshold_returns_empty(self):
        """全部低于阈值 → 空列表（tools 层兜底「未命中任何文档」）。"""
        from app.agent.rag.mineru_rag import service

        hits = _threshold_hits([(1, 1, 0.30), (2, 1, 0.25)])

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=hits)),
            patch.object(service.repo, "aquery_chapters_by_document",
                         new=AsyncMock(return_value=[])),
            patch.object(service, "DENSE_SCORE_THRESHOLD", 0.40),
        ):
            results = await service.ahierarchical_search("test", enterprise_id=1)

        assert results == []

    async def test_bm25_threshold_filters(self):
        """BM25 路径独立阈值：1.5 保留，0.8 被滤。"""
        from app.agent.rag.mineru_rag import service

        hits = _threshold_hits([(10, 1, 1.5), (20, 1, 0.8)])

        with (
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_chapters_by_bm25", new=AsyncMock(return_value=hits)),
            patch.object(service.repo, "aquery_chapters_by_document",
                         new=AsyncMock(return_value=_threshold_chapter_rows([10]))),
            patch.object(service, "BM25_SCORE_THRESHOLD", 1.0),
        ):
            results = await service.afulltext_search("test", enterprise_id=1)

        assert len(results) == 1
        assert results[0].document_id == 10
        assert results[0].retrieval_mode.startswith("[fulltext]")
        assert "阈值1.00" in results[0].retrieval_mode

    async def test_nan_score_doc_filtered_without_crash(self):
        """NaN 分数防御：不 crash，NaN doc 视为 0 分被滤。"""
        from app.agent.rag.mineru_rag import service

        hits = _threshold_hits([(1, 1, 0.50), (2, 1, float("nan"))])

        with (
            patch.object(service, "embeddings", new=MagicMock(
                aembed_query=AsyncMock(return_value=[0.1] * 2048)
            )),
            patch.object(service, "get_async_milvus_client", new=AsyncMock(return_value=MagicMock())),
            patch.object(service.repo, "asearch_sentences", new=AsyncMock(return_value=hits)),
            patch.object(service.repo, "aquery_chapters_by_document",
                         new=AsyncMock(return_value=_threshold_chapter_rows([1]))),
            patch.object(service, "DENSE_SCORE_THRESHOLD", 0.40),
        ):
            results = await service.ahierarchical_search("test", enterprise_id=1)

        assert [r.document_id for r in results] == [1]

    async def test_helper_direct_semantics(self):
        """_filter_docs_by_threshold 纯函数语义：排序 / 过滤 / 计数。"""
        from app.agent.rag.mineru_rag.service import _filter_docs_by_threshold

        # threshold=0：只排序不过滤
        kept, dropped = _filter_docs_by_threshold({1: 0.3, 2: 0.9}, 0.0)
        assert kept == [2, 1] and dropped == 0

        # 正常过滤
        kept, dropped = _filter_docs_by_threshold({1: 0.3, 2: 0.9, 3: 0.5}, 0.5)
        assert kept == [2, 3] and dropped == 1

        # 空输入
        assert _filter_docs_by_threshold({}, 0.5) == ([], 0)


# ==========================================
# tasks（Redis 异步任务状态机）
# ==========================================
class TestTaskStore:
    async def test_create_task_returns_id_and_initial_state(self):
        from app.agent.rag.mineru_rag import tasks as task_store

        mock_redis = MagicMock()
        mock_redis.set = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)

        with patch.object(task_store, "str_redis_client", new=mock_redis):
            task_id = await task_store.create_task()

        assert isinstance(task_id, str) and len(task_id) > 0
        mock_redis.set.assert_awaited()

    async def test_set_state_rejects_invalid_state(self):
        from app.agent.rag.mineru_rag import tasks as task_store

        mock_redis = MagicMock()
        with patch.object(task_store, "str_redis_client", new=mock_redis):
            with pytest.raises(ValueError, match="invalid"):
                await task_store.set_state("xxx", "bad_state")

    async def test_set_then_get_roundtrip(self):
        from app.agent.rag.mineru_rag import tasks as task_store

        store: dict[str, str] = {}

        async def fake_set(key, value, ex=None):
            store[key] = value

        async def fake_get(key):
            return store.get(key)

        mock_redis = MagicMock()
        mock_redis.set = AsyncMock(side_effect=fake_set)
        mock_redis.get = AsyncMock(side_effect=fake_get)

        with patch.object(task_store, "str_redis_client", new=mock_redis):
            await task_store.create_task()
            # create_task 已经写了一个 pending 任务，再 set_state 更新到 parsing
            # 但 create_task 的 task_id 是随机的，set_state 需要同一个 id
            # 这里简单测：直接构造一个 task_id，set_state 因 get 返回 None 会静默返回
            await task_store.set_state("task-x", "parsing", progress=20)
            snap = await task_store.get_task("task-x")
            # task-x 在 fake_get 下不存在（因为 create_task 用的是随机 id）
            assert snap is None

    async def test_set_state_updates_existing_task(self):
        """create_task 写入 → set_state 更新 → get 读回最新状态。"""
        from app.agent.rag.mineru_rag import tasks as task_store

        store: dict[str, str] = {}

        async def fake_set(key, value, ex=None):
            store[key] = value

        async def fake_get(key):
            return store.get(key)

        mock_redis = MagicMock()
        mock_redis.set = AsyncMock(side_effect=fake_set)
        mock_redis.get = AsyncMock(side_effect=fake_get)

        with patch.object(task_store, "str_redis_client", new=mock_redis):
            task_id = await task_store.create_task()
            await task_store.set_state(task_id, "parsing", progress=20)
            snap = await task_store.get_task(task_id)

        assert snap is not None
        assert snap["state"] == "parsing"
        assert snap["progress"] == 20


# ==========================================
# rollback
# ==========================================
async def test_rollback_calls_repo_delete_and_raw_files_cleanup():
    from app.agent.rag.mineru_rag import rollback, repository as repo
    from app.agent.rag.mineru_rag import raw_files

    with (
        patch.object(repo, "adelete_by_document", new=AsyncMock()) as mock_repo_del,
        patch.object(raw_files, "cleanup_document", new=MagicMock()) as mock_cleanup,
        patch.object(rollback, "get_async_milvus_client", new=AsyncMock()),
    ):
        await rollback.rollback_ingest(123, drop_files=True)

    mock_repo_del.assert_awaited_once()
    # 第二个位置参数是 document_id
    args = mock_repo_del.await_args.args
    assert args[1] == 123
    mock_cleanup.assert_called_once_with(123)


async def test_rollback_without_drop_files_skips_cleanup():
    from app.agent.rag.mineru_rag import rollback, repository as repo
    from app.agent.rag.mineru_rag import raw_files

    with (
        patch.object(repo, "adelete_by_document", new=AsyncMock()),
        patch.object(raw_files, "cleanup_document", new=MagicMock()) as mock_cleanup,
        patch.object(rollback, "get_async_milvus_client", new=AsyncMock()),
    ):
        await rollback.rollback_ingest(123, drop_files=False)

    mock_cleanup.assert_not_called()


async def test_rollback_swallows_milvus_failure_and_still_cleans_files():
    """Milvus delete 抛异常时，文件清理仍应执行（rollback 必须幂等完整）。"""
    from app.agent.rag.mineru_rag import rollback, repository as repo
    from app.agent.rag.mineru_rag import raw_files

    with (
        patch.object(
            repo,
            "adelete_by_document",
            new=AsyncMock(side_effect=RuntimeError("milvus gone")),
        ),
        patch.object(raw_files, "cleanup_document", new=MagicMock()) as mock_cleanup,
        patch.object(rollback, "get_async_milvus_client", new=AsyncMock()),
    ):
        # 不应该抛
        await rollback.rollback_ingest(123, drop_files=True)

    mock_cleanup.assert_called_once_with(123)
