"""MinerU 文档一致性 GC 单元测试（全 mock，无需 Milvus / Redis / MySQL 在线）。

覆盖 agc_orphan_documents 的核心行为：
- (eid, did) 对级孤儿判定 + eid filter 精确删除
- 三重保护集：在途任务 did / meta_pending 对 / FS mtime 宽限期
- FS did 并集保护（任一企业 MySQL 有行即保留）
- dedup 双形态清理（per-eid 精确删 + legacy fallback 复用）
- 单项删除异常隔离；保护集加载失败放弃本轮；非数字目录跳过
"""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from app.agent.rag.mineru_rag import service as svc
from app.core.config import settings


class FakeRepo:
    """Milvus async repo fake：记录删除调用，可选首调抛异常。"""

    def __init__(self, collections: set[str]):
        self.collections = collections
        self.deleted: list[tuple[int, str | None]] = []
        self.fail_first = False

    async def ahas_collection(self, client, name: str) -> bool:
        return name in self.collections

    async def adelete_by_document(self, client, document_id: int, filter_expr: str | None = None) -> None:
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("simulated milvus delete failure")
        self.deleted.append((int(document_id), filter_expr))


class FakeRawFiles:
    def __init__(self, metas: dict[int, dict] | None = None):
        self.metas = metas or {}
        self.cleaned: list[int] = []

    def read_meta(self, document_id: int) -> dict | None:
        return self.metas.get(document_id)

    def cleanup_document(self, document_id: int) -> None:
        self.cleaned.append(int(document_id))


class FakeRepoMysql:
    def __init__(self, pairs: list[tuple[int, int]]):
        self.pairs = pairs

    async def alist_all_document_pairs(self) -> list[tuple[int, int]]:
        return list(self.pairs)


@pytest.fixture
def gc_env(monkeypatch, tmp_path):
    """统一 mock 装配：返回可编程 state + 各 fake 的调用记录。"""
    state = SimpleNamespace(
        milvus_pairs=set(),      # (eid, did) 对集合（_iter_milvus_pairs_sync 返回）
        mysql_pairs=[],          # MySQL 真相集
        inflight=set(),          # 非终态任务 did
        mp_pairs=set(),          # meta_pending (eid, did)
        mp_dids=set(),           # meta_pending did
        inflight_raises=False,
        mp_raises=False,
        mysql_raises=False,
    )

    fake_repo = FakeRepo(
        {settings.mineru_rag_chapter_coll, settings.mineru_rag_sentence_coll}
    )
    fake_raw = FakeRawFiles()
    dedup_calls: list[tuple[int, str | None, int | None]] = []
    redis_deleted: list[str] = []

    async def fake_inflight():
        if state.inflight_raises:
            raise RuntimeError("redis down")
        return set(state.inflight)

    async def fake_mp():
        if state.mp_raises:
            raise RuntimeError("redis down")
        return set(state.mp_pairs), set(state.mp_dids)

    class _FakeRepoMysql:
        async def alist_all_document_pairs(self):
            if state.mysql_raises:
                raise RuntimeError("mysql down")
            return list(state.mysql_pairs)

    async def fake_aclient():
        return object()

    def fake_iter_pairs(coll_name: str):
        return list(state.milvus_pairs)

    async def fake_dedup(doc_id: int, sha: str | None, *, enterprise_id: int | None = None):
        dedup_calls.append((doc_id, sha, enterprise_id))

    monkeypatch.setattr(svc, "_collect_inflight_doc_ids", fake_inflight)
    monkeypatch.setattr(svc, "_collect_meta_pending_pairs", fake_mp)
    monkeypatch.setattr(svc, "repo_mysql", _FakeRepoMysql())
    monkeypatch.setattr(svc, "get_async_milvus_client", fake_aclient)
    monkeypatch.setattr(svc, "_iter_milvus_pairs_sync", fake_iter_pairs)
    monkeypatch.setattr(svc, "repo", fake_repo)
    monkeypatch.setattr(svc, "raw_files", fake_raw)
    monkeypatch.setattr(svc, "_adelete_dedup_key", fake_dedup)

    from app.db.redis.clients import str_redis_client

    async def fake_redis_delete(*keys):
        redis_deleted.extend(keys)

    monkeypatch.setattr(str_redis_client, "delete", fake_redis_delete)

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    monkeypatch.setattr(settings, "mineru_raw_files_dir", str(raw_dir))

    return SimpleNamespace(
        state=state, repo=fake_repo, raw=fake_raw, raw_dir=raw_dir,
        dedup_calls=dedup_calls, redis_deleted=redis_deleted,
    )


def _mk_doc_dir(base, did: int, mtime_hours_ago: float | None = None):
    d = base / str(did)
    d.mkdir()
    if mtime_hours_ago is not None:
        ts = time.time() - mtime_hours_ago * 3600
        os.utime(d, (ts, ts))
    return d


