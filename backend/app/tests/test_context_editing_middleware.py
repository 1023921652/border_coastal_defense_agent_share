"""ContextEditingMiddleware 测试：薄封装默认值 + 真 agent 集成（请求副本语义）。

三类场景：
- A 单测：薄封装默认值固化（trigger=20_000 / keep=3 / clear_tool_inputs=True）
- B 集成：真 create_agent + 捕获型假模型（记录每次喂入的 messages）——
  超阈值清除旧 tool 结果（保留最近 keep 个）/ 低于阈值原文直通
- C 请求副本语义：编辑不写回 checkpoint（aget_state 拿到原文）

范式照抄 test_model_guard_middlewares.py::ScriptedModel。无网络 / 无 Redis / 无 MySQL。
"""
from __future__ import annotations

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.middleware import ContextEditingMiddleware


# ==========================================
# A. 薄封装默认值固化
# ==========================================
def test_defaults():
    """默认值固化：单 ClearToolUsesEdit，trigger=20k / keep=3 / inputs 清空。"""
    mw = ContextEditingMiddleware()
    assert len(mw.edits) == 1
    edit = mw.edits[0]
    assert edit.trigger == 20_000
    assert edit.keep == 3
    assert edit.clear_tool_inputs is True
    assert edit.placeholder == "[cleared]"
    assert tuple(edit.exclude_tools) == ()


def test_kwargs_override():
    """kwargs 覆盖：测试用小 trigger 触发（不必重拼 edits 列表）。"""
    mw = ContextEditingMiddleware(trigger=10, keep=1)
    assert mw.edits[0].trigger == 10
    assert mw.edits[0].keep == 1


# ==========================================
# B/C. 集成：捕获型假模型 + 真 agent
# ==========================================
class CapturingModel(BaseChatModel):
    """假模型：记录每次喂入的 messages（编辑断言依据），恒回纯文本。"""

    received: list = []

    @property
    def _llm_type(self) -> str:
        return "capturing-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        # model_copy()：防同一消息对象被 add_messages 按 id 判定为更新旧条目
        self.received.append([m.model_copy() for m in messages])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="done"))])


def _tool_round(call_id: str, payload: str) -> list:
    """构造一组配对消息：AIMessage(tool_calls) + ToolMessage(结果)。"""
    return [
        AIMessage(
            content="",
            tool_calls=[
                {"name": "query", "args": {"q": payload}, "id": call_id, "type": "tool_call"}
            ],
        ),
        ToolMessage(content=f"result-{payload}", tool_call_id=call_id),
    ]


def _long_history() -> list:
    """3 组配对（多轮 tool 调用历史）+ 最新用户消息。"""
    return [
        msg
        for i in range(3)
        for msg in _tool_round(f"c{i}", f"payload-{i}" + "x" * 200)
    ] + [HumanMessage(content="总结一下")]


async def test_over_trigger_clears_old_tool_uses():
    """超阈值（trigger=10）：最旧 ToolMessage 内容换 placeholder、配对 args 清空，
    最近 keep=1 个 ToolMessage 原文保留。"""
    model = CapturingModel()
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ContextEditingMiddleware(trigger=10, keep=1)],
    )
    await agent.ainvoke({"messages": _long_history()})

    fed = model.received[-1]
    tool_msgs = [m for m in fed if isinstance(m, ToolMessage)]
    ai_msgs = [m for m in fed if isinstance(m, AIMessage) and m.tool_calls]

    assert len(tool_msgs) == 3
    # 最旧两个被清，最近一个保留
    assert tool_msgs[0].content == "[cleared]"
    assert tool_msgs[1].content == "[cleared]"
    assert tool_msgs[2].content == "result-payload-2" + "x" * 200
    # 配对 AIMessage 的 args 一并清空（clear_tool_inputs=True）
    assert ai_msgs[0].tool_calls[0]["args"] == {}
    assert ai_msgs[1].tool_calls[0]["args"] == {}
    # 最近一轮的 args 保留
    assert ai_msgs[2].tool_calls[0]["args"]["q"] == "payload-2" + "x" * 200


async def test_below_trigger_passthrough():
    """低于阈值（trigger=1M）：全部原文直通。"""
    model = CapturingModel()
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ContextEditingMiddleware(trigger=1_000_000)],
    )
    await agent.ainvoke({"messages": _long_history()})

    fed = model.received[-1]
    tool_msgs = [m for m in fed if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 3
    assert all(m.content.startswith("result-payload-") for m in tool_msgs)
    ai_msgs = [m for m in fed if isinstance(m, AIMessage) and m.tool_calls]
    assert ai_msgs[0].tool_calls[0]["args"]["q"].startswith("payload-0")


async def test_checkpoint_not_polluted():
    """请求副本语义：编辑只作用于喂给模型的副本，checkpoint 保留原文。"""
    model = CapturingModel()
    checkpointer = InMemorySaver()
    agent = create_agent(
        model=model,
        tools=[],
        middleware=[ContextEditingMiddleware(trigger=10, keep=1)],
        checkpointer=checkpointer,
    )
    config = {"configurable": {"thread_id": "t-edit"}}
    await agent.ainvoke({"messages": _long_history()}, config=config)

    state = await agent.aget_state(config)
    tool_msgs = [m for m in state.values["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 3
    # checkpoint 全部原文（持久化 / 偏好总结 / chat_history 均读原文）
    assert all(m.content.startswith("result-payload-") for m in tool_msgs)
