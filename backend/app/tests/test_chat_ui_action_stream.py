"""测试 main agent 前端 UI 控制（ui_* 工具）的 SSE `delta.ui_action` 带外帧协议。

验证 stream_chat 在 astream_events 事件序列下：
- main agent 的 ui_* 工具成功（output 非 ⚠️ 开头）→ tool_status(end) 帧后追加
  ui_action 帧（open_panel 携带 view）
- ⚠️ 失败文案 → 不发 ui_action 帧（前端 UI 不动）
- on_tool_error → 不发帧
- 非 main_agent（inner agent）的 ui_* 调用 → 不发帧（is_main 过滤）
- 帧不污染 accumulated_parts（持久化 assistant_text 只含最终回复）

手法与 test_chat_thinking_stream.py 一致：TestClient + dependency_overrides，
完全隔离 Redis 与 LLM。
"""
import json
from typing import AsyncIterator

from fastapi.testclient import TestClient
from langchain_core.messages import ToolMessage

from app.api.v1.chat import get_agent
from app.auth.deps import AuthContext, get_current_user
from app.chat import service as chat_service
from app.main import app


# ==========================================
# Mock 对象（与 test_chat_thinking_stream 同构）
# ==========================================
class MockChunk:
    def __init__(self, content: str = "", tool_call_chunks: list | None = None):
        self.content = content
        self.tool_call_chunks = tool_call_chunks or []
        self.tool_calls = []


class MockEndOutput:
    def __init__(self, tool_calls: list | None = None):
        self.tool_calls = tool_calls


class EventListAgent:
    def __init__(self, events: list[dict]):
        self.events = events
        self.last_config = None

    async def astream_events(
        self, messages, config, version="v2"
    ) -> AsyncIterator[dict]:
        self.last_config = config
        for ev in self.events:
            yield ev


def stream_ev(text: str, agent_name: str = "main_agent", with_call: bool = False) -> dict:
    return {
        "event": "on_chat_model_stream",
        "data": {"chunk": MockChunk(
            content=text,
            tool_call_chunks=[{"id": "t1"}] if with_call else None,
        )},
        "metadata": {"lc_agent_name": agent_name},
    }


def end_ev(tool_calls: list | None = None, agent_name: str = "main_agent") -> dict:
    return {
        "event": "on_chat_model_end",
        "data": {"output": MockEndOutput(tool_calls=tool_calls)},
        "metadata": {"lc_agent_name": agent_name},
    }


def ui_tool_start(name: str, run_id: str = "u1", args: dict | None = None,
                  agent_name: str = "main_agent") -> dict:
    return {
        "event": "on_tool_start",
        "name": name,
        "run_id": run_id,
        "data": {"input": args or {}},
        "metadata": {"lc_agent_name": agent_name},
    }


def ui_tool_end(name: str, output: str, run_id: str = "u1",
                agent_name: str = "main_agent") -> dict:
    """on_tool_end 事件。output 包成 ToolMessage——真实 agent graph（LangGraph
    ToolNode）里 data.output 就是 ToolMessage（工具文本在 .content），不是裸 str；
    曾因 mock 成裸 str 导致 service 的 isinstance(str) 判断通过、真机全挂。"""
    return {
        "event": "on_tool_end",
        "name": name,
        "run_id": run_id,
        "data": {"output": ToolMessage(content=output, name=name, tool_call_id="call_1")},
        "metadata": {"lc_agent_name": agent_name},
    }


def ui_tool_error(name: str, run_id: str = "u1") -> dict:
    return {
        "event": "on_tool_error",
        "name": name,
        "run_id": run_id,
        "data": {"error": RuntimeError("boom")},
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
        scopes=["enterprise:read", "user:read", "role:read", "member:read",
                "defense:read", "defense:assess"],
        jti="test-jti",
        exp=9999999999,
    )


def _install_agent(agent: EventListAgent) -> None:
    app.dependency_overrides[get_agent] = lambda: agent
    app.dependency_overrides[get_current_user] = _mock_auth_ctx