# ==========================================
# Milvus 孤儿（(eid, did) 对级）
# ==========================================
class TestMilvusOrphan:
    async def test_milvus_only_orphan_deleted_with_eid_filter(self, gc_env):
        """MySQL 无 (1,100)：级联删且 filter 带 eid（防跨租户误删同名 did）。"""
        gc_env.state.milvus_pairs = {(1, 100)}
        gc_env.state.mysql_pairs = []

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == [(100, "enterprise_id == 1")]
        assert stats["milvus_deleted_pairs"] == 1

    async def test_same_did_cross_enterprise_only_orphan_pair_deleted(self, gc_env):
        """MySQL 有 (2,100)：Milvus 的 (1,100) 删、(2,100) 保留。"""
        gc_env.state.milvus_pairs = {(1, 100), (2, 100)}
        gc_env.state.mysql_pairs = [(2, 100)]

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == [(100, "enterprise_id == 1")]
        assert stats["milvus_deleted_pairs"] == 1

    async def test_inflight_task_did_protected(self, gc_env):
        """非终态任务的 did：Milvus 侧不动（did 级保护，任务 payload 无 eid）。"""
        gc_env.state.milvus_pairs = {(1, 100)}
        gc_env.state.inflight = {100}

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == []
        assert stats["milvus_deleted_pairs"] == 0
        assert stats["protected_dids"] == 1

    async def test_meta_pending_pair_protected(self, gc_env):
        """meta_pending 的 (eid, did)：MySQL 补写在路上，不动。"""
        gc_env.state.milvus_pairs = {(1, 100)}
        gc_env.state.mp_pairs = {(1, 100)}
        gc_env.state.mp_dids = {100}

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == []
        assert stats["milvus_deleted_pairs"] == 0

    async def test_single_delete_failure_isolated(self, gc_env):
        """单项删除抛异常：其余孤儿仍删（异常隔离）。"""
        gc_env.state.milvus_pairs = {(1, 100), (1, 200)}
        gc_env.repo.fail_first = True  # 首调（did=100，sorted 在前）抛异常

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == [(200, "enterprise_id == 1")]
        assert stats["milvus_deleted_pairs"] == 1

    async def test_dedup_keys_cleaned_both_forms(self, gc_env):
        """孤儿删除后：_adelete_dedup_key 统一入口收到 (did, sha, eid)（双形态由其内部一次删）。"""
        gc_env.state.milvus_pairs = {(1, 100)}
        gc_env.raw.metas[100] = {"content_sha256": "sha-abc"}

        await svc.agc_orphan_documents()

        assert (100, "sha-abc", 1) in gc_env.dedup_calls
        assert gc_env.redis_deleted == []  # per-eid 删除已内聚进 _adelete_dedup_key（被 fake 替换）

    async def test_dedup_fallback_when_meta_missing(self, gc_env):
        """meta 缺失（sha=None）：仍调 _adelete_dedup_key（带 eid）走 scan fallback。"""
        gc_env.state.milvus_pairs = {(1, 100)}

        await svc.agc_orphan_documents()

        assert (100, None, 1) in gc_env.dedup_calls


# ==========================================
# FS 孤儿（did 级 + mtime 宽限）
# ==========================================
class TestFsOrphan:
    async def test_fs_orphan_deleted_and_mysql_did_kept(self, gc_env):
        """FS-only 孤儿目录删；MySQL 有该 did（任意 eid）则 FS 保留。"""
        _mk_doc_dir(gc_env.raw_dir, 300, mtime_hours_ago=48)  # MySQL 有 did=300 → 保留
        _mk_doc_dir(gc_env.raw_dir, 400, mtime_hours_ago=48)  # 完全孤儿 → 删
        gc_env.state.mysql_pairs = [(5, 300)]

        stats = await svc.agc_orphan_documents()

        assert gc_env.raw.cleaned == [400]
        assert stats["fs_deleted_dirs"] == 1
        assert (gc_env.raw_dir / "300").exists()

    async def test_inflight_and_meta_pending_dids_fs_protected(self, gc_env):
        """保护集 did 的 FS 目录即使超宽限期也不删。"""
        _mk_doc_dir(gc_env.raw_dir, 100, mtime_hours_ago=48)  # 在途任务
        _mk_doc_dir(gc_env.raw_dir, 200, mtime_hours_ago=48)  # meta_pending
        gc_env.state.inflight = {100}
        gc_env.state.mp_dids = {200}

        await svc.agc_orphan_documents()

        assert gc_env.raw.cleaned == []

    async def test_fs_grace_period(self, gc_env):
        """mtime 在宽限期内（<24h）跳过；超宽限期删除。"""
        _mk_doc_dir(gc_env.raw_dir, 10, mtime_hours_ago=1)    # 刚写：宽限跳过
        _mk_doc_dir(gc_env.raw_dir, 20, mtime_hours_ago=48)   # 超宽限：删
        assert settings.mineru_doc_gc_grace_hours == 24

        stats = await svc.agc_orphan_documents()

        assert gc_env.raw.cleaned == [20]
        assert (gc_env.raw_dir / "10").exists()
        assert stats["fs_deleted_dirs"] == 1

    async def test_fs_orphan_dedup_scan_fallback(self, gc_env):
        """FS 孤儿 eid 未知：sha=None 走 scan fallback 清全形态 dedup key。"""
        _mk_doc_dir(gc_env.raw_dir, 400, mtime_hours_ago=48)

        await svc.agc_orphan_documents()

        assert (400, None, None) in gc_env.dedup_calls

    async def test_non_numeric_dir_skipped(self, gc_env):
        """非数字目录名：WARN 跳过不炸、不删。"""
        (gc_env.raw_dir / "not_a_number").mkdir()
        (gc_env.raw_dir / "0abc").mkdir()
        _mk_doc_dir(gc_env.raw_dir, 30, mtime_hours_ago=48)

        stats = await svc.agc_orphan_documents()

        assert gc_env.raw.cleaned == [30]
        assert (gc_env.raw_dir / "not_a_number").exists()

    async def test_fs_delete_failure_isolated(self, gc_env, monkeypatch):
        """FS 单项清理抛异常：其余仍删。"""
        _mk_doc_dir(gc_env.raw_dir, 50, mtime_hours_ago=48)
        _mk_doc_dir(gc_env.raw_dir, 60, mtime_hours_ago=48)

        calls = {"n": 0}

        def flaky_cleanup(did: int) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated rmtree failure")
            gc_env.raw.cleaned.append(int(did))

        monkeypatch.setattr(gc_env.raw, "cleanup_document", flaky_cleanup)

        stats = await svc.agc_orphan_documents()

        assert sorted(gc_env.raw.cleaned) == [60]
        assert stats["fs_deleted_dirs"] == 1


