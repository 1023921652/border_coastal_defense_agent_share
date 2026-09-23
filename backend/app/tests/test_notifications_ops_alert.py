"""运维通知（ops category）单元测试。

⚠️ 本机 dev 环境禁止 pytest（conftest autouse fixture 会清空 dev 库）——
本文件仅供 CI 全量跑；本机验证走 `uv run python -c` 手推（见 plan 验证段）。

覆盖（mock 策略：patch.object(notif_svc, 'abroadcast', AsyncMock)
+ patch.object(ops_alert, '_now') 控制冷却时序 + 每测试 _reset_cooldown_for_test）：
- TestCooldownWindow(4)：首调派发 / 窗口内二调抑制 / 窗口过期再派发且 body
  携带「本窗口累计 N 次」/ 新窗口计数归零
- TestPayloadContract(5)：infra payload 形状（category/code/title）/ 4 组件
  severity 映射 / error 截断 300 / 500 路径 code + body 含 method+path
- TestIdentityResolution(3)：显式参数优先 / contextvar fallback / 双缺失不广播不抛
- TestUnhandledAuth(3)：Bearer 解析成功取 eid+uid / 无 header 仅日志 /
  token 校验失败（401）仅日志
- TestFireAndForget(2)：abroadcast 抛错不影响 areport（task 内吞）/ 无用户路径不炸
- TestIntegrationEnsureReady(1)：milvus client 抛错 → 通知派发 + 仍 503

注意：areport_* 的广播经 create_task 后台执行——断言 abroadcast 前须
`await _drain_alert_tasks()` 等 task 落地（gather 已完成 task 的异常也会
重新抛出，顺带守护 _do_broadcast 的吞异常语义）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1 import mineru_rag as mr_module
from app.core.config import settings
from app.core.tenant import with_tenant_context
from app.notifications import ops_alert
from app.notifications import service as notif_svc
from app.notifications.schemas import NotificationCreate

# 冷却窗口宽度（默认 600s；跨窗时间戳以此推算，防 .env 覆盖后漂移）
WINDOW = float(settings.notif_ops_cooldown_sec)


async def _drain_alert_tasks() -> None:
    """等所有后台广播 task 完成（断言 abroadcast 前的落地步骤）。"""
    tasks = list(ops_alert._alert_tasks)
    if tasks:
        await asyncio.gather(*tasks)


# ============ 冷却窗口 ============
class TestCooldownWindow:
    @pytest.mark.asyncio
    async def test_first_call_dispatches(self):
        """首次调用：派发广播（True），abroadcast 收到 1 条。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            ok = await ops_alert.areport_service_error(
                "milvus", "ensure_collections", RuntimeError("conn refused"),
                eid=1, uid=2,
            )
            await _drain_alert_tasks()
        assert ok is True
        assert mock_bc.await_count == 1

    @pytest.mark.asyncio
    async def test_second_call_within_window_suppressed(self):
        """同组件窗口内二调：返 False 不派发（abroadcast 仍只 1 条）。"""
        ops_alert._reset_cooldown_for_test()
        times = [0.0, 100.0]
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch.object(ops_alert, "_now", lambda: times.pop(0)):
            ok1 = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("a"), eid=1, uid=2)
            ok2 = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("b"), eid=1, uid=2)
        await _drain_alert_tasks()
        assert ok1 is True
        assert ok2 is False
        assert mock_bc.await_count == 1

    @pytest.mark.asyncio
    async def test_window_expired_redispatches_with_accumulated_count(self):
        """窗口过期再调：派发且 body 携带上一窗口被抑制的累计计数。"""
        ops_alert._reset_cooldown_for_test()
        times = [0.0, 100.0, WINDOW + 200.0]
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch.object(ops_alert, "_now", lambda: times.pop(0)):
            ok1 = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("a"), eid=1, uid=2)
            ok2 = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("b"), eid=1, uid=2)
            ok3 = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("c"), eid=1, uid=2)
        await _drain_alert_tasks()
        assert (ok1, ok2, ok3) == (True, False, True)
        assert mock_bc.await_count == 2
        body = mock_bc.await_args_list[-1].kwargs["payload"].body or ""
        # 上一窗口抑制 1 次 + 本次 = 累计 2；err snippet 是最新这条
        assert "（本窗口累计 2 次）" in body
        assert "失败：c" in body

    @pytest.mark.asyncio
    async def test_suppressed_count_resets_in_new_window(self):
        """窗口过期派发后 suppressed 归零：下个窗口再过期时累计从 1 重新计。"""
        ops_alert._reset_cooldown_for_test()
        t3 = WINDOW + 200.0
        times = [0.0, 100.0, t3, t3 + WINDOW + 100.0]
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch.object(ops_alert, "_now", lambda: times.pop(0)):
            oks = [
                await ops_alert.areport_service_error(
                    "milvus", "op", RuntimeError(str(i)), eid=1, uid=2)
                for i in range(4)
            ]
        await _drain_alert_tasks()
        assert oks == [True, False, True, True]
        assert mock_bc.await_count == 3
        body = mock_bc.await_args_list[-1].kwargs["payload"].body or ""
        # 第 3 次已重置，第 4 次开新窗口累计 1
        assert "（本窗口累计 1 次）" in body


