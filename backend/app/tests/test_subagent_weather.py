"""weather 子代理单元测试。

结构同 test_subagent_rag_search.py，差异点：
- 异常类名（WeatherError / NoWeatherRequestError / WeatherInvokeTimeoutError / WeatherResultParseError）
- 超时阈值（20s，测试用 sleep 25s 触发）
- 参数名（request + kind 而非 question + doc_filter）
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.subagent.weather.exceptions import (
    NoWeatherRequestError,
    WeatherAgentBuildError,
    WeatherError,
    WeatherInvokeTimeoutError,
    WeatherResultParseError,
)
from app.agent.subagent.weather.service import ainvoke_weather
from app.agent.subagent.weather.tools import route_to_weather


def _mock_result(content: str = "ok") -> dict:
    """构造 mock inner agent 返回值（messages[-1] 是 SimpleNamespace 模拟 AIMessage）。"""
    return {"messages": [SimpleNamespace(content=content)]}


@pytest.mark.asyncio
async def test_request_empty_raises_no_request():
    with pytest.raises(NoWeatherRequestError):
        await ainvoke_weather("", None)
    with pytest.raises(NoWeatherRequestError):
        await ainvoke_weather("   ", "current")


@pytest.mark.asyncio
async def test_inner_agent_build_failure_propagates():
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(side_effect=WeatherAgentBuildError("mock")),
    ):
        with pytest.raises(WeatherAgentBuildError):
            await ainvoke_weather("SEA_CORE_01 天气", "current")


@pytest.mark.asyncio
async def test_inner_agent_timeout_raises_timeout_error():
    async def slow_invoke(*args, **kwargs):
        await asyncio.sleep(25)  # 超过 20s wall clock

    mock_agent = AsyncMock()
    mock_agent.ainvoke = slow_invoke
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(WeatherInvokeTimeoutError):
            await ainvoke_weather("SEA_CORE_01 天气", "current")


@pytest.mark.asyncio
async def test_result_parse_error_no_messages():
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value={})
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(WeatherResultParseError):
            await ainvoke_weather("SEA_CORE_01 天气", "current")


@pytest.mark.asyncio
async def test_normal_path_returns_content():
    expected = "### 天气查询结果\n温度 25°C 风速 3 级"
    mock_agent = AsyncMock()
    mock_agent.ainvoke = AsyncMock(return_value=_mock_result(expected))
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        result = await ainvoke_weather("SEA_CORE_01 天气", "current")
    assert result == expected


@pytest.mark.asyncio
async def test_kind_passed_into_prompt():
    captured = []

    async def fake_invoke(payload, *, config):
        captured.append(payload["messages"][0]["content"])
        return _mock_result()

    mock_agent = AsyncMock()
    mock_agent.ainvoke = fake_invoke
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        await ainvoke_weather("台风预警", "alerts")
    assert "alerts" in captured[0]


@pytest.mark.asyncio
async def test_kind_none_does_not_inject_section():
    captured = []

    async def fake_invoke(payload, *, config):
        captured.append(payload["messages"][0]["content"])
        return _mock_result()

    mock_agent = AsyncMock()
    mock_agent.ainvoke = fake_invoke
    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        await ainvoke_weather("SEA_CORE_01 天气", None)
    assert "## kind" not in captured[0]


@pytest.mark.asyncio
async def test_tool_catches_exception_returns_warning_string():
    with patch(
        "app.agent.subagent.weather.tools.ainvoke_weather",
        new=AsyncMock(side_effect=NoWeatherRequestError("mock")),
    ):
        result = await route_to_weather.ainvoke({"request": "", "kind": None})
    assert result.startswith("⚠️")
    assert "W_NO_REQUEST" in result


@pytest.mark.asyncio
async def test_tool_returns_markdown_on_success():
    with patch(
        "app.agent.subagent.weather.tools.ainvoke_weather",
        new=AsyncMock(return_value="### 天气查询结果\n温度 25°C"),
    ):
        result = await route_to_weather.ainvoke({"request": "SEA_CORE_01 天气", "kind": "current"})
    assert "温度" in result