# ==========================================
# 保护集加载失败 → 放弃本轮（宁可不清也不误删）
# ==========================================
class TestAbortOnProtectionFailure:
    async def test_inflight_collect_failure_aborts(self, gc_env):
        gc_env.state.inflight_raises = True
        gc_env.state.milvus_pairs = {(1, 100)}

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == []
        assert stats["milvus_deleted_pairs"] == 0

    async def test_meta_pending_read_failure_aborts(self, gc_env):
        gc_env.state.mp_raises = True
        gc_env.state.milvus_pairs = {(1, 100)}

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == []

    async def test_mysql_failure_aborts(self, gc_env):
        gc_env.state.mysql_raises = True
        gc_env.state.milvus_pairs = {(1, 100)}

        stats = await svc.agc_orphan_documents()

        assert gc_env.repo.deleted == []


# ==========================================
# 保护集收集纯函数（Redis 交互形态）
# ==========================================
class TestCollectHelpers:
    async def test_collect_inflight_doc_ids(self, monkeypatch):
        """非终态取 did；终态 / 损坏 / 非 dict payload 跳过。"""
        import json as _json

        class FakeStrRedis:
            def __init__(self, data: dict[str, str]):
                self.data = data

            async def scan_iter(self, match=None):
                for k in self.data:
                    yield k

            async def get(self, key):
                return self.data.get(key)

        payloads = {
            "mineru:task:a": _json.dumps({"state": "parsing", "document_id": 11}),
            "mineru:task:b": _json.dumps({"state": "ingesting", "document_id": 12}),
            "mineru:task:c": _json.dumps({"state": "ready", "document_id": 13}),
            "mineru:task:d": _json.dumps({"state": "failed"}),
            "mineru:task:e": "not-json{",
        }
        import app.db.redis.clients as clients_mod

        fake = FakeStrRedis(payloads)
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        ids = await svc._collect_inflight_doc_ids()

        assert ids == {11, 12}

    async def test_collect_meta_pending_pairs_readonly(self, monkeypatch):
        """LRANGE 只读解析 (eid, did)；损坏 entry 跳过。"""
        import json as _json
        import app.db.redis.clients as clients_mod

        class FakeStrRedis:
            def __init__(self, entries):
                self.entries = entries
                self.ops: list[tuple] = []

            async def lrange(self, key, start, end):
                self.ops.append(("lrange", key, start, end))
                return list(self.entries)

        entries = [
            _json.dumps({"eid": 1, "did": 100, "payload": {}}),
            _json.dumps({"eid": 2, "did": 200, "payload": {}}),
            "corrupted",
            _json.dumps({"no_eid": True}),
        ]
        fake = FakeStrRedis(entries)
        monkeypatch.setattr(clients_mod, "str_redis_client", fake)

        pairs, dids = await svc._collect_meta_pending_pairs()

        assert pairs == {(1, 100), (2, 200)}
        assert dids == {100, 200}
        # 只读：仅 lrange 全量读，绝无 lpop（破坏性消费归启动对账）
        assert all(op[0] == "lrange" and op[2] == 0 and op[3] == -1 for op in fake.ops)
