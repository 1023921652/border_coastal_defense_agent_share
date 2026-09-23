"""Mineru RAG @tool contextvar 测试（v2 新增）。

验证 3 个 @tool 入口的 tenant context 解析行为：
- contextvar 已 set（正数 eid）→ 透传给 service
- contextvar 未 set / eid<=0 → 抛 TenantContextMissingError（必须 re-raise）
- service 抛 TenantContextMissingError → @tool 也 re-raise（不被 except 吞）
- service 抛其他异常 → @tool 转 fallback 字符串

策略：mock service 函数；显式包/不包 with_tenant_context；调用 @tool.ainvoke。
注：mineru_tools 顶层 import 触发 app.agent.tool.__init__ 循环（mineru_rag.tools
↔ app.agent.tool 双向引用）；改在测试内 lazy import。
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

from app.core.tenant import with_tenant_context


# ==========================================
# 调用 @tool 的辅助
# ==========================================
def _load_tools():
    """lazy import 避免 circular。

    mineru_rag/tools.py 顶层 import app.agent.tool._shared.exceptions →
    触发 app.agent.tool.__init__ → 反向 import mineru_rag.tools（循环）。
    必须先确保 app.agent.tool 整体加载完成，再 import mineru_rag.tools。
    """
    import app.agent.tool  # noqa: F401 触发 __init__ 完整执行
    from app.agent.rag.mineru_rag import tools as mineru_tools
    return mineru_tools


async def _invoke_tool(tool_obj, *args):
    """@tool 装饰器返回 StructuredTool；用 .ainvoke 异步调。"""
    return await tool_obj.ainvoke(*args)


# ==========================================
# _resolve_eid 单元测试
# ==========================================
class TestResolveEid:
    """_resolve_eid 是 @tool 与 service 之间的桥；从 contextvar 取 eid。"""

    async def test_returns_eid_when_set(self):
        """contextvar set 后 _resolve_eid 返该值。"""
        mineru_tools = _load_tools()
        async with with_tenant_context(tenant_id=42, user_id=1):
            assert mineru_tools._resolve_eid() == 42

    async def test_raises_when_not_set(self):
        """contextvar 未 set → 抛 TenantContextMissingError。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            mineru_tools._resolve_eid()

    async def test_raises_when_zero(self):
        """contextvar set=0 → 视作未设置抛错。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError
        from app.core.context import tenant_id_ctx_var

        token = tenant_id_ctx_var.set("0")
        try:
            with pytest.raises(TenantContextMissingError):
                mineru_tools._resolve_eid()
        finally:
            tenant_id_ctx_var.reset(token)

    async def test_raises_when_negative(self):
        """负数 eid 视作未设置。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError
        from app.core.context import tenant_id_ctx_var

        token = tenant_id_ctx_var.set("-1")
        try:
            with pytest.raises(TenantContextMissingError):
                mineru_tools._resolve_eid()
        finally:
            tenant_id_ctx_var.reset(token)

    async def test_raises_when_non_numeric(self):
        """非数字字符串视作未设置。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError
        from app.core.context import tenant_id_ctx_var

        token = tenant_id_ctx_var.set("abc")
        try:
            with pytest.raises(TenantContextMissingError):
                mineru_tools._resolve_eid()
        finally:
            tenant_id_ctx_var.reset(token)


# ==========================================
# mineru_simple_search
# ==========================================
class TestSimpleSearchTool:
    async def test_eid_propagated_to_service(self):
        """contextvar eid=5 → service 收到 enterprise_id=5。"""
        mineru_tools = _load_tools()
        with patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async with with_tenant_context(tenant_id=5, user_id=1):
                result = await _invoke_tool(mineru_tools.mineru_simple_search, "test")

            mock_search.assert_awaited_once()
            kwargs = mock_search.await_args.kwargs
            assert kwargs["enterprise_id"] == 5
            assert "未命中" in result

    async def test_missing_context_raises_not_caught(self):
        """contextvar 未 set → @tool 必须 re-raise TenantContextMissingError。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await _invoke_tool(mineru_tools.mineru_simple_search, "test")

    async def test_service_failure_returns_fallback_string(self):
        """service 抛 RuntimeError（非 TenantContextMissing）→ @tool 转 fallback 字符串。"""
        mineru_tools = _load_tools()
        with patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ):
            async with with_tenant_context(tenant_id=1, user_id=1):
                result = await _invoke_tool(mineru_tools.mineru_simple_search, "test")

            assert "检索失败" in result
            assert "RuntimeError" in result
            assert "boom" in result

    async def test_tenant_context_missing_propagates_through_service(self):
        """service 内部抛 TenantContextMissingError → @tool 也 re-raise。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(side_effect=TenantContextMissingError("sim")),
        ):
            async with with_tenant_context(tenant_id=1, user_id=1):
                with pytest.raises(TenantContextMissingError):
                    await _invoke_tool(mineru_tools.mineru_simple_search, "test")


# ==========================================
# mineru_fulltext_search
# ==========================================
class TestFulltextSearchTool:
    async def test_eid_propagated_to_bm25_service(self):
        mineru_tools = _load_tools()
        with patch.object(
            mineru_tools,
            "afulltext_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async with with_tenant_context(tenant_id=7, user_id=1):
                result = await _invoke_tool(mineru_tools.mineru_fulltext_search, "国防法")

            kwargs = mock_search.await_args.kwargs
            assert kwargs["enterprise_id"] == 7
            assert "未命中" in result

    async def test_missing_context_raises(self):
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await _invoke_tool(mineru_tools.mineru_fulltext_search, "test")

    async def test_service_failure_returns_fallback_string(self):
        mineru_tools = _load_tools()
        with patch.object(
            mineru_tools,
            "afulltext_search",
            new=AsyncMock(side_effect=ValueError("bad query")),
        ):
            async with with_tenant_context(tenant_id=1, user_id=1):
                result = await _invoke_tool(mineru_tools.mineru_fulltext_search, "test")

            assert "检索失败" in result
            assert "ValueError" in result


# ==========================================
# mineru_decomposed_search
# ==========================================
class TestDecomposedSearchTool:
    """分解检索：LLM 拆分子查询 + 并行检索合并。"""

    async def test_missing_context_raises_before_llm_call(self):
        """contextvar 未 set → 在调 LLM 之前就抛（_resolve_eid 早于 _adecompose）。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        with pytest.raises(TenantContextMissingError):
            await _invoke_tool(mineru_tools.mineru_decomposed_search, "test")

    async def test_eid_propagated_to_each_subquery_search(self):
        """decomposed 每个 sub_query 都带同一 eid 调 service。"""
        mineru_tools = _load_tools()
        async def _fake_adecompose(query, max_n):
            return ["子1", "子2"], "fallback_q"

        with patch.object(
            mineru_tools, "_adecompose", new=_fake_adecompose,
        ), patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async with with_tenant_context(tenant_id=99, user_id=1):
                result = await _invoke_tool(
                    mineru_tools.mineru_decomposed_search, "对比 A 和 B"
                )

            assert mock_search.await_count == 3
            for call in mock_search.await_args_list:
                assert call.kwargs["enterprise_id"] == 99

    async def test_decompose_returns_empty_falls_back_to_direct_search(self):
        """LLM 拆分失败 → 回退到直接 search（带 eid）。"""
        mineru_tools = _load_tools()
        async def _empty_adecompose(query, max_n):
            return [], ""

        with patch.object(
            mineru_tools, "_adecompose", new=_empty_adecompose,
        ), patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async with with_tenant_context(tenant_id=1, user_id=1):
                result = await _invoke_tool(
                    mineru_tools.mineru_decomposed_search, "test"
                )

            assert mock_search.await_count == 1
            assert mock_search.await_args.kwargs["enterprise_id"] == 1

    async def test_subquery_failure_does_not_abort_others(self):
        """单个子查询失败不中断其他子查询（_safe_search 吞 Exception 返 []）。"""
        mineru_tools = _load_tools()
        async def _fake_adecompose(query, max_n):
            return ["ok_q", "bad_q"], ""

        async def _mock_search(query, *, enterprise_id):
            if query == "bad_q":
                raise RuntimeError("simulated")
            return []

        with patch.object(
            mineru_tools, "_adecompose", new=_fake_adecompose,
        ), patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=_mock_search,
        ):
            async with with_tenant_context(tenant_id=1, user_id=1):
                result = await _invoke_tool(
                    mineru_tools.mineru_decomposed_search, "test"
                )
                assert isinstance(result, str)

    async def test_tenant_missing_in_subquery_propagates(self):
        """子查询过程中抛 TenantContextMissingError → 必须 re-raise。"""
        mineru_tools = _load_tools()
        from app.agent.tool._shared.exceptions import TenantContextMissingError

        async def _fake_adecompose(query, max_n):
            return ["q1"], ""

        async def _mock_search(query, *, enterprise_id):
            raise TenantContextMissingError("sim")

        with patch.object(
            mineru_tools, "_adecompose", new=_fake_adecompose,
        ), patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=_mock_search,
        ):
            async with with_tenant_context(tenant_id=1, user_id=1):
                with pytest.raises(TenantContextMissingError):
                    await _invoke_tool(
                        mineru_tools.mineru_decomposed_search, "test"
                    )


