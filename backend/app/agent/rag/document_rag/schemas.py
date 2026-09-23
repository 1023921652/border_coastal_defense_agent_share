"""Milvus 集合 schema 与索引定义。

两个集合：
- chapter_collection：物理存储 chapter + document 元数据，挂 BM25 函数（sparse_vector），
  字段索引 INVERTED（document_id / chapter_id / titles）方便反查。
- sentence_collection：dense vector HNSW，是父子查询的一级召回入口。

`ensure_collections(client)` 幂等：已存在则跳过（支持增量插入），不存在则按 schema 创建。
schema 升级时需手动 drop_collection 重建。
"""
from __future__ import annotations

import asyncio
import logging

from pymilvus import DataType, Function, FunctionType

from app.agent.rag.document_rag.milvus_client import get_milvus_client
from app.agent.rag.embedding import VECTOR_DIM
from app.agent.rag.milvus_lifecycle import ensure_loaded
from app.core.config import settings

logger = logging.getLogger(__name__)

# ==========================================
# 纯代码常量（schema 建库用；运行参数走 settings）
# ==========================================

# chapter_text 的多语言分词配置：写入时按 language 字段值选择 analyzer。
# by_field 的值必须正好等于 analyzers 的 key（detect_language 已保证）。
# 必须用 schemas.py 的 multi_analyzer_params= 传入（不是 analyzer_params=），
# 否则 pymilvus 按普通 analyzer 校验顶层字段会报 1100。
# default 用 {"tokenizer": "icu"}：ICU 对未匹配语言做通用兜底分词（官网推荐）。
MULTI_LANG_ANALYZER_PARAMS: dict = {
    "analyzers": {
        "english": {"type": "english"},
        "chinese": {"type": "chinese"},
        "default": {"tokenizer": "icu"},
    },
    "by_field": "language",
}

# 检索模式标记（写入 SearchResult.retrieval_mode）
RETRIEVAL_MODE_DENSE: str = "dense"
RETRIEVAL_MODE_FULLTEXT: str = "fulltext"


def _build_chapter_schema():
    schema = _new_schema()
    schema.add_field("id", DataType.INT64, is_primary=True, auto_id=True)
    schema.add_field("chapter_id", DataType.INT64)
    schema.add_field("document_id", DataType.INT64)
    schema.add_field("document_title", DataType.VARCHAR, max_length=512)
    schema.add_field("chapter_title", DataType.VARCHAR, max_length=512)
    # language 必须在 chapter_text 之前：multi_analyzer_params 的 by_field="language"
    # 引用本字段，官网示例顺序也是如此（被引用字段先定义）。
    schema.add_field(
        field_name="language",
        datatype=DataType.VARCHAR,
        max_length=255,
        default_value=settings.rag_default_language,
    )
    schema.add_field(
        "chapter_text",
        DataType.VARCHAR,
        max_length=16384,
        enable_analyzer=True,
        # enable_match=True,
        multi_analyzer_params=MULTI_LANG_ANALYZER_PARAMS,
    )
    schema.add_field("char_count", DataType.INT64)
    schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)

    # chapter_text -> sparse_vector（BM25）。函数挂 schema 后由 milvus 自动计算。
    schema.add_function(
        Function(
            name="chap_text_bm25_emb",
            input_field_names=["chapter_text"],
            output_field_names=["sparse_vector"],
            function_type=FunctionType.BM25,
        )
    )
    return schema


def _build_sentence_schema():
    schema = _new_schema()
    schema.add_field("id", DataType.INT64, is_primary=True, auto_id=True)
    schema.add_field("document_id", DataType.INT64)
    schema.add_field("chapter_id", DataType.INT64)
    schema.add_field("chunk_text", DataType.VARCHAR, max_length=2048)
    schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=VECTOR_DIM)
    schema.add_field("chunk_index", DataType.INT64)
    schema.add_field("char_count", DataType.INT64)
    schema.add_field("document_title", DataType.VARCHAR, max_length=512)
    schema.add_field("chapter_title", DataType.VARCHAR, max_length=512)
    return schema