# ============ 通知 payload 契约 ============
class TestPayloadContract:
    @pytest.mark.asyncio
    async def test_infra_payload_shape(self):
        """基础设施通知：category=ops / code=ops.infra.{component}.unavailable / title 中文。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await ops_alert.areport_service_error(
                "mysql", "aupsert_document", RuntimeError("lost conn"), eid=5, uid=6,
            )
            await _drain_alert_tasks()
        kwargs = mock_bc.await_args.kwargs
        assert kwargs["eid"] == 5
        assert kwargs["uid"] == 6
        payload: NotificationCreate = kwargs["payload"]
        assert payload.category == "ops"
        assert payload.code == "ops.infra.mysql.unavailable"
        assert payload.title == "MySQL 数据库服务异常"
        assert "aupsert_document" in (payload.body or "")
        assert payload.payload == {
            "component": "mysql",
            "operation": "aupsert_document",
            "error_type": "RuntimeError",
        }

    @pytest.mark.asyncio
    async def test_severity_mapping_all_infra_components(self):
        """4 个基础设施组件的 severity 映射与 code 格式（组件 key 独立互不冷却干扰）。"""
        ops_alert._reset_cooldown_for_test()
        mapping = {"mysql": "critical", "milvus": "error",
                   "mineru": "error", "redis": "warning"}
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            for comp in mapping:
                await ops_alert.areport_service_error(
                    comp, "op", RuntimeError("x"), eid=1, uid=2)
            await _drain_alert_tasks()
        assert mock_bc.await_count == len(mapping)
        for call, (comp, sev) in zip(mock_bc.await_args_list, mapping.items()):
            p: NotificationCreate = call.kwargs["payload"]
            assert p.severity == sev
            assert p.code == f"ops.infra.{comp}.unavailable"

    @pytest.mark.asyncio
    async def test_error_snippet_truncated_to_300(self):
        """error 文本截断 300 字符（防灌爆 body）。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            await ops_alert.areport_service_error(
                "mineru", "file_parse", RuntimeError("X" * 500), eid=1, uid=2,
            )
            await _drain_alert_tasks()
        body = mock_bc.await_args.kwargs["payload"].body or ""
        assert "X" * 300 in body   # 恰好保留 300
        assert "X" * 301 not in body  # 超出部分被截断

    @pytest.mark.asyncio
    async def test_unhandled_exception_payload(self):
        """500 路径：code=ops.server.unhandled / severity=error / body 含 method+path+异常类型。"""
        ops_alert._reset_cooldown_for_test()
        auth_ctx = SimpleNamespace(tenant_id=10, user_id=20)
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch("app.auth.deps.build_auth_context_from_token",
                   new=AsyncMock(return_value=auth_ctx)):
            ok = await ops_alert.areport_unhandled_exception(
                "Bearer faketoken", "POST", "/v1/demo", ValueError("bad input"),
            )
            await _drain_alert_tasks()
        assert ok is True
        payload: NotificationCreate = mock_bc.await_args.kwargs["payload"]
        assert payload.category == "ops"
        assert payload.code == "ops.server.unhandled"
        assert payload.severity == "error"
        assert payload.title == "后端服务异常"
        body = payload.body or ""
        assert "POST" in body
        assert "/v1/demo" in body
        assert "ValueError" in body
        assert payload.payload == {
            "method": "POST", "path": "/v1/demo", "error_type": "ValueError",
        }


