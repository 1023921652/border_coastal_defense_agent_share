"""MinerU RAG 数据访问层。

与 document_rag/repository.py 同构，差异：
- chapter 集合 output_fields 多 `tables` / `images` 2 字段
- 新增 `adelete_by_document` / `delete_by_document`：级联删 chapter + sentence（供 rollback 调用）
- v2：search 函数支持 `filter_expr` 透传（用于 enterprise_id + category_id 过滤）
- v2：query_all_chapters / query_chapters_by_document 支持叠加 filter_expr
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from pymilvus import AsyncMilvusClient, MilvusClient

from app.core.config import settings
from app.agent.rag.mineru_rag.milvus_client import get_milvus_client

logger = logging.getLogger(__name__)


# ==========================================
# output_fields 常量（v2 加 enterprise_id + category_id）
# ==========================================
# 父子检索（dense）：sentence 集合
_SENTENCE_OUTPUT_FIELDS_SEARCH = [
    "document_id",
    "chapter_id",
    "chunk_text",
    "chunk_index",
    "document_title",
    "chapter_title",
    "enterprise_id",
    "category_id",
]

# chapter 集合：完整字段（按 doc 列出 chapter 详情用）
_CHAPTER_OUTPUT_FIELDS_FULL = [
    "chapter_id",
    "chapter_title",
    "chapter_text",
    "char_count",
    "document_title",
    "tables",
    "images",
    "enterprise_id",
    "category_id",
]

# chapter 集合：BM25 检索（带 document_id 用于聚合）
_CHAPTER_OUTPUT_FIELDS_BM25 = [
    "document_id",
    "chapter_id",
    "document_title",
    "chapter_title",
    "chapter_text",
    "char_count",
    "tables",
    "images",
    "enterprise_id",
    "category_id",
]

# chapter 集合：list 用（轻量，不含长文本）
_CHAPTER_OUTPUT_FIELDS_LIST = [
    "document_id",
    "document_title",
    "chapter_id",
    "char_count",
    "enterprise_id",
    "category_id",
]


def _combine_filter(*conditions: str | None) -> str:
    """合并多个 Milvus filter 条件为 AND 表达式；忽略 None / 空串。

    例：_combine_filter("enterprise_id == 1", "category_id in [1,2]", None)
       → "enterprise_id == 1 and category_id in [1,2]"
    无任何有效条件时返 "document_id >= 0"（命中全表，与历史行为一致）。
    """
    parts = [c.strip() for c in conditions if c and c.strip()]
    if not parts:
        return "document_id >= 0"
    return " and ".join(parts)


# ==========================================
# insert
# ==========================================
def insert_chapters(client: MilvusClient, rows: list[dict]) -> int:
    if not rows:
        return 0
    client.insert(collection_name=settings.mineru_rag_chapter_coll, data=rows)
    return len(rows)


async def ainsert_chapters(client: AsyncMilvusClient, rows: list[dict]) -> int:
    if not rows:
        return 0
    await client.insert(collection_name=settings.mineru_rag_chapter_coll, data=rows)
    return len(rows)


def insert_sentences(client: MilvusClient, rows: list[dict]) -> int:
    if not rows:
        return 0
    client.insert(collection_name=settings.mineru_rag_sentence_coll, data=rows)
    return len(rows)


async def ainsert_sentences(client: AsyncMilvusClient, rows: list[dict]) -> int:
    if not rows:
        return 0
    await client.insert(collection_name=settings.mineru_rag_sentence_coll, data=rows)
    return len(rows)


# ==========================================
# search / query
# ==========================================
def search_sentences(
    client,
    query_vector,
    limit,
    filter_expr: str | None = None,
) -> list[dict[str, Any]]:
    """dense 检索 sentence（父子检索第一步）。

    filter_expr: 透传 Milvus filter（如 "enterprise_id == 1 and category_id in [1,2]"）。
                 None / 空串 → 不加过滤（与历史行为一致，仅 dev 全表搜）。
    """
    res = client.search(
        collection_name=settings.mineru_rag_sentence_coll,
        data=[query_vector],
        anns_field="dense_vector",
        search_params={"metric_type": "COSINE"},
        limit=limit,
        filter=filter_expr or "",
        output_fields=_SENTENCE_OUTPUT_FIELDS_SEARCH,
    )
    return res[0] if res else []


async def asearch_sentences(
    client,
    query_vector,
    limit,
    filter_expr: str | None = None,
) -> list[dict[str, Any]]:
    """async dense 检索 sentence。"""
    res = await client.search(
        collection_name=settings.mineru_rag_sentence_coll,
        data=[query_vector],
        anns_field="dense_vector",
        search_params={"metric_type": "COSINE"},
        limit=limit,
        filter=filter_expr or "",
        output_fields=_SENTENCE_OUTPUT_FIELDS_SEARCH,
    )
    return res[0] if res else []


def query_chapters_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> list[dict[str, Any]]:
    """按 document_id 列出所有 chapter（含全文 / tables / images）。

    filter_expr: 额外过滤（如 "enterprise_id == 1"），与 document_id 做 AND。
    """
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    return client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=doc_filter,
        output_fields=_CHAPTER_OUTPUT_FIELDS_FULL,
    )


async def aquery_chapters_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> list[dict[str, Any]]:
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    return await client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=doc_filter,
        output_fields=_CHAPTER_OUTPUT_FIELDS_FULL,
    )


def search_chapters_by_bm25(
    client,
    query_text,
    limit,
    analyzer_name="default",
    filter_expr: str | None = None,
):
    """BM25 全文检索 chapter。

    filter_expr: 透传 Milvus filter（如 "enterprise_id == 1 and category_id in [1,2]"）。
    """
    res = client.search(
        collection_name=settings.mineru_rag_chapter_coll,
        data=[query_text],
        anns_field="sparse_vector",
        search_params={"metric_type": "BM25", "analyzer_name": analyzer_name},
        limit=limit,
        filter=filter_expr or "",
        output_fields=_CHAPTER_OUTPUT_FIELDS_BM25,
    )
    return res[0] if res else []


async def asearch_chapters_by_bm25(
    client,
    query_text,
    limit,
    analyzer_name="default",
    filter_expr: str | None = None,
):
    """async BM25 全文检索 chapter。"""
    res = await client.search(
        collection_name=settings.mineru_rag_chapter_coll,
        data=[query_text],
        anns_field="sparse_vector",
        search_params={"metric_type": "BM25", "analyzer_name": analyzer_name},
        limit=limit,
        filter=filter_expr or "",
        output_fields=_CHAPTER_OUTPUT_FIELDS_BM25,
    )
    return res[0] if res else []


def query_all_chapters(client, filter_expr: str | None = None) -> list[dict[str, Any]]:
    """列出所有 chapter（list documents 接口用）。

    filter_expr: 必传 enterprise_id 过滤（v2 强制租户隔离）；None 时返全表（仅 dev 调试用）。
    """
    return client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=filter_expr or "document_id >= 0",
        output_fields=_CHAPTER_OUTPUT_FIELDS_LIST,
    )


async def aquery_all_chapters(client, filter_expr: str | None = None) -> list[dict[str, Any]]:
    """async 列出所有 chapter。

    filter_expr: 必传 enterprise_id 过滤（v2 强制租户隔离）。
    """
    return await client.query(
        collection_name=settings.mineru_rag_chapter_coll,
        filter=filter_expr or "document_id >= 0",
        output_fields=_CHAPTER_OUTPUT_FIELDS_LIST,
    )


# ==========================================
# delete
# ==========================================
def delete_chapters_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> None:
    """删指定 doc 的所有 chapter。

    filter_expr: 叠加 enterprise_id 过滤防跨租户误删（v2 强制）。
    """
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    client.delete(collection_name=settings.mineru_rag_chapter_coll, filter=doc_filter)


async def adelete_chapters_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> None:
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    await client.delete(collection_name=settings.mineru_rag_chapter_coll, filter=doc_filter)


def delete_sentences_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> None:
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    client.delete(collection_name=settings.mineru_rag_sentence_coll, filter=doc_filter)


async def adelete_sentences_by_document(
    client,
    document_id: int,
    filter_expr: str | None = None,
) -> None:
    doc_filter = _combine_filter(f"document_id == {int(document_id)}", filter_expr)
    await client.delete(collection_name=settings.mineru_rag_sentence_coll, filter=doc_filter)


def delete_by_document(client, document_id: int, filter_expr: str | None = None) -> None:
    """级联删 chapter + sentence（给 rollback 用，不计数）。

    filter_expr: 叠加 enterprise_id 防误删（v2 推荐）。
    """
    doc_id = int(document_id)
    combined = _combine_filter(f"document_id == {doc_id}", filter_expr)
    client.delete(collection_name=settings.mineru_rag_sentence_coll, filter=combined)
    client.delete(collection_name=settings.mineru_rag_chapter_coll, filter=combined)


async def adelete_by_document(client, document_id: int, filter_expr: str | None = None) -> None:
    """async 版级联删；幂等（不存在的 doc_id 不会报错）。"""
    doc_id = int(document_id)
    combined = _combine_filter(f"document_id == {doc_id}", filter_expr)
    await client.delete(collection_name=settings.mineru_rag_sentence_coll, filter=combined)
    await client.delete(collection_name=settings.mineru_rag_chapter_coll, filter=combined)


# ==========================================
# collection 管理
# ==========================================
def list_collections(client) -> list[str]:
    return client.list_collections()


async def alist_collections(client) -> list[str]:
    """pymilvus 2.5.x 的 AsyncMilvusClient 没有 list_collections（控制面），
    委托 sync 单例 + to_thread；client 参数保留仅为签名兼容（不再使用）。"""
    return await asyncio.to_thread(list_collections, get_milvus_client())


def has_collection(client, name: str) -> bool:
    return client.has_collection(collection_name=name)


async def ahas_collection(client, name: str) -> bool:
    """同 alist_collections：控制面方法委托 sync 单例。"""
    return await asyncio.to_thread(has_collection, get_milvus_client(), name)


def get_collection_row_count(client, name: str) -> int:
    stats = client.get_collection_stats(collection_name=name)
    return int(stats.get("row_count", 0))


async def aget_collection_row_count(client, name: str) -> int:
    """同 alist_collections：控制面方法委托 sync 单例。"""
    return await asyncio.to_thread(
        get_collection_row_count, get_milvus_client(), name
    )


def drop_collection(client, name: str) -> None:
    client.drop_collection(collection_name=name)


async def adrop_collection(client, name: str) -> None:
    await client.drop_collection(collection_name=name)