def _new_schema():
    # pymilvus MilvusClient.create_schema 在 2.5+ 不再需要传 args；保留兼容
    from pymilvus import MilvusClient

    return MilvusClient.create_schema(
        enable_dynamic_field=True
    )


def _chapter_index_params(client):
    params = client.prepare_index_params()
    # AUTOINDEX 不接受自定义 params（只允许 metric_type），所以用 SPARSE_INVERTED_INDEX
    # 才能调 inverted_index_algo / bm25_k1 / bm25_b。如不需要调优可换回 AUTOINDEX 并删 params。
    params.add_index(
        field_name="sparse_vector",
        index_type="SPARSE_INVERTED_INDEX",
        metric_type="BM25",
        params={
            "inverted_index_algo": "DAAT_MAXSCORE",
            "bm25_k1": 1.2,
            "bm25_b": 0.75,
        },
    )
    params.add_index(field_name="document_id", index_type="INVERTED")
    params.add_index(field_name="chapter_id", index_type="INVERTED")
    params.add_index(field_name="document_title", index_type="INVERTED")
    params.add_index(field_name="chapter_title", index_type="INVERTED")
    return params


def _sentence_index_params(client):
    params = client.prepare_index_params()
    params.add_index(
        field_name="dense_vector",
        index_type=settings.rag_index_type,
        metric_type="COSINE",
        params={"M": settings.rag_index_hnsw_m, "efConstruction": settings.rag_index_hnsw_ef},
    )
    params.add_index(field_name="document_id", index_type="INVERTED")
    params.add_index(field_name="chapter_id", index_type="INVERTED")
    params.add_index(field_name="document_title", index_type="INVERTED")
    params.add_index(field_name="chapter_title", index_type="INVERTED")
    params.add_index(field_name="chunk_index", index_type="STL_SORT")
    return params


def ensure_collections(client) -> None:
    """幂等创建 chapter + sentence 集合；已存在则确保 load 后复用。"""
    chapter_ok = client.has_collection(settings.rag_chapter_coll)
    sentence_ok = client.has_collection(settings.rag_sentence_coll)
    if chapter_ok and sentence_ok:
        logger.info(
            "collections already exist: %s, %s (incremental insert)",
            settings.rag_chapter_coll,
            settings.rag_sentence_coll,
        )
    else:
        if not chapter_ok:
            logger.info("creating collection: %s", settings.rag_chapter_coll)
            client.create_collection(
                collection_name=settings.rag_chapter_coll,
                schema=_build_chapter_schema(),
                index_params=_chapter_index_params(client),
                consistency_level=settings.rag_consistency_level,
            )

        if not sentence_ok:
            logger.info("creating collection: %s", settings.rag_sentence_coll)
            client.create_collection(
                collection_name=settings.rag_sentence_coll,
                schema=_build_sentence_schema(),
                index_params=_sentence_index_params(client),
                consistency_level=settings.rag_consistency_level,
            )

    # server 重启 / 版本切换后 load 状态易失（search/query 会报 collection
    # not loaded），出口统一兜底：新建集合本会自动 load，重复 load 幂等无害
    ensure_loaded(client, settings.rag_chapter_coll, settings.rag_sentence_coll)
    logger.info("collections ready")


async def aensure_collections(client) -> None:
    """ensure_collections 的 async 入口；参数保留以兼容既有调用方（不再使用）。

    pymilvus 2.5.x 的 AsyncMilvusClient 没有 has_collection（控制面方法面窄，
    仅承担 insert/search/query/delete 数据面），ensure 一律委托 sync 单例 +
    to_thread；ensure/load 是低频控制面操作，线程开销可忽略。
    schema / index 构造函数是同步纯函数，sync 版直接复用。
    """
    await asyncio.to_thread(ensure_collections, get_milvus_client())
