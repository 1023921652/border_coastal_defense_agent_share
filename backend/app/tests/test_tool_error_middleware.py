"""ToolErrorMiddleware 测试：单测降级/穿透矩阵 + 真 agent 集成 + 装配守护。

三类场景：
- A 单测：直调 wrap_tool_call / awrap_tool_call 钩子（真 ToolCallRequest dataclass，
  无 graph），范式对齐 test_user_preferences.py 的假 request + captured 模式
- B 集成：真 create_agent + SeqChatModel 假模型（照抄 test_chat_stream_v3.py）+
  必炸 @tool，验证 agent 循环继续、LLM 真实收到错误 ToolMessage
- C 装配守护：main + 5 个 LLM subagent 的 middleware 列表第一位是 ToolErrorMiddleware
  （范式照抄 test_checkpointer.py：reset 单例包夹 + patch 模块级 create_agent 捕 kwargs）

注意：app logger propagate=False，caplog 拿不到 → 全部走行为断言。
无网络 / 无 Redis / 无 MySQL。
"""
from __future__ import annotations

import asyncio
import dataclasses
import importlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.errors import GraphBubbleUp, GraphInterrupt
from langgraph.prebuilt.tool_node import ToolInvocationError
from langgraph.types import Command
from pydantic import ValidationError

