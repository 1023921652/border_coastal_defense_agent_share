"""测试 main agent 思考过程（中间 step 文本）流式显示协议。

验证 stream_chat 在 LangGraph astream_events 各种事件序列下，正确推送
delta.thinking 字段（增量 / 清零 / 搬家信号），且不污染 accumulated_parts
（→ _deferred_persist 的 assistant_text 仅含最终回复）。

通过 TestClient + app.dependency_overrides 替换 get_agent / get_current_user，
完全隔离 Redis 与 LLM。
"""
import json
from typing import Any, AsyncIterator
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.v1.chat import get_agent
from app.auth.deps import AuthContext, get_current_user
from app.chat import service as chat_service
from app.main import app


# ==========================================
# Mock 对象
# ==========================================
class MockChunk:
    """模拟 langchain AIMessageChunk（stream 事件）。

    支持 content / tool_call_chunks / tool_calls 三种字段，覆盖：
    - 纯文本 chunk（仅 content）
    - tool_call 流式增量（tool_call_chunks，部分 token）
    - tool_call 完整对象（tool_calls，end 事件齐全时）
    """

    def __init__(
        self,
        content: str = "",
        tool_call_chunks: list | None = None,
        tool_calls: list | None = None,
    ):
        self.content = content
        self.tool_call_chunks = tool_call_chunks or []
        self.tool_calls = tool_calls or []


class MockEndOutput:
    """模拟 on_chat_model_end 的 data.output（仅需 tool_calls 属性）。"""

    def __init__(self, tool_calls: list | None = None, content: str = ""):
        self.tool_calls = tool_calls
        self.content = content


class EventListAgent:
    """模拟 CompiledStategraph，按预设事件序列回放 astream_events。

    用法：构造时传入事件列表，astream_events 逐个 yield。
    """

    def __init__(self, events: list[dict]):
        self.events = events
        self.last_config = None

    async def astream_events(
        self, messages, config, version="v2"
    ) -> AsyncIterator[dict]:
        self.last_config = config
        for ev in self.events:
            yield ev


# ==========================================
# 事件 helper（构造 LangGraph astream_events v2 事件）
# ==========================================
def stream_ev(
    text: str,
    agent_name: str = "main_agent",
    tool_call_chunks: list | None = None,
) -> dict:
    """on_chat_model_stream 事件。"""
    chunk = MockChunk(content=text, tool_call_chunks=tool_call_chunks)
    return {
        "event": "on_chat_model_stream",
        "data": {"chunk": chunk},
        "metadata": {"lc_agent_name": agent_name},
    }


def end_ev(
    tool_calls: list | None = None,
    agent_name: str = "main_agent",
) -> dict:
    """on_chat_model_end 事件。tool_calls=None 表示最终回复。"""
    output = MockEndOutput(tool_calls=tool_calls)
    return {
        "event": "on_chat_model_end",
        "data": {"output": output},
        "metadata": {"lc_agent_name": agent_name},
    }


def tool_start_ev(name: str, run_id: str = "r1") -> dict:
    return {
        "event": "on_tool_start",
        "name": name,
        "run_id": run_id,
        "metadata": {"lc_agent_name": "main_agent"},
    }


def tool_end_ev(name: str, run_id: str = "r1") -> dict:
    return {
        "event": "on_tool_end",
        "name": name,
        "run_id": run_id,
        "metadata": {"lc_agent_name": "main_agent"},
    }


# ==========================================
# 公共 fixture
# ==========================================
def _mock_auth_ctx() -> AuthContext:
    return AuthContext(
        user_id=1,
        tenant_id=1,
        roles=["owner"],
        scopes=[
            "enterprise:read", "user:read", "role:read", "member:read",
            "defense:read", "defense:assess",
        ],
        jti="test-jti",
        exp=9999999999,
    )


def _install_agent(agent: EventListAgent) -> None:
    app.dependency_overrides[get_agent] = lambda: agent
    app.dependency_overrides[get_current_user] = _mock_auth_ctx