# ============ 身份解析 ============
class TestIdentityResolution:
    @pytest.mark.asyncio
    async def test_explicit_params_take_priority_over_contextvar(self):
        """显式 eid/uid 优先于 contextvar（_ensure_ready 调用点场景）。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            async with with_tenant_context(tenant_id=77, user_id=88):
                ok = await ops_alert.areport_service_error(
                    "redis", "sse_subscribe", RuntimeError("timeout"),
                    eid=1, uid=2,
                )
            await _drain_alert_tasks()
        assert ok is True
        assert mock_bc.await_args.kwargs["eid"] == 1
        assert mock_bc.await_args.kwargs["uid"] == 2

    @pytest.mark.asyncio
    async def test_contextvar_fallback(self):
        """无显式参数时从 contextvar 取身份（with_tenant_context 内调用场景）。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            async with with_tenant_context(tenant_id=77, user_id=88):
                ok = await ops_alert.areport_service_error(
                    "redis", "sse_subscribe", RuntimeError("timeout"),
                )
            await _drain_alert_tasks()
        assert ok is True
        assert mock_bc.await_args.kwargs["eid"] == 77
        assert mock_bc.await_args.kwargs["uid"] == 88

    @pytest.mark.asyncio
    async def test_missing_identity_no_broadcast_no_raise(self):
        """身份双缺失（lifespan/后台）：不广播、不抛、返 False。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            ok = await ops_alert.areport_service_error(
                "mysql", "aupsert_document", RuntimeError("down"),
            )
        assert ok is False
        assert mock_bc.await_count == 0


# ============ 500 身份解析（Authorization header） ============
class TestUnhandledAuth:
    @pytest.mark.asyncio
    async def test_bearer_token_resolves_identity(self):
        """Bearer token 提取 → build_auth_context_from_token → eid/uid 透传广播。"""
        ops_alert._reset_cooldown_for_test()
        auth_ctx = SimpleNamespace(tenant_id=10, user_id=20)
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch("app.auth.deps.build_auth_context_from_token",
                   new=AsyncMock(return_value=auth_ctx)) as mock_auth:
            ok = await ops_alert.areport_unhandled_exception(
                "Bearer  tok ", "GET", "/v1/x", RuntimeError("boom"),
            )
            await _drain_alert_tasks()
        assert ok is True
        mock_auth.assert_awaited_once_with("tok")  # 前缀剥离 + strip
        assert mock_bc.await_args.kwargs["eid"] == 10
        assert mock_bc.await_args.kwargs["uid"] == 20

    @pytest.mark.asyncio
    async def test_missing_header_logs_critical_only(self):
        """无 Authorization：无接收人，仅日志留痕，不广播。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc:
            ok = await ops_alert.areport_unhandled_exception(
                "", "GET", "/v1/x", RuntimeError("boom"),
            )
            await _drain_alert_tasks()
        assert ok is False
        assert mock_bc.await_count == 0

    @pytest.mark.asyncio
    async def test_invalid_token_logs_critical_only(self):
        """token 校验失败（HTTPException 401）：仅日志留痕，不广播不抛。"""
        ops_alert._reset_cooldown_for_test()
        with patch.object(notif_svc, "abroadcast", new=AsyncMock()) as mock_bc, \
             patch("app.auth.deps.build_auth_context_from_token",
                   new=AsyncMock(side_effect=HTTPException(status_code=401))):
            ok = await ops_alert.areport_unhandled_exception(
                "Bearer expired-token", "GET", "/v1/x", RuntimeError("boom"),
            )
            await _drain_alert_tasks()
        assert ok is False
        assert mock_bc.await_count == 0


# ============ fire-and-forget 语义 ============
class TestFireAndForget:
    @pytest.mark.asyncio
    async def test_broadcast_failure_swallowed_in_task(self):
        """abroadcast 自身抛错：areport 返 True 不受影响；task 内吞异常不外泄。"""
        ops_alert._reset_cooldown_for_test()
        boom = AsyncMock(side_effect=RuntimeError("db down"))
        with patch.object(notif_svc, "abroadcast", new=boom):
            ok = await ops_alert.areport_service_error(
                "milvus", "op", RuntimeError("x"), eid=1, uid=2,
            )
            assert ok is True
            # gather 会重抛 task 异常——_do_broadcast 全吞，此调用不抛
            await _drain_alert_tasks()
        assert boom.await_count == 1

    @pytest.mark.asyncio
    async def test_no_identity_path_never_raises(self):
        """无身份路径全链路不抛（入口兜底 try/except 守护）。"""
        ops_alert._reset_cooldown_for_test()
        ok = await ops_alert.areport_service_error(
            "redis", "checkpointer_init", ConnectionError("refused"),
        )
        assert ok is False


# ============ _ensure_ready 埋点集成 ============
class TestIntegrationEnsureReady:
    @pytest.mark.asyncio
    async def test_milvus_failure_dispatches_alert_and_raises_503(self):
        """milvus client 抛错 → 运维通知派发（eid/uid 显式透传）+ 仍抛 503。"""
        ops_alert._reset_cooldown_for_test()
        bc = AsyncMock()
        with patch.object(mr_module, "get_async_milvus_client",
                          new=AsyncMock(side_effect=RuntimeError("milvus down"))), \
             patch.object(notif_svc, "abroadcast", new=bc):
            with pytest.raises(HTTPException) as exc_info:
                await mr_module._ensure_ready(eid=10, uid=20)
        assert exc_info.value.status_code == 503
        await _drain_alert_tasks()
        assert bc.await_count == 1
        assert bc.await_args.kwargs["eid"] == 10
        assert bc.await_args.kwargs["uid"] == 20
        payload: NotificationCreate = bc.await_args.kwargs["payload"]
        assert payload.code == "ops.infra.milvus.unavailable"
        assert payload.payload == {
            "component": "milvus",
            "operation": "ensure_collections",
            "error_type": "RuntimeError",
        }
