"""intel_query 子代理单元测试。

覆盖：
- 参数校验（query 空字符串 → NoQueryError）
- inner agent 构建失败（mock get_intel_agent 抛 IntelAgentBuildError → 透传）
- inner agent 超时（mock ainvoke sleep 35s → IntelInvokeTimeoutError）
- 结果解析（mock result 无 messages → IntelResultParseError；content 非 str → 同）
- 正常路径（mock result 含 markdown → 返回 str）
- route_to_intel_query @tool 异常转字符串

mock 策略：mock service.get_intel_agent（绕过真实 create_agent + LLM）。
不依赖 DB / Redis / LLM，纯单测。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.subagent.intel_query.exceptions import (
    IntelAgentBuildError,
    IntelInvokeTimeoutError,
    IntelQueryError,
    IntelResultParseError,
    NoQueryError,
)
from app.agent.subagent.intel_query.service import ainvoke_intel_query
from app.agent.subagent.intel_query.tools import route_to_intel_query


def _mock_result(content: str = "ok") -> dict:
    """构造 mock inner agent 返回值（messages[-1] 是 SimpleNamespace 模拟 AIMessage）。"""
    return {"messages": [SimpleNamespace(content=content)]}


# ============ 参数校验 ============

@pytest.mark.asyncio
async def test_query_empty_raises_no_query():
    with pytest.raises(NoQueryError):
        await ainvoke_intel_query("", None)


@pytest.mark.asyncio
async def test_query_whitespace_only_raises_no_query():
    with pytest.raises(NoQueryError):
        await ainvoke_intel_query("   \n\t  ", None)


@pytest.mark.asyncio
async def test_query_strips_whitespace(monkeypatch):
    captured_query = []

    async def fake_invoke(payload, *, config):
        captured_query.append(payload["messages"][0]["content"])
        return _mock_result()

    mock_agent = AsyncMock()
    mock_agent.ainvoke = fake_invoke
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        await ainvoke_intel_query("  目标 1 详情  ", None)
    assert "目标 1 详情" in captured_query[0]


# ============ inner agent 构建失败 ============

@pytest.mark.asyncio
async def test_inner_agent_build_failure_propagates():
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(side_effect=IntelAgentBuildError("mock build fail")),
    ):
        with pytest.raises(IntelAgentBuildError):
            await ainvoke_intel_query("目标 1 详情", None)


# ============ 超时 ============

@pytest.mark.asyncio
async def test_inner_agent_timeout_raises_timeout_error():
    async def slow_invoke(*args, **kwargs):
        await asyncio.sleep(35)  # 超过 30s wall clock

    mock_agent = AsyncMock()
    mock_agent.ainvoke = slow_invoke
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(IntelInvokeTimeoutError) as exc_info:
            await ainvoke_intel_query("目标 1 详情", None)
        assert exc_info.value.error_code == "IQ_TIMEOUT"


# ============ 结果解析 ============

@pytest.mark.asyncio
async def test_result_no_messages_raises_parse_error():
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value={})  # 无 messages key
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(IntelResultParseError):
            await ainvoke_intel_query("目标 1 详情", None)


@pytest.mark.asyncio
async def test_result_non_string_content_raises_parse_error():
    # content 是 dict 不是 str → 应抛 IntelResultParseError
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value={
        "messages": [SimpleNamespace(content={"unexpected": "dict"})]
    })
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(IntelResultParseError):
            await ainvoke_intel_query("目标 1 详情", None)


# ============ 正常路径 ============

@pytest.mark.asyncio
async def test_normal_path_returns_content_string():
    expected_md = "| id | type |\n|---|---|\n| 1 | vessel |"
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value=_mock_result(expected_md))
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        result = await ainvoke_intel_query("目标 1 详情", "target_id=1")
    assert result == expected_md


@pytest.mark.asyncio
async def test_context_hint_passed_into_prompt():
    captured = []

    async def fake_invoke(payload, *, config):
        captured.append(payload["messages"][0]["content"])
        return _mock_result()

    mock_agent = AsyncMock()
    mock_agent.ainvoke = fake_invoke
    with patch(
        "app.agent.subagent.intel_query.service.get_intel_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        await ainvoke_intel_query("目标列表", "zone_code=SEA_CORE_01 time_iso=2026-08-03T00:00:00")
    assert "zone_code=SEA_CORE_01" in captured[0]
    assert "time_iso=2026-08-03T00:00:00" in captured[0]


# ============ route_to_intel_query @tool 异常转字符串 ============

@pytest.mark.asyncio
async def test_tool_catches_business_exception_returns_warning_string():
    with patch(
        "app.agent.subagent.intel_query.tools.ainvoke_intel_query",
        new=AsyncMock(side_effect=NoQueryError("mock")),
    ):
        result = await route_to_intel_query.ainvoke({"query": "", "context_hint": None})
    assert result.startswith("⚠️")
    assert "IQ_NO_QUERY" in result


@pytest.mark.asyncio
async def test_tool_catches_unexpected_exception_returns_warning_string():
    with patch(
        "app.agent.subagent.intel_query.tools.ainvoke_intel_query",
        new=AsyncMock(side_effect=RuntimeError("unexpected boom")),
    ):
        result = await route_to_intel_query.ainvoke({"query": "目标 1", "context_hint": None})
    assert result.startswith("⚠️")
    assert "IQ_UNKNOWN" in result
    assert "RuntimeError" in result


@pytest.mark.asyncio
async def test_tool_returns_markdown_on_success():
    with patch(
        "app.agent.subagent.intel_query.tools.ainvoke_intel_query",
        new=AsyncMock(return_value="| id | type |\n|---|---|\n| 1 | vessel |"),
    ):
        result = await route_to_intel_query.ainvoke({"query": "目标 1", "context_hint": None})
    assert "vessel" in result