def _collect_sse(client_response) -> list[dict]:
    """从 TestClient 流式响应中解析出所有 SSE chunk（除 [DONE]）。"""
    chunks: list[dict] = []
    for line in client_response.iter_lines():
        if not line or not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if payload == "[DONE]":
            break
        try:
            chunks.append(json.loads(payload))
        except json.JSONDecodeError:
            continue
    return chunks


def _thinking_deltas(chunks: list[dict]) -> list[Any]:
    """提取所有 thinking delta 值（含 None / "" / 增量字符串）。"""
    out = []
    for c in chunks:
        choices = c.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if "thinking" in delta:
            out.append(delta["thinking"])
    return out


def _content_text(chunks: list[dict]) -> str:
    """拼接所有 delta.content 文本。"""
    parts = []
    for c in chunks:
        choices = c.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        text = delta.get("content")
        if text:
            parts.append(text)
    return "".join(parts)


def _stream_chat_request():
    """发起一个最小流式 chat 请求。"""
    with TestClient(app) as client:
        return client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
        )


# ==========================================
# 测试用例
# ==========================================
def test_thinking_streamed_for_tool_step(monkeypatch):
    """用例 1：on_chat_model_stream 输出 text + tool_calls → 推 thinking 增量；
    on_chat_model_end 标记 had_tool_call 不搬家；最终 step 推 null 搬家信号。
    """
    # mock _deferred_persist 防真落库
    captured: list[dict] = []

    async def fake_persist(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(chat_service, "_deferred_persist", fake_persist)
    # _track_bg_task 也 mock，防止 asyncio.create_task 真起
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        # step 1: 中间 step（含 tool_calls）→ thinking 推 "思考" 不搬家
        stream_ev("我要调用情报查询工具", tool_call_chunks=[{"id": "t1"}]),
        end_ev(tool_calls=[{"id": "t1", "name": "route_to_intel_query"}]),
        tool_start_ev("route_to_intel_query"),
        tool_end_ev("route_to_intel_query"),
        # step 2: 最终回复（无 tool_calls）→ thinking 搬到 content
        stream_ev("最终回复"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        assert resp.status_code == 200
        chunks = _collect_sse(resp)
        td = _thinking_deltas(chunks)

        # 中间 step 文本应作为 thinking 增量推送
        assert "我要调用情报查询工具" in td
        # 最终 step 应推送 None（搬家信号）
        assert None in td
        # assistant_text 仅含最终回复（中间 thinking 不污染持久化）
        assert captured, "_deferred_persist should be called"
        assert captured[0]["assistant_text"] == "最终回复"
        assert "我要调用情报查询工具" not in captured[0]["assistant_text"]
    finally:
        app.dependency_overrides.clear()


def test_content_migrated_for_final_step(monkeypatch):
    """用例 2：单 step 纯 text → 推 null 搬家信号 + accumulated 含该文本。"""
    captured: list[dict] = []

    async def fake_persist(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(chat_service, "_deferred_persist", fake_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        stream_ev("最终回复"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        td = _thinking_deltas(chunks)
        # 推送过搬家信号
        assert None in td
        # 持久化收录最终文本
        assert captured[0]["assistant_text"] == "最终回复"
    finally:
        app.dependency_overrides.clear()


def test_thinking_cleared_on_tool_start(monkeypatch):
    """用例 3：on_tool_start 时推 thinking=""（清零信号）。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        stream_ev("思考", tool_call_chunks=[{"id": "t1"}]),
        end_ev(tool_calls=[{"id": "t1"}]),
        tool_start_ev("route_to_xxx"),
        tool_end_ev("route_to_xxx"),
        stream_ev("最终"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        td = _thinking_deltas(chunks)
        # 清零信号 "" 应在序列中（on_tool_start 时推送）
        assert "" in td
    finally:
        app.dependency_overrides.clear()


def test_no_thinking_when_chunk_has_no_content(monkeypatch):
    """用例 4：chunk.content 空 → 不推 thinking delta（防心跳噪音）。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        stream_ev(text=""),  # 空 content
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        td = _thinking_deltas(chunks)
        # 空 content 不应触发任何 thinking delta
        assert td == []
    finally:
        app.dependency_overrides.clear()


def test_thinking_truncated_at_hard_limit(monkeypatch):
    """用例 5：thinking 超 8192 字符 → 截断（防 prompt injection 复读）。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    # 一个超长 chunk（10000 字符）
    long_text = "a" * 10000
    agent = EventListAgent([
        stream_ev(long_text),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        # thinking 增量总字符数不应超 8192
        thinking_total = sum(
            len(t) for t in _thinking_deltas(chunks) if isinstance(t, str)
        )
        assert thinking_total <= 8192
    finally:
        app.dependency_overrides.clear()


def test_inner_agent_thinking_ignored(monkeypatch):
    """用例 6：metadata.lc_agent_name != 'main_agent' → 不推 thinking。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        # inner agent 的 thinking（应被 is_main 过滤）
        stream_ev("inner thinking", agent_name="intel_query_agent"),
        end_ev(tool_calls=None, agent_name="intel_query_agent"),
        # main agent 的最终回复
        stream_ev("main final", agent_name="main_agent"),
        end_ev(tool_calls=None, agent_name="main_agent"),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        td = _thinking_deltas(chunks)
        # inner thinking 不应在序列中
        assert "inner thinking" not in td
        # main final 应被推为 thinking 增量（最终 step 也会搬家）
        assert "main final" in td
    finally:
        app.dependency_overrides.clear()


def test_persist_uses_migrated_content_only(monkeypatch):
    """用例 7：multi-step 流后 _deferred_persist 的 assistant_text 只含最终 step。"""
    captured: list[dict] = []

    async def fake_persist(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(chat_service, "_deferred_persist", fake_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        stream_ev("中间思考1", tool_call_chunks=[{"id": "t1"}]),
        end_ev(tool_calls=[{"id": "t1"}]),
        tool_start_ev("route_to_a"),
        tool_end_ev("route_to_a"),
        stream_ev("中间思考2", tool_call_chunks=[{"id": "t2"}]),
        end_ev(tool_calls=[{"id": "t2"}]),
        tool_start_ev("route_to_b"),
        tool_end_ev("route_to_b"),
        stream_ev("最终回复"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        _collect_sse(resp)  # 消费完流
        assert captured, "_deferred_persist should be called"
        at = captured[0]["assistant_text"]
        assert at == "最终回复"
        assert "中间思考1" not in at
        assert "中间思考2" not in at
    finally:
        app.dependency_overrides.clear()


def test_feature_flag_disabled_falls_back_to_content(monkeypatch):
    """用例 8：CHAT_THINKING_STREAM_ENABLED=False → 中间文本进 content（旧行为）。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)
    # 关闭 feature flag
    from app.core.config import settings
    monkeypatch.setattr(settings, "chat_thinking_stream_enabled", False)

    agent = EventListAgent([
        stream_ev("中间思考", tool_call_chunks=[{"id": "t1"}]),
        end_ev(tool_calls=[{"id": "t1"}]),
        tool_start_ev("route_to_x"),
        tool_end_ev("route_to_x"),
        stream_ev("最终回复"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        # thinking 字段不应出现
        assert all(
            "thinking" not in (c.get("choices") or [{}])[0].get("delta", {})
            for c in chunks
        )
        # 中间文本应进 content（旧行为）
        content = _content_text(chunks)
        assert "中间思考" in content
        assert "最终回复" in content
    finally:
        app.dependency_overrides.clear()


# ==========================================
# helper
# ==========================================
async def _noop_persist(**kwargs):
    """空持久化函数，防真落库。"""
    pass
