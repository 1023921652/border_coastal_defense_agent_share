"""MilvusClient 进程级单例（给 mineru_rag 子包用）。

**为什么不直接 import document_rag.milvus_client**：保持子包独立；
未来 mineru_rag 可能换不同 consistency level 或独立连接池。

同步单例 + 异步单例双套；asyncio.Lock 绑 event loop，测试换 loop 时需 reset。
"""
from __future__ import annotations

import asyncio
import logging
import threading

from pymilvus import AsyncMilvusClient, MilvusClient

from app.agent.rag.milvus_lifecycle import ensure_loaded
from app.core.config import settings

logger = logging.getLogger(__name__)

_client: MilvusClient | None = None
_lock = threading.Lock()


def get_milvus_client() -> MilvusClient:
    global _client
    if _client is not None:
        return _client
    with _lock:
        if _client is None:
            logger.info("connecting to Milvus (sync, mineru_rag): %s", settings.milvus_uri)
            _client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token)
            logger.info("sync Milvus client (mineru_rag) ready")
    return _client


_async_client: AsyncMilvusClient | None = None
_async_lock = asyncio.Lock()


async def get_async_milvus_client() -> AsyncMilvusClient:
    global _async_client
    if _async_client is not None:
        return _async_client
    async with _async_lock:
        if _async_client is None:
            logger.info("connecting to Milvus (async, mineru_rag): %s", settings.milvus_uri)
            _async_client = AsyncMilvusClient(uri=settings.milvus_uri, token=settings.milvus_token)
            logger.info("async Milvus client (mineru_rag) ready")
    return _async_client


async def aensure_collections_loaded() -> None:
    """确保 mineru 双集合已 load（给 @tool 直调检索路径兜底，绕过 API 层 _ensure_ready）。

    pymilvus 2.5.x 的 AsyncMilvusClient 没有 get_load_state（控制面方法面窄），
    一律委托 sync 单例 + to_thread，见 milvus_lifecycle.py。
    """
    await asyncio.to_thread(
        ensure_loaded, get_milvus_client(), settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll
    )