# ==========================================
# 跨租户隔离验证（@tool 层）
# ==========================================
class TestTenantIsolationInTool:
    """验证不同 tenant context 下，service 收到不同 eid。"""

    async def test_different_tenants_get_different_eid(self):
        """tenant A 切到 tenant B → service 收到不同 eid。"""
        mineru_tools = _load_tools()
        with patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async with with_tenant_context(tenant_id=100, user_id=1):
                await _invoke_tool(mineru_tools.mineru_simple_search, "test")
                assert mock_search.await_args.kwargs["enterprise_id"] == 100

            async with with_tenant_context(tenant_id=200, user_id=1):
                await _invoke_tool(mineru_tools.mineru_simple_search, "test")
                assert mock_search.await_args.kwargs["enterprise_id"] == 200

    async def test_contextvar_not_leaked_across_async_tasks(self):
        """contextvar 是 task-local，并发任务间互不污染。"""
        import asyncio
        mineru_tools = _load_tools()

        with patch.object(
            mineru_tools,
            "ahierarchical_search",
            new=AsyncMock(return_value=[]),
        ) as mock_search:
            async def _task_a():
                async with with_tenant_context(tenant_id=11, user_id=1):
                    await _invoke_tool(mineru_tools.mineru_simple_search, "a")
                    return mock_search.await_args.kwargs["enterprise_id"]

            async def _task_b():
                try:
                    await _invoke_tool(mineru_tools.mineru_simple_search, "b")
                    return "no_error"
                except Exception as e:
                    return type(e).__name__

            results = await asyncio.gather(_task_a(), _task_b())

            assert results[0] == 11
            assert results[1] == "TenantContextMissingError"
