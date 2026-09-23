"""通知系统 broadcast 钩子测试（mineru_rag ingest 任务终态触发通知）。

钩子位置说明（与 plan 第 4.5 节的偏差）：
- plan 原计划：tasks.set_state 内嵌 broadcast 钩子（事务提交后 fire-and-forget）
- 实际实施：钩子在 `app/api/v1/mineru_rag.py::_run_ingest_task` 终态分支
  （成功 → success/dedup，失败 → critical），更靠近业务边界、解耦更好

覆盖：
- TestBroadcastSuccessHook(2)：already_ingested=False → success payload
                              already_ingested=True → deduped info payload
- TestBroadcastFailureHook(2)：critical payload / error 截断 200
- TestFireAndForgetSemantics(2)：abroadcast 抛错 → 钩子不抛（success / failure 两条路径）
- TestRunIngestTaskHookIntegration(2)：
    · 主路径成功 → abroadcast 被调 1 次（success code）
    · service.aparse_and_ingest 抛错 → abroadcast 被调 1 次（critical code）

mock 策略：patch.object(notif_svc, 'abroadcast', AsyncMock) + service.aparse_and_ingest
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.api.v1 import mineru_rag as mr_module
from app.notifications import service as notif_svc
from app.notifications.schemas import NotificationCreate


# ============ 成功钩子 ============
class TestBroadcastSuccessHook:
    @pytest.mark.asyncio
    async def test_success_payload_when_not_deduped(self):
        """already_ingested=False → code=document.upload.success, severity=success"""
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await mr_module._maybe_broadcast_ingest_result(
                task_id="task-success-1",
                filename="report.pdf",
                enterprise_id=10,
                user_id=20,
                already_ingested=False,
                existing_category_id=None,
                document_id=12345,
            )
        # 调用参数：keyword args
        assert mock_bc.await_count == 1
        kwargs = mock_bc.await_args.kwargs
        assert kwargs["eid"] == 10
        assert kwargs["uid"] == 20
        payload: NotificationCreate = kwargs["payload"]
        assert payload.category == "document"
        assert payload.severity == "success"
        assert payload.code == "document.upload.success"
        assert payload.title == "文档入库成功"
        assert "report.pdf" in (payload.body or "")
        assert payload.related_type == "document"
        assert payload.related_id == 12345
        assert payload.trace_id == "task-success-1"

    @pytest.mark.asyncio
    async def test_deduped_payload_when_already_ingested(self):
        """already_ingested=True → code=document.deduped, severity=info"""
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await mr_module._maybe_broadcast_ingest_result(
                task_id="task-dedup-1",
                filename="dup.pdf",
                enterprise_id=7,
                user_id=8,
                already_ingested=True,
                existing_category_id=99,
                document_id=42,
            )
        assert mock_bc.await_count == 1
        payload: NotificationCreate = mock_bc.await_args.kwargs["payload"]
        assert payload.severity == "info"
        assert payload.code == "document.deduped"
        assert payload.title == "文档已存在"
        assert "未重复入库" in (payload.body or "")
        assert payload.related_id == 42


# ============ 失败钩子 ============
class TestBroadcastFailureHook:
    @pytest.mark.asyncio
    async def test_failure_payload_critical(self):
        """失败：code=document.parse.failed, severity=critical"""
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await mr_module._maybe_broadcast_ingest_failure(
                task_id="task-fail-1",
                filename="bad.pdf",
                enterprise_id=100,
                user_id=200,
                error="MinerUError: timeout",
            )
        assert mock_bc.await_count == 1
        kwargs = mock_bc.await_args.kwargs
        assert kwargs["eid"] == 100
        assert kwargs["uid"] == 200
        payload: NotificationCreate = kwargs["payload"]
        assert payload.category == "document"
        assert payload.severity == "critical"
        assert payload.code == "document.parse.failed"
        assert payload.title == "文档解析失败"
        assert "bad.pdf" in (payload.body or "")
        assert "MinerUError" in (payload.body or "")
        assert payload.trace_id == "task-fail-1"

    @pytest.mark.asyncio
    async def test_failure_error_truncated_to_200_chars(self):
        """error 超 200 字符会被截断（body 友好提示用，防 UI 溢出）。"""
        long_err = "E" * 500
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await mr_module._maybe_broadcast_ingest_failure(
                task_id="task-longerr",
                filename="x.pdf",
                enterprise_id=1,
                user_id=2,
                error=long_err,
            )
        body = mock_bc.await_args.kwargs["payload"].body or ""
        # body 模板：f"...解析失败：{err[:200]}。请检查..."
        assert "EEEE" in body
        # 截断：原始 500 个 E，body 里不应包含连续 300+ 个 E
        assert "E" * 300 not in body


# ============ fire-and-forget 语义 ============
class TestFireAndForgetSemantics:
    @pytest.mark.asyncio
    async def test_success_hook_swallows_broadcast_exception(self):
        """abroadcast 抛错 → 钩子函数不抛（fire-and-forget 语义）。"""
        boom = RuntimeError("redis down")
        with patch.object(notif_svc, "abroadcast", new=AsyncMock(side_effect=boom)):
            # 不应抛
            await mr_module._maybe_broadcast_ingest_result(
                task_id="t", filename="f.pdf", enterprise_id=1,
                user_id=2, already_ingested=False,
                existing_category_id=None, document_id=99,
            )

    @pytest.mark.asyncio
    async def test_failure_hook_swallows_broadcast_exception(self):
        """失败钩子也吞 abroadcast 异常（不阻塞 task 状态写入）。"""
        boom = RuntimeError("redis down")
        with patch.object(notif_svc, "abroadcast", new=AsyncMock(side_effect=boom)):
            await mr_module._maybe_broadcast_ingest_failure(
                task_id="t", filename="f.pdf", enterprise_id=1,
                user_id=2, error="some err",
            )


# ============ _run_ingest_task 集成 ============
class TestRunIngestTaskHookIntegration:
    """端到端验证钩子挂载点：成功路径触发 success 广播，异常路径触发 critical 广播。"""

    @pytest.mark.asyncio
    async def test_success_path_triggers_success_broadcast(self):
        """主路径成功 → abroadcast 被调 1 次（success code）。"""
        # mock task_store.set_state（不实际写 Redis）
        set_state_mock = AsyncMock()
        # mock service.aparse_and_ingest：返回 already_ingested=False 的 stats
        stats_mock = mr_module.service.ParseStatsType() if hasattr(mr_module.service, "ParseStatsType") else None
        # 用 SimpleNamespace 构造 stats 对象（hasattr .already_ingested / .document_id / .existing_category_id）
        from types import SimpleNamespace
        stats_mock = SimpleNamespace(
            already_ingested=False,
            document_id=123,
            existing_category_id=None,
        )
        aparse_mock = AsyncMock(return_value=stats_mock)
        # mock with_tenant_context：纯 async ctx mgr passthrough
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _fake_tenant_ctx(*, tenant_id, user_id, scopes):
            yield

        bc_mock = AsyncMock()
        with patch.object(mr_module.task_store, "set_state", set_state_mock), \
             patch.object(mr_module.service, "aparse_and_ingest", aparse_mock), \
             patch.object(mr_module, "with_tenant_context", _fake_tenant_ctx), \
             patch.object(notif_svc, "abroadcast", bc_mock):
            await mr_module._run_ingest_task(
                task_id="t1",
                file_bytes=b"fake-pdf-bytes",
                filename="doc.pdf",
                mime="application/pdf",
                document_title="doc",
                enterprise_id=11,
                user_id=22,
                scopes=("mineru:read",),
                category_id=None,
                folder_id=None,
            )

        # set_state 被调 2 次：parsing + ready
        states = [c.args[1] if len(c.args) > 1 else c.kwargs.get("state") for c in set_state_mock.await_args_list]
        assert "parsing" in states
        assert "ready" in states
        # 广播被调 1 次，code=success
        assert bc_mock.await_count == 1
        payload: NotificationCreate = bc_mock.await_args.kwargs["payload"]
        assert payload.code == "document.upload.success"
        assert payload.severity == "success"

    @pytest.mark.asyncio
    async def test_exception_path_triggers_critical_broadcast(self):
        """service.aparse_and_ingest 抛错 → task 标 failed + critical 广播。"""
        set_state_mock = AsyncMock()
        aparse_mock = AsyncMock(side_effect=RuntimeError("mineru timeout"))
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _fake_tenant_ctx(*, tenant_id, user_id, scopes):
            yield

        bc_mock = AsyncMock()
        with patch.object(mr_module.task_store, "set_state", set_state_mock), \
             patch.object(mr_module.service, "aparse_and_ingest", aparse_mock), \
             patch.object(mr_module, "with_tenant_context", _fake_tenant_ctx), \
             patch.object(notif_svc, "abroadcast", bc_mock):
            # _run_ingest_task 内有顶层 try/except，不应抛
            await mr_module._run_ingest_task(
                task_id="t2",
                file_bytes=b"x",
                filename="bad.pdf",
                mime="application/pdf",
                document_title="bad",
                enterprise_id=33,
                user_id=44,
                scopes=("mineru:read",),
                category_id=None,
                folder_id=None,
            )

        # set_state 被调 2 次：parsing + failed
        states = [c.args[1] if len(c.args) > 1 else c.kwargs.get("state") for c in set_state_mock.await_args_list]
        assert "parsing" in states
        assert "failed" in states
        # 广播被调 1 次，critical
        assert bc_mock.await_count == 1
        payload: NotificationCreate = bc_mock.await_args.kwargs["payload"]
        assert payload.code == "document.parse.failed"
        assert payload.severity == "critical"
        assert "bad.pdf" in (payload.body or "")
