"""milvus_lifecycle.ensure_loaded 单元测试（Milvus 2.5.x 版本对齐，v2 新增）。

覆盖（Mock 拦 client 层，不碰真实 SDK）：
- Loaded 状态跳过 load（幂等，省 RPC）
- NotLoad / Loading 状态恰好 load 一次
- get_load_state 抛异常静默跳过不抛（GC / 冷启动路径须安全通过）
- NotExist 跳过（集合未建时 ensure_loaded 不背锅）
- 多集合混合状态只 load 未加载的
- mineru aensure_collections_loaded 委托 sync 单例（@tool 直调路径兜底入口）
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from pymilvus.client.types import LoadState

from app.agent.rag.milvus_lifecycle import ensure_loaded
from app.agent.rag.mineru_rag import milvus_client as mc
from app.core.config import settings

# 集合名本地别名（config.py 已删，单一真相源 settings）
CHAPTER_COLL = settings.mineru_rag_chapter_coll
SENTENCE_COLL = settings.mineru_rag_sentence_coll


def _client_with_states(states: dict[str, LoadState]) -> MagicMock:
    client = MagicMock()

    def _probe(collection_name: str) -> dict:
        return {"state": states[collection_name]}

    client.get_load_state.side_effect = _probe
    return client


class TestEnsureLoaded:
    def test_loaded_state_skips_load(self):
        """已 Loaded → 不触发 load_collection。"""
        client = _client_with_states({CHAPTER_COLL: LoadState.Loaded})

        ensure_loaded(client, CHAPTER_COLL)

        assert client.get_load_state.call_count == 1
        client.load_collection.assert_not_called()

    def test_notload_state_loads_exactly_once(self):
        """NotLoad → 恰好 load 一次。"""
        client = _client_with_states({CHAPTER_COLL: LoadState.NotLoad})

        ensure_loaded(client, CHAPTER_COLL)

        client.load_collection.assert_called_once_with(collection_name=CHAPTER_COLL)

    def test_probe_exception_swallowed(self):
        """探测抛异常（集合不存在 / 网络抖动）→ 静默跳过不抛。"""
        client = MagicMock()
        client.get_load_state.side_effect = RuntimeError("connection refused")

        ensure_loaded(client, CHAPTER_COLL)  # 不应抛

        client.load_collection.assert_not_called()

    def test_notexist_state_skips(self):
        """NotExist → 跳过（建集合由上层 ensure_collections 兜底）。"""
        client = _client_with_states({CHAPTER_COLL: LoadState.NotExist})

        ensure_loaded(client, CHAPTER_COLL)

        client.load_collection.assert_not_called()

    def test_mixed_states_only_load_unloaded(self):
        """多集合混合状态：只 load 未加载的（Loaded / NotExist 不动）。"""
        client = _client_with_states({
            CHAPTER_COLL: LoadState.Loaded,
            SENTENCE_COLL: LoadState.NotLoad,
        })

        ensure_loaded(client, CHAPTER_COLL, SENTENCE_COLL)

        assert client.get_load_state.call_count == 2
        client.load_collection.assert_called_once_with(collection_name=SENTENCE_COLL)


class TestAEnsureCollectionsLoaded:
    async def test_delegates_to_sync_client(self):
        """@tool 直调路径兜底入口：to_thread 委托 sync 单例，探测两集合并按需 load。"""
        sync_client = _client_with_states({
            CHAPTER_COLL: LoadState.NotLoad,
            SENTENCE_COLL: LoadState.NotLoad,
        })

        with patch.object(mc, "get_milvus_client", return_value=sync_client):
            await mc.aensure_collections_loaded()

        loaded = [c.kwargs["collection_name"] for c in sync_client.load_collection.call_args_list]
        assert loaded == [CHAPTER_COLL, SENTENCE_COLL]
