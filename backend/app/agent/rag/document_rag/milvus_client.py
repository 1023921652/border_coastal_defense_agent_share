"""MilvusClient 进程级单例（同步 + 异步两套）。

pymilvus MilvusClient 内部维护连接，重复 new 不会造成资源泄漏，
但每次 new 会建立新 transport；FastAPI 多请求复用同一实例更高效。

两套并存：
- 同步 `get_milvus_client()`：脚本 / 同步 service 函数 / 测试用
- 异步 `get_async_milvus_client()`：FastAPI async endpoint / async service 用

AsyncMilvusClient 在 pymilvus 2.5+ 提供，但方法面比 sync 版窄（仅
insert/search/query/delete/drop_collection/load_collection 等数据面，
无 has_collection/describe_collection/get_load_state 等控制面）——
控制面操作一律走 sync 单例 + asyncio.to_thread，见 milvus_lifecycle.py。
"""
from __future__ import annotations

import asyncio
import logging
import threading

from pymilvus import AsyncMilvusClient, MilvusClient

from app.core.config import settings

logger = logging.getLogger(__name__)

# ============ 同步单例 ============
_client: MilvusClient | None = None
_lock = threading.Lock()


def get_milvus_client() -> MilvusClient:
    """返回进程级同步单例 MilvusClient；线程安全懒加载。"""
    global _client
    if _client is not None:
        return _client
    with _lock:
        if _client is None:
            logger.info("connecting to Milvus (sync): %s", settings.milvus_uri)
            _client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token)
            logger.info("sync Milvus client ready")
    return _client


# ============ 异步单例 ============
_async_client: AsyncMilvusClient | None = None
_async_lock: asyncio.Lock = asyncio.Lock()


async def get_async_milvus_client() -> AsyncMilvusClient:
    """返回进程级异步单例 AsyncMilvusClient；event loop 内双检锁懒加载。

    注意：`asyncio.Lock` 绑定到当前 event loop。FastAPI / uvicorn 单 worker
    下 event loop 与进程同生命周期，无问题；若运行期 event loop 替换（测试场景），
    需要重置 `_async_client=None` + 重建 lock。
    """
    global _async_client
    if _async_client is not None:
        return _async_client
    async with _async_lock:
        if _async_client is None:
            logger.info("connecting to Milvus (async): %s", settings.milvus_uri)
            _async_client = AsyncMilvusClient(uri=settings.milvus_uri, token=settings.milvus_token)
            logger.info("async Milvus client ready")
    return _async_client
