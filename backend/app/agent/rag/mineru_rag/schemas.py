"""MinerU RAG Milvus schema。

两个集合（与 document_rag 同构）：
- chapter_collection：document_rag chapter schema **+ tables / images 2 个 VARCHAR(JSON) 字段**
- sentence_collection：完全克隆 document_rag

字段顺序关键：language 必须在 chapter_text 之前（multi_analyzer_params.by_field 要求）。
"""
from __future__ import annotations

import asyncio
import logging

from pymilvus import DataType, Function, FunctionType

from app.agent.rag.embedding import VECTOR_DIM
from app.agent.rag.milvus_lifecycle import ensure_loaded
from app.agent.rag.mineru_rag.milvus_client import get_milvus_client
from app.core.config import settings

logger = logging.getLogger(__name__)

# ==========================================
# 纯代码常量（schema 建库用；运行参数走 settings）
# ==========================================

# Schema 版本：用于触发 drop/recreate
# v1: 原始（无 enterprise_id / category_id）
# v2: 加 enterprise_id + category_id INT64 字段 + INVERTED 索引（多租户 + 分类检索）
# v3: multi-analyzer 三个 key 统一 jieba+lowercase（修英文词大小写错配导致的 BM25 miss，
#     索引/查询侧 token 化跨行一致；旧集合 BM25 索引必须重建）
# aensure_collections 检测版本不匹配则 drop + recreate（dev 自动 / prod 走迁移脚本）
SCHEMA_VERSION: int = 3

# Milvus collection properties 里写入版本号的 key
SCHEMA_VERSION_PROP_KEY: str = "schema_version"

# 三个 key 统一同一分词配置（jieba 词级 + lowercase）：
# - 索引侧行无论 language 字段取何值，token 化规则一致
# - 查询侧 analyzer_name 传任意 key 行为一致 → detect_language 判定漂移不再影响结果
# - 英文 token 统一小写：修「chinese 行保留 Sedna 原大小写 vs english/icu 查询分词不一致」
#   导致的英文词 BM25 系统性 miss（大小写混合词如 Kubernetes/FastAPI 搜不到）
# - 不做 stemming：BM25 精确词匹配，避免 english 行 porter 词干化与其它行再错配
MULTI_LANG_ANALYZER_PARAMS: dict = {
    "analyzers": {
        "english": {"tokenizer": "jieba", "filter": ["lowercase"]},
        "chinese": {"tokenizer": "jieba", "filter": ["lowercase"]},
        "default": {"tokenizer": "jieba", "filter": ["lowercase"]},
    },
    "by_field": "language",
}

# 检索模式标记（写入 SearchResult.retrieval_mode）
RETRIEVAL_MODE_DENSE: str = "dense"
RETRIEVAL_MODE_FULLTEXT: str = "fulltext"


def _new_schema():
    from pymilvus import MilvusClient

    return MilvusClient.create_schema(enable_dynamic_field=True)


def _build_chapter_schema():
    schema = _new_schema()
    schema.add_field("id", DataType.INT64, is_primary=True, auto_id=True)
    schema.add_field("enterprise_id", DataType.INT64, description="租户隔离")
    schema.add_field("category_id", DataType.INT64, description="分类 id，-1=uncategorized")
    schema.add_field("chapter_id", DataType.INT64)
    schema.add_field("document_id", DataType.INT64)
    schema.add_field("document_title", DataType.VARCHAR, max_length=512)
    schema.add_field("chapter_title", DataType.VARCHAR, max_length=512)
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
        multi_analyzer_params=MULTI_LANG_ANALYZER_PARAMS,
    )
    schema.add_field("char_count", DataType.INT64)
    schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)
    # v9：tables / images 2 个 VARCHAR(JSON) 字段，存 json.dumps(list[dict]) 字符串
    schema.add_field("tables", DataType.VARCHAR, max_length=16384)
    schema.add_field("images", DataType.VARCHAR, max_length=8192)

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
    schema.add_field("enterprise_id", DataType.INT64, description="租户隔离")
    schema.add_field("category_id", DataType.INT64, description="分类 id，-1=uncategorized")
    schema.add_field("document_id", DataType.INT64)
    schema.add_field("chapter_id", DataType.INT64)
    schema.add_field("chunk_text", DataType.VARCHAR, max_length=2048)
    schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=VECTOR_DIM)
    schema.add_field("chunk_index", DataType.INT64)
    schema.add_field("char_count", DataType.INT64)
    schema.add_field("document_title", DataType.VARCHAR, max_length=512)
    schema.add_field("chapter_title", DataType.VARCHAR, max_length=512)
    return schema


