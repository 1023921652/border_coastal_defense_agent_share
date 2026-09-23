"""ModelRetryMiddleware / ModelCallLimitMiddleware 测试：薄封装默认值 + 真 agent 集成。

三类场景：
- A 单测：薄封装默认值固化（防 langchain 升级漂移 + 防项目内默认值被误改）
- B 集成：真 create_agent + ScriptedModel 假模型（bind_tools 返 self，范式照抄
  test_tool_error_middleware.py::SeqChatModel）——瞬时失败自愈 / 耗尽冒泡 /
  非 provider 异常不重试 / run_limit 超限正常 END / 计数每 run 归零
- C 装配守护：见 test_tool_error_middleware.py C 类（完整 6/4 元素类型序断言）

注意：重试测试统一传 initial_delay=0.0 免退避等待（官方退避 1s/2s/4s）。
无网络 / 无 Redis / 无 MySQL。
"""
from __future__ import annotations

import httpx
import openai
import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.middleware import ModelCallLimitMiddleware, ModelRetryMiddleware


def make_api_error(msg: str = "provider boom") -> openai.APIError:
    """构造真 openai.APIError（openai 2.x 需 request 位置参数）。"""
    return openai.APIError(msg, httpx.Request("POST", "http://t"), body=None)


# ==========================================
# A. 薄封装默认值固化
# ==========================================
def test_retry_defaults():
    """默认值固化：max_retries=3 / on_failure="error" / retry_on 只含 openai.APIError。"""
    mw = ModelRetryMiddleware()
    assert mw.max_retries == 3
    assert mw.on_failure == "error"
    assert tuple(mw.retry_on) == (openai.APIError,)


def test_call_limit_defaults():
    """默认值固化：run_limit=50 / exit_behavior="end" / thread_limit 不启用。"""
    mw = ModelCallLimitMiddleware()
    assert mw.run_limit == 50
    assert mw.exit_behavior == "end"
    assert mw.thread_limit is None


def test_retry_kwargs_override_passthrough():
    """kwargs 透传：max_retries 与退避参数可覆盖（测试用 initial_delay=0 加速）。"""
    mw = ModelRetryMiddleware(max_retries=5, initial_delay=0.0)
    assert mw.max_retries == 5
    assert mw.initial_delay == 0.0


def test_call_limit_kwargs_override_passthrough():
    mw = ModelCallLimitMiddleware(run_limit=10, thread_limit=3)
    assert mw.run_limit == 10
    assert mw.thread_limit == 3


# ==========================================
# B. 集成：真 create_agent + 脚本化假模型
# ==========================================
class ScriptedModel(BaseChatModel):
    """脚本化假模型（bind_tools 返 self）。

    - error 设定时先抛 fails_remaining 次该异常（模拟 provider 瞬时故障）
    - 之后按 responses 逐条回复，耗尽重复最后一条（模拟无限 tool_call 循环）
    - _calls 计总调用次数（含失败）——重试次数断言依据
    """

    responses: list = []
    error: object = None
    fails_remaining: int = 0
    _calls: int = 0
    _ok_calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self._calls += 1
        if self.error is not None and self.fails_remaining > 0:
            self.fails_remaining -= 1
            raise self.error
        # model_copy 深意：复用同一 AIMessage 对象时 add_messages 会按 id 视为
        # 「更新旧消息」而非追加（跨 run 检查点回放场景）；拷贝（id=None）每次追加新条
        msg = self.responses[min(self._ok_calls, len(self.responses) - 1)].model_copy()
        self._ok_calls += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])


@tool
def ping(x: str) -> str:
    """回声工具（供无限 tool_call 循环）。"""
    return "pong"


async def test_transient_provider_error_self_heals():
    """第 1 次调用抛 APIError → 静默重试 → 第 2 次成功，正常回答。"""
    model = ScriptedModel(
        responses=[AIMessage(content="healed answer")],
        error=make_api_error("transient"),
        fails_remaining=1,
    )
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ModelRetryMiddleware(initial_delay=0.0)],
    )

    result = await agent.ainvoke({"messages": [HumanMessage(content="hi")]})
    assert result["messages"][-1].content == "healed answer"
    assert model._calls == 2  # 首调失败 + 重试成功


async def test_exhausted_retries_bubble_up():
    """重试耗尽（max_retries=1）→ APIError 从 ainvoke 冒泡（on_failure="error"）。"""
    model = ScriptedModel(
        responses=[AIMessage(content="never reached")],
        error=make_api_error("permanent"),
        fails_remaining=100,
    )
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ModelRetryMiddleware(max_retries=1, initial_delay=0.0)],
    )

    with pytest.raises(openai.APIError):
        await agent.ainvoke({"messages": [HumanMessage(content="hi")]})
    assert model._calls == 2  # 首调 + 重试 1 次，之后冒泡


async def test_non_provider_error_not_retried():
    """ValueError（业务 bug）不在 retry_on → 立即冒泡，model 只调 1 次不浪费退避。"""
    model = ScriptedModel(
        responses=[AIMessage(content="never reached")],
        error=ValueError("biz bug"),
        fails_remaining=100,
    )
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ModelRetryMiddleware(initial_delay=0.0)],
    )

    with pytest.raises(ValueError):
        await agent.ainvoke({"messages": [HumanMessage(content="hi")]})
    assert model._calls == 1


async def test_run_limit_exceeded_ends_normally():
    """无限 tool_call 循环 + run_limit=2 → 注入 limit 消息正常 END（非异常）。"""
    model = ScriptedModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "ping", "args": {"x": "a"}, "id": "p1"}],
            ),
        ],
    )
    agent = create_agent(
        model=model,
        tools=[ping],
        middleware=[ModelCallLimitMiddleware(run_limit=2)],
    )

    result = await agent.ainvoke({"messages": [HumanMessage(content="go")]})
    msgs = result["messages"]
    # "end" 收尾：正常 END 非异常，末条是注入的 limit AIMessage
    assert "Model call limits exceeded" in str(msgs[-1].content)
    assert model._calls == 2  # 第 3 次 model call 被 before_model 拦截


async def test_run_counter_resets_each_run():
    """run 计数（UntrackedValue）每 invoke 归零：同 thread 两次各自成功。"""
    model = ScriptedModel(responses=[AIMessage(content="ok")])
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ModelCallLimitMiddleware(run_limit=2)],
        checkpointer=InMemorySaver(),
    )
    cfg = {"configurable": {"thread_id": "t-reset"}}

    r1 = await agent.ainvoke({"messages": [HumanMessage(content="a")]}, cfg)
    r2 = await agent.ainvoke({"messages": [HumanMessage(content="b")]}, cfg)

    # 若计数不归零，第 2 个 run 的首调即达 run_limit=2 → 会被注入 limit 消息
    assert r1["messages"][-1].content == "ok"
    assert r2["messages"][-1].content == "ok"
    assert model._calls == 2
