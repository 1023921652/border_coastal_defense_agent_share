"""checkpointer 工厂单元测试。

覆盖：
- 主 agent 命名空间固定为 settings.redis_checkpoint_namespace_main
- 子代理 flag=False（默认）→ None
- 子代理 flag=True → 独立 namespace saver（4 个子代理 namespace 互不相同）
- 同 namespace 复用单例（_saver_cache 命中）
- 不同 namespace 返回不同 saver
- 任一构造异常 → None（agent 不阻塞）
- asetup() 失败仍返回 saver（不阻塞 agent 构建）
- reset_all_checkpointers 清空缓存
- 集成：子代理 agent.py 在 flag on/off 下行为正确
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agent.checkpointer import (
    _saver_cache,
    get_main_checkpointer,
    get_redis_checkpointer,
    get_subagent_checkpointer,
    reset_all_checkpointers,
)


@pytest.fixture(autouse=True)
def _reset_saver_cache():
    """每个用例前后清空单例缓存，保证隔离。"""
    reset_all_checkpointers()
    yield
    reset_all_checkpointers()


def _patch_redis_saver(mock_saver: MagicMock | None = None):
    """组合 patch：langgraph AsyncRedisSaver + state_redis_client。

    返回 (patcher, mock_saver) —— mock_saver 默认 MagicMock 含 async asetup。
    """
    if mock_saver is None:
        mock_saver = MagicMock()
        mock_saver.asetup = AsyncMock()
    patcher_cls = patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    )
    return patcher_cls, mock_saver


# ============================================================
# 主 agent 入口
# ============================================================

@pytest.mark.asyncio
async def test_main_checkpointer_uses_configured_namespace():
    """主 agent 入口使用 settings.redis_checkpoint_namespace_main 作为 namespace。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls, patch(
        "app.agent.checkpointer.settings.redis_checkpoint_namespace_main",
        "main_agent",
    ):
        saver = await get_main_checkpointer()

    assert saver is mock_saver
    mock_cls.assert_called_once()
    kwargs = mock_cls.call_args.kwargs
    assert kwargs["checkpoint_prefix"] == "main_agent"


@pytest.mark.asyncio
async def test_main_checkpointer_can_override_namespace_via_settings():
    """改 settings.redis_checkpoint_namespace_main → 主 agent 入口跟着变。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls, patch(
        "app.agent.checkpointer.settings.redis_checkpoint_namespace_main",
        "custom_main_ns",
    ):
        await get_main_checkpointer()

    kwargs = mock_cls.call_args.kwargs
    assert kwargs["checkpoint_prefix"] == "custom_main_ns"


# ============================================================
# 子代理入口（flag on/off）
# ============================================================

@pytest.mark.asyncio
async def test_subagent_checkpointer_disabled_returns_none():
    """settings.subagent_checkpointer_enabled=False（默认）→ 始终返回 None。"""
    with patch(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", False
    ):
        for name in ["intel_query", "rag_search", "weather", "emergency_response"]:
            result = await get_subagent_checkpointer(name)
            assert result is None, f"{name} should be None when flag off"


@pytest.mark.asyncio
async def test_subagent_checkpointer_enabled_returns_saver():
    """flag=True → 返回带 subagent:{name} namespace 的 saver。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls, patch(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", True
    ):
        result = await get_subagent_checkpointer("intel_query")

    assert result is mock_saver
    kwargs = mock_cls.call_args.kwargs
    assert kwargs["checkpoint_prefix"] == "subagent:intel_query"


@pytest.mark.asyncio
async def test_each_subagent_has_distinct_namespace():
    """4 个子代理调用 → 4 个不同 namespace 的 saver 实例（隔离）。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls, patch(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", True
    ):
        for name in ["intel_query", "rag_search", "weather", "emergency_response"]:
            await get_subagent_checkpointer(name)

    namespaces = [c.kwargs["checkpoint_prefix"] for c in mock_cls.call_args_list]
    assert len(set(namespaces)) == 4
    assert "subagent:intel_query" in namespaces
    assert "subagent:rag_search" in namespaces
    assert "subagent:weather" in namespaces
    assert "subagent:emergency_response" in namespaces


# ============================================================
# 单例缓存
# ============================================================

@pytest.mark.asyncio
async def test_same_namespace_reuses_singleton():
    """同 namespace 多次调用 → 仅构造一次 AsyncRedisSaver。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls:
        s1 = await get_redis_checkpointer("main_agent")
        s2 = await get_redis_checkpointer("main_agent")
        s3 = await get_redis_checkpointer("main_agent")

    assert s1 is s2 is s3 is mock_saver
    assert mock_cls.call_count == 1


@pytest.mark.asyncio
async def test_different_namespaces_build_different_savers():
    """不同 namespace → 不同 saver 实例（cache miss）。"""
    savers = []
    patcher_obj = patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        side_effect=lambda **kw: (savers.append(MagicMock(asetup=AsyncMock())) or savers[-1]),
    )
    with patcher_obj:
        s1 = await get_redis_checkpointer("main_agent")
        s2 = await get_redis_checkpointer("subagent:intel_query")

    assert s1 is not s2
    assert len(savers) == 2