from app.agent.middleware import (
    ContextEditingMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.middleware.tool_error import ToolErrorContext, _default_on_error
from app.agent.tool._shared.exceptions import TenantContextMissingError


# ==========================================
# 公共设施
# ==========================================
def make_request(
    name: str = "boom",
    args: dict | None = None,
    call_id: str = "tc1",
) -> ToolCallRequest:
    """构造真 ToolCallRequest（中间件只读 tool_call/tool 字段，runtime=None 无碍）。"""
    return ToolCallRequest(
        tool_call={
            "name": name,
            "args": dict(args or {"x": 1}),
            "id": call_id,
            "type": "tool_call",
        },
        tool=None,
        state={},
        runtime=None,
    )


def make_invocation_error() -> ToolInvocationError:
    """构造参数校验错（ToolNode 实际形态：pydantic ValidationError 包装）。"""
    ve = ValidationError.from_exception_data(
        "boom_args",
        [{"type": "missing", "loc": ("x",), "msg": "Field required", "input": {}}],
    )
    return ToolInvocationError("boom", ve, {})


async def boom_handler(request: ToolCallRequest) -> ToolMessage:
    raise RuntimeError("boom")


# ==========================================
# A. 单测：直调钩子
# ==========================================
async def test_async_success_passthrough():
    """handler 正常 → 原对象透传，on_error 不被调。"""
    called = []

    def on_error(ctx):
        called.append(ctx)
        return "should not happen"

    mw = ToolErrorMiddleware(on_error=on_error)
    expected = ToolMessage(content="ok", tool_call_id="tc1")

    async def handler(request):
        return expected

    result = await mw.awrap_tool_call(make_request(), handler)
    assert result is expected
    assert called == []


def test_sync_success_passthrough():
    mw = ToolErrorMiddleware()
    expected = ToolMessage(content="ok", tool_call_id="tc1")

    def handler(request):
        return expected

    result = mw.wrap_tool_call(make_request(), handler)
    assert result is expected


async def test_async_error_returns_status_error_message():
    """工具抛 RuntimeError → on_error 文案包成 ToolMessage(status="error")。"""

    def on_error(ctx: ToolErrorContext) -> str:
        return "custom msg"

    mw = ToolErrorMiddleware(on_error=on_error)
    result = await mw.awrap_tool_call(make_request(), boom_handler)

    assert isinstance(result, ToolMessage)
    assert result.content == "custom msg"
    assert result.status == "error"
    assert result.name == "boom"
    assert result.tool_call_id == "tc1"


async def test_on_error_receives_full_context():
    """on_error 收到完整 ToolErrorContext：原异常对象 / 类型名 / args 拷贝 / frozen。"""
    captured: dict = {}

    def on_error(ctx: ToolErrorContext) -> str:
        captured["ctx"] = ctx
        return "handled"

    mw = ToolErrorMiddleware(on_error=on_error)
    request = make_request(args={"a": 1, "b": {"nested": True}})
    await mw.awrap_tool_call(request, boom_handler)

    ctx: ToolErrorContext = captured["ctx"]
    assert ctx.tool_name == "boom"
    assert ctx.tool_call_id == "tc1"
    assert isinstance(ctx.error, RuntimeError)
    assert ctx.error_type == "RuntimeError"
    # args 是浅拷贝：非同一对象，内容相等（回调改写不污染原 tool_call）
    assert ctx.tool_args == {"a": 1, "b": {"nested": True}}
    assert ctx.tool_args is not request.tool_call["args"]
    # frozen dataclass：回调不可篡改
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.tool_name = "hacked"


async def test_async_callback_supported():
    """on_error 为 async 函数 → isawaitable 分支兼容。"""

    async def on_error(ctx: ToolErrorContext) -> str:
        await asyncio.sleep(0)
        return "async msg"

    mw = ToolErrorMiddleware(on_error=on_error)
    result = await mw.awrap_tool_call(make_request(), boom_handler)
    assert isinstance(result, ToolMessage)
    assert result.content == "async msg"


async def test_on_error_crash_degrades_to_default():
    """on_error 自身抛异常 → 降级默认 ⚠️ 文案，绝不外泄打断主流程。"""

    def bad_on_error(ctx: ToolErrorContext) -> str:
        raise ValueError("callback boom")

    mw = ToolErrorMiddleware(on_error=bad_on_error)
    result = await mw.awrap_tool_call(make_request(), boom_handler)

    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert "⚠️ 工具 boom" in result.content
    assert "callback boom" not in result.content  # 回调异常细节不进 LLM 上下文


async def test_default_callback_when_on_error_none():
    """on_error=None → 内置默认文案：含工具名 + 异常类型 + 截断。"""
    mw = ToolErrorMiddleware()
    result = await mw.awrap_tool_call(make_request(), boom_handler)

    assert "⚠️ 工具 boom" in result.content
    assert "RuntimeError" in result.content
    assert "boom" in result.content


def test_default_on_error_truncates_long_message():
    """超长 str(error) 截断到 200 字符（防灌爆 LLM 上下文）。"""
    long_err = RuntimeError("E" * 1000)
    ctx = ToolErrorContext(
        tool_name="boom", tool_args={}, tool_call_id="tc1", error=long_err
    )
    msg = _default_on_error(ctx)
    # 200 截断 + 固定文案壳，总量受控
    assert "E" * 200 in msg
    assert "E" * 201 not in msg
    assert len(msg) < 400


async def test_tenant_context_missing_reraises_by_default():
    """铁律守护：TenantContextMissingError 默认穿透（走 500），on_error 不被调。"""
    called = []

    def on_error(ctx):
        called.append(ctx)
        return "should not happen"

    mw = ToolErrorMiddleware(on_error=on_error)

    async def handler(request):
        raise TenantContextMissingError("tenant ctx missing")

    with pytest.raises(TenantContextMissingError):
        await mw.awrap_tool_call(make_request(), handler)
    assert called == []


async def test_custom_reraise_pierces():
    """自定义 reraise（单类归一路径）穿透；同实例下其它异常仍降级。"""
    mw = ToolErrorMiddleware(reraise=ValueError)

    async def val_handler(request):
        raise ValueError("bad value")

    with pytest.raises(ValueError):
        await mw.awrap_tool_call(make_request(), val_handler)

    # RuntimeError 不在自定义白名单 → 正常降级
    result = await mw.awrap_tool_call(make_request(), boom_handler)
    assert isinstance(result, ToolMessage)
    assert result.status == "error"


async def test_tool_invocation_error_reraises_by_default():
    """参数校验错默认穿透：保留 langgraph 内置「Error: ... Please fix」自纠错 UX。"""

    async def handler(request):
        raise make_invocation_error()

    mw = ToolErrorMiddleware()
    with pytest.raises(ToolInvocationError):
        await mw.awrap_tool_call(make_request(), handler)


async def test_graph_bubble_up_passes_through():
    """GraphInterrupt（GraphBubbleUp 子类）恒穿透，即使不在 reraise 元组。

    GraphBubbleUp 继承 Exception，except Exception 会捕获它——若中间件忘了
    前置放行，interrupt（人机协同）协议会被吞成 ToolMessage，此测试守护回归。
    """
    mw = ToolErrorMiddleware(reraise=())  # 空白名单也必须放行

    async def handler(request):
        raise GraphInterrupt({"resume": "later"})

    with pytest.raises(GraphBubbleUp):
        await mw.awrap_tool_call(make_request(), handler)


async def test_cancelled_error_passes_through():
    """asyncio.CancelledError（BaseException）天然穿透：客户端断开不许拦。"""
    mw = ToolErrorMiddleware()

    async def handler(request):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await mw.awrap_tool_call(make_request(), handler)


def test_sync_hook_with_async_callback_falls_back():
    """sync 钩子 + async 回调 → 无法安全求值，降级默认文案（coroutine 已 close）。"""

    async def async_on_error(ctx: ToolErrorContext) -> str:
        return "never"

    mw = ToolErrorMiddleware(on_error=async_on_error)
    result = mw.wrap_tool_call(make_request(), lambda r: (_ for _ in ()).throw(RuntimeError("boom")))

    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert "⚠️ 工具 boom" in result.content


async def test_command_result_passthrough():
    """handler 返回 Command（非 ToolMessage）→ 原对象透传不包装。"""
    mw = ToolErrorMiddleware()
    expected = Command(update={"messages": []})

    async def handler(request):
        return expected

    result = await mw.awrap_tool_call(make_request(), handler)
    assert result is expected


# ==========================================
# B. 集成：真 create_agent + 假模型
# ==========================================
class SeqChatModel(BaseChatModel):
    """按序吐预置 AIMessage 的假模型（bind_tools 返 self）。"""

    responses: list = []
    _i: int = 0

    @property
    def _llm_type(self) -> str:
        return "seq-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        idx = min(self._i, len(self.responses) - 1)
        msg = self.responses[idx]
        self._i += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])