def _chapter_index_params(client):
    params = client.prepare_index_params()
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
    # v2 新增：租户隔离 + 分类检索核心索引
    params.add_index(field_name="enterprise_id", index_type="INVERTED")
    params.add_index(field_name="category_id", index_type="INVERTED")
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
    # v2 新增：租户隔离 + 分类检索核心索引
    params.add_index(field_name="enterprise_id", index_type="INVERTED")
    params.add_index(field_name="category_id", index_type="INVERTED")
    params.add_index(field_name="document_id", index_type="INVERTED")
    params.add_index(field_name="chapter_id", index_type="INVERTED")
    params.add_index(field_name="document_title", index_type="INVERTED")
    params.add_index(field_name="chapter_title", index_type="INVERTED")
    params.add_index(field_name="chunk_index", index_type="STL_SORT")
    return params


def _collection_version_sync(client, name: str) -> int:
    """读取 collection 的 schema_version 属性；不存在/读失败返 1（视作旧版）。

    旧 collection（v1，无 schema_version 属性）→ 返 1，触发 drop/recreate。
    """
    try:
        desc = client.describe_collection(collection_name=name)
    except Exception as e:
        logger.warning(
            "[mineru_rag] describe_collection failed (treat as v1): %s err=%s",
            name, e,
        )
        return 1
    props = desc.get("properties", {}) if isinstance(desc, dict) else {}
    raw = props.get(SCHEMA_VERSION_PROP_KEY, "1") if isinstance(props, dict) else "1"
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def _v2_properties() -> dict:
    """create_collection 的 properties 参数；写 schema_version + 业务说明。"""
    return {
        SCHEMA_VERSION_PROP_KEY: str(SCHEMA_VERSION),
        "tenant_isolation": "enabled",
        "category_filter": "enabled",
    }


def ensure_collections(client) -> None:
    # 探测 schema_version：旧版（v1 或 props 缺失）触发 drop + recreate
    chapter_ok = client.has_collection(settings.mineru_rag_chapter_coll)
    sentence_ok = client.has_collection(settings.mineru_rag_sentence_coll)
    if chapter_ok:
        chapter_ver = _collection_version_sync(client, settings.mineru_rag_chapter_coll)
        if chapter_ver != SCHEMA_VERSION:
            logger.warning(
                "[mineru_rag] %s schema_version=%s, expected=%s → drop + recreate",
                settings.mineru_rag_chapter_coll, chapter_ver, SCHEMA_VERSION,
            )
            client.drop_collection(collection_name=settings.mineru_rag_chapter_coll)
            chapter_ok = False
    if sentence_ok:
        sentence_ver = _collection_version_sync(client, settings.mineru_rag_sentence_coll)
        if sentence_ver != SCHEMA_VERSION:
            logger.warning(
                "[mineru_rag] %s schema_version=%s, expected=%s → drop + recreate",
                settings.mineru_rag_sentence_coll, sentence_ver, SCHEMA_VERSION,
            )
            client.drop_collection(collection_name=settings.mineru_rag_sentence_coll)
            sentence_ok = False
    if chapter_ok and sentence_ok:
        logger.info(
            "collections already exist: %s, %s (incremental insert)",
            settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll,
        )
    else:
        if not chapter_ok:
            logger.info("creating collection: %s (schema_version=%s)", settings.mineru_rag_chapter_coll, SCHEMA_VERSION)
            client.create_collection(
                collection_name=settings.mineru_rag_chapter_coll,
                schema=_build_chapter_schema(),
                index_params=_chapter_index_params(client),
                consistency_level=settings.rag_consistency_level,
                properties=_v2_properties(),
            )
        if not sentence_ok:
            logger.info("creating collection: %s (schema_version=%s)", settings.mineru_rag_sentence_coll, SCHEMA_VERSION)
            client.create_collection(
                collection_name=settings.mineru_rag_sentence_coll,
                schema=_build_sentence_schema(),
                index_params=_sentence_index_params(client),
                consistency_level=settings.rag_consistency_level,
                properties=_v2_properties(),
            )
    # server 重启 / 版本切换后 load 状态易失（search/query/query_iterator 会报
    # collection not loaded），出口统一兜底：新建集合本会自动 load，重复 load 幂等
    ensure_loaded(client, settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll)
    logger.info("collections ready (mineru_rag)")


async def aensure_collections(client) -> None:
    """ensure_collections 的 async 入口；参数保留以兼容既有调用方（不再使用）。

    pymilvus 2.5.x 的 AsyncMilvusClient 没有 has_collection / describe_collection
    （控制面方法面窄，仅承担 insert/search/query/delete 数据面），ensure 一律
    委托 sync 单例 + to_thread；ensure/load 是低频控制面操作，线程开销可忽略。
    """
    await asyncio.to_thread(ensure_collections, get_milvus_client())