# ============================================================
# 异常路径（不阻塞 agent 构建）
# ============================================================

@pytest.mark.asyncio
async def test_redis_constructor_failure_returns_none():
    """AsyncRedisSaver 构造抛异常 → 返回 None，不抛出。"""
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        side_effect=RuntimeError("redis unreachable"),
    ):
        result = await get_redis_checkpointer("main_agent")
    assert result is None


@pytest.mark.asyncio
async def test_assetup_failure_still_returns_saver():
    """asetup() 失败（RediSearch 未加载）→ saver 仍返回（agent 构建不阻塞）。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock(side_effect=RuntimeError("FT.CREATE unsupported"))
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ):
        result = await get_redis_checkpointer("main_agent")

    assert result is mock_saver  # saver 已构造，asetup 失败不阻塞
    # 同时不写入 cache（避免后续 reuse 一个半坏的 saver？）
    # 实际我们写入 cache（保证不重复 asetup），验证：
    assert "main_agent" in _saver_cache


@pytest.mark.asyncio
async def test_subagent_flag_true_constructor_fail_returns_none():
    """flag=True 但构造失败 → 返回 None（agent 退化为无状态）。"""
    with patch(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", True
    ), patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        side_effect=ConnectionError("redis down"),
    ):
        result = await get_subagent_checkpointer("intel_query")
    assert result is None


# ============================================================
# reset_all_checkpointers
# ============================================================

@pytest.mark.asyncio
async def test_reset_all_checkpointers_clears_cache():
    """reset 后 cache 为空，下次调用重新构造。"""
    mock_saver = MagicMock()
    mock_saver.asetup = AsyncMock()
    with patch(
        "langgraph.checkpoint.redis.aio.AsyncRedisSaver",
        return_value=mock_saver,
    ) as mock_cls:
        await get_redis_checkpointer("main_agent")
        assert "main_agent" in _saver_cache
        reset_all_checkpointers()
        assert "main_agent" not in _saver_cache
        # 再次调用 → 重新构造
        await get_redis_checkpointer("main_agent")
        assert mock_cls.call_count == 2  # 重新构造了


# ============================================================
# 集成：子代理 agent.py 在 flag on/off 下行为正确
# ============================================================

@pytest.mark.asyncio
async def test_intel_agent_builds_stateless_when_flag_off(monkeypatch):
    """flag=False → intel_query agent 的 checkpointer=None。"""
    from app.agent.subagent.intel_query.agent import (
        get_intel_agent,
        reset_intel_agent,
    )

    reset_intel_agent()
    monkeypatch.setattr(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", False
    )

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    with patch(
        "app.agent.subagent.intel_query.agent.create_agent",
        side_effect=fake_create,
    ):
        await get_intel_agent()

    assert captured["checkpointer"] is None
    reset_intel_agent()


@pytest.mark.asyncio
async def test_intel_agent_builds_with_saver_when_flag_on(monkeypatch):
    """flag=True → intel_query agent 的 checkpointer 不为 None。"""
    from app.agent.subagent.intel_query.agent import (
        get_intel_agent,
        reset_intel_agent,
    )

    reset_intel_agent()
    monkeypatch.setattr(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", True
    )

    fake_saver = MagicMock()
    monkeypatch.setattr(
        "app.agent.checkpointer.get_redis_checkpointer",
        AsyncMock(return_value=fake_saver),
    )

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    with patch(
        "app.agent.subagent.intel_query.agent.create_agent",
        side_effect=fake_create,
    ):
        await get_intel_agent()

    assert captured["checkpointer"] is fake_saver
    reset_intel_agent()


@pytest.mark.asyncio
async def test_emergency_agent_builds_stateless_when_flag_off(monkeypatch):
    """flag=False → emergency_response agent 的 checkpointer=None。"""
    from app.agent.subagent.emergency_response.agent import (
        get_emergency_agent,
        reset_emergency_agent,
    )

    reset_emergency_agent()
    monkeypatch.setattr(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", False
    )

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    with patch(
        "app.agent.subagent.emergency_response.agent.create_agent",
        side_effect=fake_create,
    ):
        await get_emergency_agent()

    assert captured["checkpointer"] is None
    reset_emergency_agent()


@pytest.mark.asyncio
async def test_weather_agent_builds_with_saver_when_flag_on(monkeypatch):
    """flag=True → weather agent 的 checkpointer 不为 None。"""
    from app.agent.subagent.weather.agent import (
        get_weather_agent,
        reset_weather_agent,
    )

    reset_weather_agent()
    monkeypatch.setattr(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", True
    )

    fake_saver = MagicMock()
    monkeypatch.setattr(
        "app.agent.checkpointer.get_redis_checkpointer",
        AsyncMock(return_value=fake_saver),
    )

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    with patch(
        "app.agent.subagent.weather.agent.create_agent",
        side_effect=fake_create,
    ):
        await get_weather_agent()

    assert captured["checkpointer"] is fake_saver
    reset_weather_agent()