@tool
def boom(text: str) -> str:
    """必炸工具。"""
    raise RuntimeError("boom")


@tool
def tenant_boom(text: str) -> str:
    """抛 tenant 上下文缺失的工具。"""
    raise TenantContextMissingError("tenant ctx missing")


async def test_agent_continues_after_tool_error():
    """核心价值：工具炸 → 错误 ToolMessage 喂回 LLM → agent 循环继续正常收尾。"""
    captured: dict = {}

    def on_error(ctx: ToolErrorContext) -> str:
        captured["ctx"] = ctx
        return "custom degraded msg"

    model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "boom", "args": {"text": "hi"}, "id": "bt1"},
        ]),
        AIMessage(content="final answer"),
    ])
    agent = create_agent(
        model=model,
        tools=[boom],
        middleware=[ToolErrorMiddleware(on_error=on_error)],
    )

    result = await agent.ainvoke({"messages": [HumanMessage(content="hi")]})
    msgs = result["messages"]

    # 最终回答正常产出
    assert msgs[-1].content == "final answer"
    # 倒数第二条是错误 ToolMessage：LLM 第二轮真实收到降级文案
    err_msg = msgs[-2]
    assert isinstance(err_msg, ToolMessage)
    assert err_msg.status == "error"
    assert err_msg.name == "boom"
    assert err_msg.tool_call_id == "bt1"
    assert err_msg.content == "custom degraded msg"
    # on_error 拿到真实工具名
    assert captured["ctx"].tool_name == "boom"


