"""删除文档时 dedup key 双形态同步清理测试（修「删除后立即上传显示已存在」）。

背景：get_dedup_document_id 优先命中 per-eid key `mineru:dedup:{eid}:{sha}`，
旧 _adelete_dedup_key 的 sha 精确路径只删 legacy 全局形态 → per-eid key 残留
30 天 TTL → 删除文档后立即重传同文件 dedup 幽灵命中（already_ingested=True）。

全 mock（fake str_redis_client），无需 Redis / Milvus / MySQL 在线。
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.agent.rag.mineru_rag import service as svc


class FakeStrRedis:
    """str_redis_client fake：记录 delete 调用；scan fallback 用 kv 数据。"""

    def __init__(self, kv: dict[str, str] | None = None, delete_raises: bool = False):
        self.kv = kv or {}
        self.delete_raises = delete_raises
        self.delete_calls: list[tuple[str, ...]] = []

    async def delete(self, *keys):
        if self.delete_raises:
            raise RuntimeError("simulated redis down")
        self.delete_calls.append(tuple(keys))

    async def scan_iter(self, match=None):
        for k in self.kv:
            yield k

    async def get(self, key):
        return self.kv.get(key)


# ==========================================
# _adelete_dedup_key 三分支
# ==========================================
class TestDeleteDedupKey:
    async def test_both_forms_deleted_in_one_call(self, monkeypatch):
        """sha + eid 已知（正常删除路径）：per-eid + legacy 两 key 一次 delete。"""
        import app.db.redis.clients as clients_mod

        fake = FakeStrRedis()
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        await svc._adelete_dedup_key(100, "sha-abc", enterprise_id=7)

        assert fake.delete_calls == [
            ("mineru:dedup:7:sha-abc", "mineru:dedup:sha-abc")
        ]

    async def test_legacy_only_when_eid_missing(self, monkeypatch):
        """eid 未知（向后兼容调用）：仅删 legacy 全局 key，不误删其它企业的 per-eid key。"""
        import app.db.redis.clients as clients_mod

        fake = FakeStrRedis()
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        await svc._adelete_dedup_key(100, "sha-abc")

        assert fake.delete_calls == [("mineru:dedup:sha-abc",)]

    async def test_scan_fallback_deletes_all_forms_matching_doc_id(self, monkeypatch):
        """sha 缺失：scan 值匹配 doc_id，per-eid 与 legacy 全形态都删；不匹配/坏值跳过。"""
        import app.db.redis.clients as clients_mod

        fake = FakeStrRedis(kv={
            "mineru:dedup:7:sha-abc": "100",      # per-eid 匹配 → 删
            "mineru:dedup:sha-abc": "100",        # legacy 匹配 → 删
            "mineru:dedup:8:sha-xyz": "200",      # 值不匹配 → 保留
            "mineru:dedup:bad": "not-int",        # 坏值 → 跳过
        })
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        await svc._adelete_dedup_key(100, None)

        assert sorted(fake.delete_calls) == sorted([
            ("mineru:dedup:7:sha-abc",), ("mineru:dedup:sha-abc",),
        ])

    async def test_redis_failure_swallowed(self, monkeypatch):
        """Redis 异常吞掉不抛：dedup 清理失败不阻塞删除主流程（TTL 自然过期兜底）。"""
        import app.db.redis.clients as clients_mod

        fake = FakeStrRedis(delete_raises=True)
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        # 不抛即通过
        await svc._adelete_dedup_key(100, "sha-abc", enterprise_id=7)


# ==========================================
# adelete_document / adelete_documents 集成（eid 透传到 dedup 清理）
# ==========================================
class TestDeleteDocumentIntegration:
    async def test_adelete_document_passes_eid_and_sha(self):
        """单删：_adelete_dedup_key 收到 meta 里的 sha + enterprise_id=eid。"""
        mock_client = AsyncMock()
        mock_client.query.return_value = []

        with patch.object(svc, "get_async_milvus_client", new=AsyncMock(return_value=mock_client)), \
             patch.object(svc.repo, "aquery_chapters_by_document", new=AsyncMock(return_value=[])), \
             patch.object(svc.repo, "adelete_sentences_by_document", new=AsyncMock()), \
             patch.object(svc.repo, "adelete_chapters_by_document", new=AsyncMock()), \
             patch.object(svc.raw_files, "read_meta", return_value={"content_sha256": "sha-xyz"}), \
             patch.object(svc.raw_files, "cleanup_document"), \
             patch.object(svc, "_adelete_dedup_key", new=AsyncMock()) as mock_dedup:

            await svc.adelete_document(100, enterprise_id=7)

            assert mock_dedup.await_args.args == (100, "sha-xyz")
            assert mock_dedup.await_args.kwargs == {"enterprise_id": 7}

    async def test_adelete_documents_batch_transit_eid(self):
        """批量删：循环透传 eid 给单删（dedup 清理最终拿到正确企业维度）。"""
        with patch.object(svc, "adelete_document", new=AsyncMock()) as mock_single:
            results = await svc.adelete_documents([1, 2], enterprise_id=5)

            assert len(results) == 2
            for call, doc_id in zip(mock_single.await_args_list, (1, 2)):
                assert call.args == (doc_id,)
                assert call.kwargs == {"enterprise_id": 5}
