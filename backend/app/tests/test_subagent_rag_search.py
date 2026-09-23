"""rag_search 子代理单元测试。

结构同 test_subagent_intel_query.py，差异点：
- 异常类名（RagSearchError / NoQuestionError / RagInvokeTimeoutError / RagResultParseError）
- 超时阈值（60s，测试用 sleep 65s 触发）
- 参数名（question + doc_filter 而非 query + context_hint）
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.subagent.rag_search.exceptions import (
    NoQuestionError,
    RagAgentBuildError,
    RagInvokeTimeoutError,
    RagResultParseError,
    RagSearchError,
)
from app.agent.subagent.rag_search.service import ainvoke_rag_search
from app.agent.subagent.rag_search.tools import route_to_rag_search


def _mock_result(content: str = "ok") -> dict:
    """构造 mock inner agent 返回值（messages[-1] 是 SimpleNamespace 模拟 AIMessage）。"""
    return {"messages": [SimpleNamespace(content=content)]}


@pytest.mark.asyncio
async def test_question_empty_raises_no_question():
    with pytest.raises(NoQuestionError):
        await ainvoke_rag_search("", None)
    with pytest.raises(NoQuestionError):
        await ainvoke_rag_search("   ", None)


@pytest.mark.asyncio
async def test_inner_agent_build_failure_propagates():
    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(side_effect=RagAgentBuildError("mock")),
    ):
        with pytest.raises(RagAgentBuildError):
            await ainvoke_rag_search("反无人机预案", None)


@pytest.mark.asyncio
async def test_inner_agent_timeout_raises_timeout_error():
    async def slow_invoke(*args, **kwargs):
        await asyncio.sleep(65)  # 超过 60s wall clock

    mock_agent = AsyncMock()
    mock_agent.ainvoke = slow_invoke
    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(RagInvokeTimeoutError):
            await ainvoke_rag_search("反无人机预案", None)


@pytest.mark.asyncio
async def test_result_parse_error_no_messages():
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value={})
    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(RagResultParseError):
            await ainvoke_rag_search("反无人机预案", None)


@pytest.mark.asyncio
async def test_normal_path_returns_content():
    expected = "### 检索结果\n- 来源：《反无人机应急预案》第 3 章\n- 相关度：高"
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value=_mock_result(expected))
    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        result = await ainvoke_rag_search("反无人机预案", None)
    assert result == expected


@pytest.mark.asyncio
async def test_doc_filter_passed_into_prompt():
    captured = []

    async def fake_invoke(payload, *, config):
        captured.append(payload["messages"][0]["content"])
        return _mock_result()

    mock_agent = AsyncMock()
    mock_agent.ainvoke = fake_invoke
    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        await ainvoke_rag_search("反无人机", ["反无人机", "低空防御"])
    assert "反无人机" in captured[0]
    assert "低空防御" in captured[0]


@pytest.mark.asyncio
async def test_tool_catches_exception_returns_warning_string():
    with patch(
        "app.agent.subagent.rag_search.tools.ainvoke_rag_search",
        new=AsyncMock(side_effect=NoQuestionError("mock")),
    ):
        result = await route_to_rag_search.ainvoke({"question": "", "doc_filter": None})
    assert result.startswith("⚠️")
    assert "RS_NO_QUESTION" in result


@pytest.mark.asyncio
async def test_tool_returns_markdown_on_success():
    with patch(
        "app.agent.subagent.rag_search.tools.ainvoke_rag_search",
        new=AsyncMock(return_value="### 检索结果\n- 来源：《X》\n- 相关度：高"),
    ):
        result = await route_to_rag_search.ainvoke({"question": "X", "doc_filter": None})
    assert "检索结果" in result