def _collect_sse(client_response) -> list[dict]:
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


def _ui_actions(chunks: list[dict]) -> list[dict]:
    out = []
    for c in chunks:
        choices = c.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if "ui_action" in delta:
            out.append(delta["ui_action"])
    return out


def _stream_chat_request():
    with TestClient(app) as client:
        return client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "打开用户空间"}],
                "stream": True,
            },
        )


def _noop_persist(**kwargs):
    async def _inner(**kw):
        pass
    return _inner()


# ==========================================
# 测试用例
# ==========================================
def test_ui_action_frame_on_success(monkeypatch):
    """main agent ui_open_panel 成功 → tool_status(end) 后追加 ui_action 帧。"""
    captured: list[dict] = []

    async def fake_persist(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(chat_service, "_deferred_persist", fake_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        stream_ev("好的，为您打开用户空间。", with_call=True),
        end_ev(tool_calls=[{"id": "t1", "name": "ui_open_panel"}]),
        ui_tool_start("ui_open_panel", args={"view": "workspace"}),
        ui_tool_end("ui_open_panel", output="✅ 已打开：用户空间"),
        stream_ev("已打开用户空间。"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        assert resp.status_code == 200
        chunks = _collect_sse(resp)
        actions = _ui_actions(chunks)
        assert actions == [{"action": "open_panel", "view": "workspace"}]
        # 帧不污染持久化正文
        assert captured[0]["assistant_text"] == "已打开用户空间。"
    finally:
        app.dependency_overrides.clear()


def test_no_frame_when_tool_returns_warning(monkeypatch):
    """工具返回 ⚠️ 失败文案 → 不发 ui_action 帧（前端 UI 不动）。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        ui_tool_start("ui_open_panel", args={"view": "bad"}),
        ui_tool_end("ui_open_panel", output="⚠️ 未知面板：bad"),
        stream_ev("该面板不存在。"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        assert _ui_actions(chunks) == []
    finally:
        app.dependency_overrides.clear()


def test_no_frame_on_tool_error(monkeypatch):
    """on_tool_error（工具异常路径）→ 不发帧。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        ui_tool_start("ui_toggle_maximize"),
        ui_tool_error("ui_toggle_maximize"),
        stream_ev("操作失败。"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        assert _ui_actions(chunks) == []
    finally:
        app.dependency_overrides.clear()


def test_no_frame_for_inner_agent_ui_tool(monkeypatch):
    """非 main_agent 的 ui_* 调用 → is_main 过滤，不发帧。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        ui_tool_start("ui_open_panel", args={"view": "settings"},
                      agent_name="intel_query_agent"),
        ui_tool_end("ui_open_panel", output="✅ 已打开：设置",
                    agent_name="intel_query_agent"),
        stream_ev("最终回复"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        assert _ui_actions(chunks) == []
    finally:
        app.dependency_overrides.clear()


def test_no_arg_ui_action_payload(monkeypatch):
    """无参 ui_* 工具成功 → 帧 action 去前缀、无 view 字段。"""
    monkeypatch.setattr(chat_service, "_deferred_persist", _noop_persist)
    monkeypatch.setattr(chat_service, "_track_bg_task", lambda t: None)

    agent = EventListAgent([
        ui_tool_start("ui_minimize_panel", run_id="m1"),
        ui_tool_end("ui_minimize_panel", output="✅ 面板已最小化", run_id="m1"),
        ui_tool_start("ui_toggle_sidebar", run_id="m2"),
        ui_tool_end("ui_toggle_sidebar", output="✅ 已切换侧边栏展开/折叠", run_id="m2"),
        stream_ev("已完成。"),
        end_ev(tool_calls=None),
    ])
    _install_agent(agent)

    try:
        resp = _stream_chat_request()
        chunks = _collect_sse(resp)
        actions = _ui_actions(chunks)
        assert {"action": "minimize_panel"} in actions
        assert {"action": "toggle_sidebar"} in actions
        assert len(actions) == 2
    finally:
        app.dependency_overrides.clear()