async def test_default_message_in_real_agent():
    """on_error=None（生产装配形态）→ 默认 ⚠️ 文案端到端。"""
    model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "boom", "args": {"text": "x"}, "id": "bt2"},
        ]),
        AIMessage(content="recovered"),
    ])
    agent = create_agent(
        model=model,
        tools=[boom],
        middleware=[ToolErrorMiddleware()],
    )

    result = await agent.ainvoke({"messages": [HumanMessage(content="hi")]})
    err_msg = result["messages"][-2]
    assert isinstance(err_msg, ToolMessage)
    assert err_msg.status == "error"
    assert "⚠️ 工具 boom" in err_msg.content
    assert result["messages"][-1].content == "recovered"


async def test_tenant_missing_interrupts_graph_end_to_end():
    """铁律穿透端到端：TenantContextMissingError 从 ainvoke 冒出，graph 真被打断。"""
    model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "tenant_boom", "args": {"text": "x"}, "id": "tt1"},
        ]),
        AIMessage(content="never reached"),
    ])
    agent = create_agent(
        model=model,
        tools=[tenant_boom],
        middleware=[ToolErrorMiddleware()],
    )

    with pytest.raises(TenantContextMissingError):
        await agent.ainvoke({"messages": [HumanMessage(content="hi")]})


# ==========================================
# C. 装配守护：main + 5 个 LLM subagent
# ==========================================
async def test_main_agent_mounts_tool_error_outermost(monkeypatch):
    """main agent：完整 7 元素类型序（顺序敏感，first=outermost）。

    [ToolError, ModelCallLimit, Orphan, PreferenceInjection,
     PreferenceSummarization, ContextEditing, ModelRetry]
    """
    import app.agent.main as main_mod

    monkeypatch.setattr(
        main_mod, "get_main_checkpointer", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(main_mod, "get_preference_store", MagicMock())

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    with patch.object(main_mod, "create_agent", side_effect=fake_create):
        await main_mod.set_agent(mcp_tools=[])

    mw = captured["middleware"]
    assert isinstance(mw[0], ToolErrorMiddleware)
    assert isinstance(mw[1], ModelCallLimitMiddleware)
    assert isinstance(mw[2], OrphanToolCallSanitizerMiddleware)
    assert type(mw[3]).__name__ == "PreferenceInjectionMiddleware"
    assert type(mw[4]).__name__ == "PreferenceSummarizationMiddleware"
    assert isinstance(mw[5], ContextEditingMiddleware)
    assert isinstance(mw[6], ModelRetryMiddleware)
    assert captured["name"] == "main_agent"


_SUBAGENTS = [
    ("app.agent.subagent.intel_query.agent", "get_intel_agent", "reset_intel_agent"),
    ("app.agent.subagent.rag_search.agent", "get_rag_agent", "reset_rag_agent"),
    ("app.agent.subagent.weather.agent", "get_weather_agent", "reset_weather_agent"),
    ("app.agent.subagent.situation.agent", "get_situation_agent", "reset_situation_agent"),
    (
        "app.agent.subagent.emergency_response.agent",
        "get_emergency_agent",
        "reset_emergency_agent",
    ),
]


@pytest.mark.parametrize("modpath,getter_name,reset_name", _SUBAGENTS)
async def test_subagents_mount_tool_error_outermost(
    monkeypatch, modpath, getter_name, reset_name
):
    """5 个 LLM subagent：middleware == [ToolError, ModelCallLimit, Orphan,
    ModelRetry]（类型 + 顺序，len==4）。"""
    mod = importlib.import_module(modpath)
    reset = getattr(mod, reset_name)
    getter = getattr(mod, getter_name)

    reset()
    monkeypatch.setattr(
        "app.agent.checkpointer.settings.subagent_checkpointer_enabled", False
    )

    captured: dict = {}

    def fake_create(**kw):
        captured.update(kw)
        return MagicMock()

    try:
        with patch.object(mod, "create_agent", side_effect=fake_create):
            await getter()
    finally:
        reset()

    mw = captured["middleware"]
    assert len(mw) == 4
    assert isinstance(mw[0], ToolErrorMiddleware)
    assert isinstance(mw[1], ModelCallLimitMiddleware)
    assert isinstance(mw[2], OrphanToolCallSanitizerMiddleware)
    assert isinstance(mw[3], ModelRetryMiddleware)
