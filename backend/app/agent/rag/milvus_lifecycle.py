"""Milvus collection load 生命周期管理（三套 RAG 共享）。

背景：Milvus 的 search / query / query_iterator 要求集合已 load 进
QueryNode 内存。pymilvus 创建集合时会自动 load 一次，但 server 重启、
版本切换、异常掉线后 load 状态易失，而本项目此前的代码完全依赖这一
隐式行为——2026-09 Milvus v3.0-beta → 2.4.15 → 2.5.x 的版本切换事故中，
GC 扫描（query_iterator）直接报 ``collection not loaded``。

约定（见 backend/CLAUDE.md「Milvus 版本与 load 管理约定」段）：
- **只有 sync 版**。pymilvus 2.5.x 的 AsyncMilvusClient 没有
  ``get_load_state``（控制面方法面极窄），async 调用方一律
  ``asyncio.to_thread(ensure_loaded, <sync 单例>, ...)``；ensure/load
  是低频控制面操作（每请求一次探测、GC 每轮一次），线程开销可忽略。
- 幂等：Milvus 2.5 服务端对已 Loaded 集合重复 load 返回成功，
  ``get_load_state`` 探测只是省一次 load RPC 的优化，不是正确性依赖。
- 容错：集合不存在（NotExist）或探测抛异常一律 debug 日志跳过、不抛
  ——GC 在集合可能尚未创建时也要安全通过，真正的不一致由上层
  ensure_collections 的建集合逻辑兜底。
- 不做进程内 TTL 缓存：本地 gRPC 探测 ~1ms 级，相对 embedding 调用
  可忽略；压测证明成为瓶颈再加。
"""
import logging

from pymilvus import MilvusClient
from pymilvus.client.types import LoadState

logger = logging.getLogger(__name__)


def ensure_loaded(client: MilvusClient, *collection_names: str) -> None:
    """确保集合已 load（未 load 才 load，幂等，永不抛异常）。

    逐集合 get_load_state 探测：Loaded 跳过；NotLoad / Loading 触发
    load_collection（Loading 中间态下重复 load 服务端会合并，安全）；
    NotExist 或探测异常静默跳过（调用方自行决定是否建集合）。
    """
    for name in collection_names:
        try:
            ret = client.get_load_state(collection_name=name)
            state = (ret or {}).get("state")
        except Exception as exc:  # 集合不存在 / 网络抖动：GC 与冷启动路径须安全通过
            logger.debug("ensure_loaded: probe %s failed: %s", name, exc)
            continue
        if state == LoadState.Loaded:
            continue
        if state == LoadState.NotExist:
            logger.debug("ensure_loaded: %s not exist, skip", name)
            continue
        try:
            client.load_collection(collection_name=name)
            logger.info("ensure_loaded: %s load triggered (state=%s)", name, state)
        except Exception as exc:
            logger.debug("ensure_loaded: load %s failed: %s", name, exc)
