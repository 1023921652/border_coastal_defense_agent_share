"""2 子代理的专业级补充测试（test_subagent_*.py 的补强）。

覆盖基础测试套件未覆盖的维度：
1. 懒加载单例的并发安全（asyncio.Lock 双检锁）：N 个并发调用只构建一次
2. reset_*_agent() 函数正确性：清除单例后下次调用应重建
3. 所有业务异常子类在 @tool 层的返回字符串（不只是 NoQuestionError）
4. service 层 contextvar 保留：已 set 的 tenant/user 不被 config 覆盖
5. agent name 全局唯一（chat stream filter 依赖）
6. route_to_* @tool schema 合法（name/description/args 齐全，供主 agent LLM 选择）
7. propagate_tenant_context_from_config 共享 helper：contextvar 已 set 沿用，未 set 从 config 重建
8. service 层对未知异常（非业务异常子类）的包装：兜底转基类异常
9. recursion_limit 超时路径（mock 抛 RecursionError → 应包装为业务异常基类）

注：原情报查询子代理相关用例已随 defense 业务下线移除。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.rag_search.agent import (
    get_rag_agent,
    reset_rag_agent,
)
from app.agent.subagent.rag_search.exceptions import (
    NoQuestionError,
    RagAgentBuildError,
    RagInvokeTimeoutError,
    RagResultParseError,
    RagSearchError,
)
from app.agent.subagent.rag_search.service import ainvoke_rag_search
from app.agent.subagent.rag_search.tools import route_to_rag_search
from app.agent.subagent.weather.agent import (
    get_weather_agent,
    reset_weather_agent,
)
from app.agent.subagent.weather.exceptions import (
    NoWeatherRequestError,
    WeatherAgentBuildError,
    WeatherError,
    WeatherInvokeTimeoutError,
    WeatherResultParseError,
)
from app.agent.subagent.weather.service import ainvoke_weather
from app.agent.subagent.weather.tools import route_to_weather
from app.core.context import (
    scopes_ctx_var,
    tenant_id_ctx_var,
    user_id_ctx_var,
)


def _mock_result(content: str = "ok") -> dict:
    return {"messages": [SimpleNamespace(content=content)]}


def _make_mock_agent() -> MagicMock:
    """构造 mock inner agent，ainvoke 返回合法 result。"""
    agent = MagicMock()
    agent.ainvoke = AsyncMock(return_value=_mock_result())
    return agent


# ============================================================
# 1. 懒加载单例的并发安全：10 个并发调用只构建一次
# ============================================================

@pytest.mark.asyncio
async def test_rag_concurrent_calls_build_only_once():
    reset_rag_agent()
    build_count = [0]

    def counting_create_agent(**kwargs):
        build_count[0] += 1
        return _make_mock_agent()

    with patch(
        "app.agent.subagent.rag_search.agent.create_agent",
        side_effect=counting_create_agent,
    ):
        await asyncio.gather(*[get_rag_agent() for _ in range(10)])

    assert build_count[0] == 1
    reset_rag_agent()


@pytest.mark.asyncio
async def test_weather_concurrent_calls_build_only_once():
    reset_weather_agent()
    build_count = [0]

    def counting_create_agent(**kwargs):
        build_count[0] += 1
        return _make_mock_agent()

    with patch(
        "app.agent.subagent.weather.agent.create_agent",
        side_effect=counting_create_agent,
    ):
        await asyncio.gather(*[get_weather_agent() for _ in range(10)])

    assert build_count[0] == 1
    reset_weather_agent()


# ============================================================
# 2. reset_*_agent() 函数正确性
# ============================================================

@pytest.mark.asyncio
async def test_reset_rag_agent_forces_rebuild():
    reset_rag_agent()
    build_count = [0]

    def counting(**kwargs):
        build_count[0] += 1
        return _make_mock_agent()

    with patch(
        "app.agent.subagent.rag_search.agent.create_agent",
        side_effect=counting,
    ):
        await get_rag_agent()
        reset_rag_agent()
        await get_rag_agent()
    assert build_count[0] == 2
    reset_rag_agent()


@pytest.mark.asyncio
async def test_reset_weather_agent_forces_rebuild():
    reset_weather_agent()
    build_count = [0]

    def counting(**kwargs):
        build_count[0] += 1
        return _make_mock_agent()

    with patch(
        "app.agent.subagent.weather.agent.create_agent",
        side_effect=counting,
    ):
        await get_weather_agent()
        reset_weather_agent()
        await get_weather_agent()
    assert build_count[0] == 2
    reset_weather_agent()


# ============================================================
# 3. 所有业务异常子类在 @tool 层返回正确的 error_code 字符串
# ============================================================

@pytest.mark.parametrize(
    "exc_class,expected_code",
    [
        (NoQuestionError, "RS_NO_QUESTION"),
        (RagAgentBuildError, "RS_AGENT_BUILD"),
        (RagInvokeTimeoutError, "RS_TIMEOUT"),
        (RagResultParseError, "RS_RESULT_PARSE"),
    ],
)
@pytest.mark.asyncio
async def test_rag_tool_returns_correct_error_code(exc_class, expected_code):
    with patch(
        "app.agent.subagent.rag_search.tools.ainvoke_rag_search",
        new=AsyncMock(side_effect=exc_class("mock")),
    ):
        result = await route_to_rag_search.ainvoke(
            {"question": "x", "doc_filter": None}
        )
    assert result.startswith("⚠️")
    assert expected_code in result


@pytest.mark.parametrize(
    "exc_class,expected_code",
    [
        (NoWeatherRequestError, "W_NO_REQUEST"),
        (WeatherAgentBuildError, "W_AGENT_BUILD"),
        (WeatherInvokeTimeoutError, "W_TIMEOUT"),
        (WeatherResultParseError, "W_RESULT_PARSE"),
    ],
)
@pytest.mark.asyncio
async def test_weather_tool_returns_correct_error_code(exc_class, expected_code):
    with patch(
        "app.agent.subagent.weather.tools.ainvoke_weather",
        new=AsyncMock(side_effect=exc_class("mock")),
    ):
        result = await route_to_weather.ainvoke(
            {"request": "x", "kind": None}
        )
    assert result.startswith("⚠️")
    assert expected_code in result


# ============================================================
# 4. service 层保留已 set 的 contextvar（不被 inner_config 覆盖）
# ============================================================

@pytest.mark.asyncio
async def test_weather_service_preserves_set_contextvar():
    captured_config = []

    async def fake_invoke(payload, *, config):
        captured_config.append(config)
        return _mock_result()

    mock_agent = MagicMock()
    mock_agent.ainvoke = fake_invoke

    tok_t = tenant_id_ctx_var.set(11111)
    try:
        with patch(
            "app.agent.subagent.weather.service.get_weather_agent",
            new=AsyncMock(return_value=mock_agent),
        ):
            await ainvoke_weather("天气", "current")
    finally:
        tenant_id_ctx_var.reset(tok_t)

    assert captured_config[0]["configurable"]["tenant_id"] == 11111


@pytest.mark.asyncio
async def test_rag_service_preserves_set_contextvar():
    captured_config = []

    async def fake_invoke(payload, *, config):
        captured_config.append(config)
        return _mock_result()

    mock_agent = MagicMock()
    mock_agent.ainvoke = fake_invoke

    tok_t = tenant_id_ctx_var.set(22222)
    tok_u = user_id_ctx_var.set(33333)
    try:
        with patch(
            "app.agent.subagent.rag_search.service.get_rag_agent",
            new=AsyncMock(return_value=mock_agent),
        ):
            await ainvoke_rag_search("反无人机预案", None)
    finally:
        tenant_id_ctx_var.reset(tok_t)
        user_id_ctx_var.reset(tok_u)

    cfg = captured_config[0]["configurable"]
    assert cfg["tenant_id"] == 22222
    assert cfg["user_id"] == 33333


# ============================================================
# 5. service 层对未知异常的兜底包装（非业务子类 → 基类）
# ============================================================

@pytest.mark.asyncio
async def test_weather_service_wraps_unknown_exception():
    mock_agent = MagicMock()
    mock_agent.ainvoke = AsyncMock(side_effect=ValueError("weird"))

    with patch(
        "app.agent.subagent.weather.service.get_weather_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(WeatherError) as exc_info:
            await ainvoke_weather("天气", None)
        assert type(exc_info.value) is WeatherError
        assert exc_info.value.error_code == "W_UNKNOWN"


@pytest.mark.asyncio
async def test_rag_service_wraps_unknown_exception():
    mock_agent = MagicMock()
    mock_agent.ainvoke = AsyncMock(side_effect=ConnectionError("milvus down"))

    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(RagSearchError) as exc_info:
            await ainvoke_rag_search("反无人机", None)
        assert type(exc_info.value) is RagSearchError
        assert exc_info.value.error_code == "RS_UNKNOWN"


# ============================================================
# 6. recursion_limit 路径异常 → 包装为业务基类（不是 TimeoutError 子类）
# ============================================================

@pytest.mark.asyncio
async def test_rag_recursion_error_wrapped_as_base_class():
    """langgraph recursion_limit 触发 RecursionError → 应包装为 RagSearchError 基类（不是 Timeout 子类）。"""
    mock_agent = MagicMock()
    mock_agent.ainvoke = AsyncMock(side_effect=RecursionError("recursion limit reached"))

    with patch(
        "app.agent.subagent.rag_search.service.get_rag_agent",
        new=AsyncMock(return_value=mock_agent),
    ):
        with pytest.raises(RagSearchError) as exc_info:
            await ainvoke_rag_search("反无人机", None)
        # RecursionError 不是 asyncio.TimeoutError，所以走 except Exception 兜底
        assert type(exc_info.value) is RagSearchError
        assert exc_info.value.error_code == "RS_UNKNOWN"


# ============================================================
# 7. agent name 唯一性（chat stream filter 依赖）
# ============================================================

@pytest.mark.asyncio
async def test_inner_agent_names_are_globally_unique():
    """2 个 agent name 必须唯一（chat service.stream_chat 按 lc_agent_name 过滤 inner token）。"""
    # create_agent 的 name 参数硬编码在 agent.py，通过构建后从 kwargs 取
    names = []

    reset_rag_agent()
    with patch(
        "app.agent.subagent.rag_search.agent.create_agent",
        side_effect=lambda **kw: names.append(kw.get("name")) or _make_mock_agent(),
    ):
        await get_rag_agent()

    reset_weather_agent()
    with patch(
        "app.agent.subagent.weather.agent.create_agent",
        side_effect=lambda **kw: names.append(kw.get("name")) or _make_mock_agent(),
    ):
        await get_weather_agent()

    inner_names = names  # [rag_search_agent, weather_agent]
    assert len(inner_names) == 2
    assert len(set(inner_names)) == 2, f"inner agent names not unique: {inner_names}"
    assert "rag_search_agent" in inner_names
    assert "weather_agent" in inner_names

    reset_rag_agent()
    reset_weather_agent()


# ============================================================
# 8. route_to_* @tool schema 合法性（name/description/args 齐全）
# ============================================================

def test_route_to_rag_search_schema_valid():
    assert route_to_rag_search.name == "route_to_rag_search"
    assert route_to_rag_search.description
    assert len(route_to_rag_search.description) > 50
    # args_schema 必须是 pydantic BaseModel
    args_schema = route_to_rag_search.args_schema
    assert args_schema is not None
    fields = args_schema.model_fields
    assert "question" in fields
    assert "doc_filter" in fields
    # question 是必填
    assert fields["question"].is_required()


def test_route_to_weather_schema_valid():
    assert route_to_weather.name == "route_to_weather"
    assert route_to_weather.description
    assert len(route_to_weather.description) > 50
    fields = route_to_weather.args_schema.model_fields
    assert "request" in fields
    assert "kind" in fields
    assert fields["request"].is_required()


# ============================================================
# 9. propagate_tenant_context_from_config 共享 helper
# ============================================================

@pytest.mark.asyncio
async def test_propagate_skips_when_contextvar_already_set():
    """contextvar 已 set → propagate 不应覆盖（沿用当前值）。"""
    tok = tenant_id_ctx_var.set(999)
    try:
        config = {
            "configurable": {
                "tenant_id": 111,  # config 里的值应被忽略
                "user_id": None,
                "scopes": [],
            }
        }
        async with propagate_tenant_context_from_config(config):
            assert tenant_id_ctx_var.get() == 999  # 沿用，不是 111
    finally:
        tenant_id_ctx_var.reset(tok)


@pytest.mark.asyncio
async def test_propagate_rebuilds_from_config_when_missing():
    """contextvar 未 set → propagate 从 config 重建。

    注：with_tenant_context 内部把 tenant_id 存为 str（见 app/core/tenant.py:46），
    所以断言用 '555' 不是 555。
    """
    tok = tenant_id_ctx_var.set(None)
    try:
        config = {
            "configurable": {
                "tenant_id": 555,
                "user_id": 666,
                "scopes": ["zone:read"],
            }
        }
        async with propagate_tenant_context_from_config(config):
            assert tenant_id_ctx_var.get() == "555"
            assert user_id_ctx_var.get() == "666"
            assert "zone:read" in scopes_ctx_var.get()
    finally:
        tenant_id_ctx_var.reset(tok)


@pytest.mark.asyncio
async def test_propagate_restores_after_exit():
    """退出 async with 后应还原进入前的 contextvar 状态。"""
    tok = tenant_id_ctx_var.set(777)
    try:
        config = {
            "configurable": {
                "tenant_id": 888,
                "user_id": None,
                "scopes": [],
            }
        }
        async with propagate_tenant_context_from_config(config):
            pass  # 进入时可能 set 也可能沿用
        # 退出后应恢复为 777
        assert tenant_id_ctx_var.get() == 777
    finally:
        tenant_id_ctx_var.reset(tok)


# ============================================================
# 10. exception 基类的属性契约（error_code 覆盖）
# ============================================================

def test_weather_exception_subclass_inherits_error_code():
    """子类的 error_code 应覆盖基类。"""
    assert WeatherError().error_code == "W_UNKNOWN"
    assert NoWeatherRequestError().error_code == "W_NO_REQUEST"
    assert WeatherAgentBuildError().error_code == "W_AGENT_BUILD"
    assert WeatherInvokeTimeoutError().error_code == "W_TIMEOUT"
    assert WeatherResultParseError().error_code == "W_RESULT_PARSE"


def test_rag_exception_subclass_inherits_error_code():
    assert RagSearchError().error_code == "RS_UNKNOWN"
    assert NoQuestionError().error_code == "RS_NO_QUESTION"
    assert RagAgentBuildError().error_code == "RS_AGENT_BUILD"
    assert RagInvokeTimeoutError().error_code == "RS_TIMEOUT"
    assert RagResultParseError().error_code == "RS_RESULT_PARSE"
