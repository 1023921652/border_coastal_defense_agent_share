"""v3 流式协议集成测试：真 create_agent + 假 chat model 直调 stream_chat。

守护 astream_events v2 → v3（Event Streaming typed projections）切换的核心行为：

- run.messages / run.tool_calls 天然只含主 agent（named subagent 的消息与
  内部工具被拦入 run.subagents，不混入顶层正文 / 工具徽章）
- 工具三态：start → end / error 三帧共享同一 run_id（= tool_call_id）
- SSE 对外契约不变：首 chunk 带 role、tool_status 在 delta 内且 content 为
  空串（voice TTS 天然跳过）、终止块 finish_reason=stop、[DONE] 末位
- 工具异常：start → error 帧 + [stream error] chunk + 仍正常 stop 收尾
- usage 计量（token 统计）不受 v3 影响（configure hook 层挂载，与 version 无关）
- 客户端 aclose 提前中断不挂死（producer 被取消，无残留 await）
- 真流式 tool_call chunk（后续 chunk 空串 name/id，langchain-openai 实测形态）
  经 V3StreamSanitizerMixin 净化后 v3 不死循环（langchain-core 1.4.8 v3 事件桥
  用 is not None 合并字段，空串会覆盖 sticky name → ToolNode 报 invalid tool
  → model 重试到 GraphRecursionError；v1 的 chunk `+` 合并跳过空串所以 v2 无恙）

无网络 / 无 Redis / 无 MySQL（_deferred_persist 被 no-op 掉）。
"""
import asyncio
import json

import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool

from app.agent.llm.stream_compat import (
    V3StreamSanitizerMixin,
    sanitize_stream_chunk,
)
from app.agent.llm.token_usage import aggregator as usage_aggregator
from app.auth.deps import AuthContext
from app.chat import service as chat_service
from app.chat.schemas import ChatCompletionRequest, ChatMessage
from app.chat.service import stream_chat
from app.core.config import settings


# ==========================================
# 假模型 / 公共工具
# ==========================================
class SeqChatModel(BaseChatModel):
    """按序吐预置 AIMessage 的假模型（bind_tools 返 self，支持 tool calling）。

    不实现 _stream → BaseChatModel.astream 走 _generate 回退：每次 LLM 调用
    的整条消息作为一个 delta 吐出（空 content 的 tool_call 步不产 delta，
    与 v2 空文本跳过口径一致）。usage_metadata 随消息携带，供计量断言。
    """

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


def _ctx() -> AuthContext:
    return AuthContext(
        user_id=1,
        tenant_id=1,
        roles=["owner"],
        scopes=["enterprise:read"],
        jti="jti-v3",
        exp=9999999999,
    )


def _req() -> ChatCompletionRequest:
    return ChatCompletionRequest(
        model="seq-fake",
        messages=[ChatMessage(role="user", content="hi")],
        stream=True,
    )


@pytest.fixture
def no_persist(monkeypatch):
    """no-op 掉 fire-and-forget 持久化（避免触碰 MySQL / 文件 / Redis）。"""

    async def _noop(**kwargs):
        return None

    monkeypatch.setattr(chat_service, "_deferred_persist", _noop)


async def _consume(agent, thread_id: str = "v3-test") -> list[dict]:
    """消费完整 SSE 流，返回解析后的 chunk 列表（不含 [DONE] 标记）。"""
    raw: list[str] = []
    async for line in stream_chat(agent, None, _req(), thread_id, _ctx()):
        for piece in line.split("\n"):
            if piece.startswith("data: "):
                raw.append(piece[6:])
    assert raw[-1] == "[DONE]", "SSE 流必须以 [DONE] 收尾（voice 依赖末位语义）"
    return [json.loads(d) for d in raw[:-1]]


def _tool_frames(chunks: list[dict]) -> list[dict]:
    return [
        c["choices"][0]["delta"]["tool_status"]
        for c in chunks
        if c["choices"][0]["delta"].get("tool_status")
    ]


def _text(chunks: list[dict]) -> str:
    """拼接正文（排除 tool_status 帧；其 content 恒为空串）。"""
    return "".join(
        c["choices"][0]["delta"].get("content") or ""
        for c in chunks
        if not c["choices"][0]["delta"].get("tool_status")
    )


# ==========================================
# 场景 1：subagent 隔离（v3 最大红利，替代 is_main 过滤）
# ==========================================
async def test_subagent_isolation(no_persist):
    """inner agent（named subagent）的正文与内部工具都不得浮出主 agent 流。"""
    inner_model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "inner_lookup", "args": {"code": "A1"}, "id": "it1"},
        ]),
        AIMessage(content="inner done"),
    ])

    @tool
    def inner_lookup(code: str) -> str:
        """内层查询工具（其调用不应浮出到主 agent 流）。"""
        return f"inner-lookup-result:{code}"

    inner_agent = create_agent(
        model=inner_model, tools=[inner_lookup], name="inner_agent",
    )

    @tool
    async def call_inner(query: str) -> str:
        """模拟 route_to_* 模式：主 agent 工具内调内层 agent。"""
        result = await inner_agent.ainvoke(
            {"messages": [HumanMessage(content=query)]},
        )
        return result["messages"][-1].content

    main_model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "call_inner", "args": {"query": "hello"}, "id": "mt1"},
        ]),
        AIMessage(content="final answer"),
    ])
    agent = create_agent(model=main_model, tools=[call_inner])

    chunks = await _consume(agent)

    # 正文：只有主 agent 的 final answer，inner 的 "inner done" 不混入
    assert _text(chunks) == "final answer"

    # 工具徽章：只有 call_inner 的 start → end，无 inner_lookup 噪音
    frames = _tool_frames(chunks)
    assert [f["name"] for f in frames] == ["call_inner", "call_inner"]
    assert [f["state"] for f in frames] == ["start", "end"]
    # 三帧语义退化为两帧（start/end）共享同一 run_id（= tool_call_id）
    assert frames[0]["run_id"] == frames[1]["run_id"]
    assert frames[0]["run_id"]  # 非空

    # 首个 SSE chunk 带 role（无论它是 tool 帧还是正文帧，保持 v2 语义）
    assert chunks[0]["choices"][0]["delta"].get("role") == "assistant"


# ==========================================
# 场景 2：工具正常三态 + SSE 契约
# ==========================================
async def test_tool_normal_flow_and_sse_contract(no_persist):
    @tool
    def echo(text: str) -> str:
        """回声工具。"""
        return f"echo:{text}"

    main_model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "echo", "args": {"text": "hi"}, "id": "et1"},
        ]),
        AIMessage(content="the answer"),
    ])
    agent = create_agent(model=main_model, tools=[echo])

    chunks = await _consume(agent)

    # 正文完整
    assert _text(chunks) == "the answer"
    # 首 chunk 是 tool start 帧，带 role
    first_delta = chunks[0]["choices"][0]["delta"]
    assert first_delta["role"] == "assistant"
    assert first_delta["tool_status"]["state"] == "start"

    frames = _tool_frames(chunks)
    assert [f["state"] for f in frames] == ["start", "end"]
    assert frames[0]["run_id"] == frames[1]["run_id"]

    # voice 不变量：tool_status 帧的 delta.content 恒为空串（不进 TTS）
    for c in chunks:
        delta = c["choices"][0]["delta"]
        if delta.get("tool_status"):
            assert delta["content"] == ""

    # 工具 end 帧先于最终正文（graph 顺序：tool 完成 → 最终 LLM 应答）
    text_idx = [
        i for i, c in enumerate(chunks)
        if not c["choices"][0]["delta"].get("tool_status")
        and c["choices"][0]["delta"].get("content")
    ]
    end_idx = [i for i, c in enumerate(chunks)
               if (c["choices"][0]["delta"].get("tool_status") or {}).get("state") == "end"]
    assert end_idx[0] < text_idx[0]

    # 终止块 + [DONE]（_consume 已断言 [DONE] 末位）
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["choices"][0]["delta"] == {}
    # 所有 chunk 的 id 一致（OpenAI 流式协议）
    assert len({c["id"] for c in chunks}) == 1


# ==========================================
# 场景 3：纯文本（无工具）—— 空 tool_call 步不产正文帧
# ==========================================
async def test_plain_text_stream(no_persist):
    main_model = SeqChatModel(responses=[AIMessage(content="plain reply")])
    agent = create_agent(model=main_model, tools=[])

    chunks = await _consume(agent)
    assert _tool_frames(chunks) == []
    assert _text(chunks) == "plain reply"
    # 首 chunk：role + 正文
    assert chunks[0]["choices"][0]["delta"] == {
        "role": "assistant", "content": "plain reply",
    }
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


# ==========================================
# 场景 4：工具异常 → error 帧 + [stream error] + 正常收尾
# ==========================================
async def test_tool_error_path(no_persist):
    @tool
    def boom(text: str) -> str:
        """必炸工具。"""
        raise RuntimeError("boom")

    main_model = SeqChatModel(responses=[
        AIMessage(content="", tool_calls=[
            {"name": "boom", "args": {"text": "x"}, "id": "bt1"},
        ]),
        AIMessage(content="never reached"),
    ])
    agent = create_agent(model=main_model, tools=[boom])

    chunks = await _consume(agent)

    frames = _tool_frames(chunks)
    assert [f["state"] for f in frames] == ["start", "error"]
    assert frames[0]["run_id"] == frames[1]["run_id"]
    assert "boom" in frames[1]["detail"]

    # graph 异常从 pump 冒出 → SSE error chunk（OpenWebUI 渲染为 assistant 文本）
    assert "[stream error]" in _text(chunks)
    # 仍正常收尾：stop + [DONE]
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


# ==========================================
# 场景 5：usage 计量守护（token 统计不受 v3 影响）
# ==========================================
async def test_usage_metering_collected(no_persist, monkeypatch):
    """fake model 携带 usage_metadata → 流结束后 collector 收到记录。

    计量挂载在 callback manager 构建层（register_configure_hook + ContextVar），
    与 astream_events version 无关；本测试守护 v3 producer task 拷贝 context
    后 handler 仍然生效。
    """
    monkeypatch.setattr(settings, "token_usage_enabled", True)
    recorded: list[dict] = []

    async def _fake_arecord(*, user_id, tenant_id, usage):
        recorded.append({"user_id": user_id, "tenant_id": tenant_id, "usage": usage})

    monkeypatch.setattr(usage_aggregator, "arecord", _fake_arecord)

    # 真实 provider 会在 response_metadata 带 model_name——UsageMetadataCallbackHandler
    # 的记录条件是 usage_metadata and model_name 同时存在，假模型需补齐
    main_model = SeqChatModel(responses=[
        AIMessage(
            content="counted reply",
            usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
            response_metadata={"model_name": "seq-fake"},
        ),
    ])
    agent = create_agent(model=main_model, tools=[])

    chunks = await _consume(agent, thread_id="v3-usage-test")
    assert _text(chunks) == "counted reply"

    assert len(recorded) == 1
    rec = recorded[0]
    assert rec["user_id"] == 1 and rec["tenant_id"] == 1
    totals = [
        u["total_tokens"] for u in rec["usage"].values() if u.get("total_tokens")
    ]
    assert sum(totals) == 10


# ==========================================
# 场景 6：客户端 aclose 提前中断不挂死
# ==========================================
async def test_client_aclose_terminates_promptly(no_persist):
    main_model = SeqChatModel(responses=[AIMessage(content="a b c d")])
    agent = create_agent(model=main_model, tools=[])

    gen = stream_chat(agent, None, _req(), "v3-abort-test", _ctx())
    first_line = await asyncio.wait_for(gen.__anext__(), timeout=5)
    assert first_line.startswith("data: ")

    # aclose 触发 generator finally → producer.cancel()；若实现错误地在中断
    # 路径 await 未完成任务，此处会超时
    await asyncio.wait_for(gen.aclose(), timeout=5)

    with pytest.raises(StopAsyncIteration):
        await gen.__anext__()


# ==========================================
# 场景 7：真流式脏 chunk + shim 净化（生产回归：v3 tool_call 死循环）
# ==========================================
class DirtyStreamModel(BaseChatModel):
    """真流式形态假模型：tool_call 的后续 chunk 携带空串 name/id。

    langchain-openai 流式响应实测形态——首 chunk 带 name/id，后续 chunk
    的 name/id 字段值为 ''（不是缺失）。不净化时 v3 事件桥聚合出的
    tool_call name 为空 → ToolNode 报 invalid tool → 死循环。
    """

    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "dirty-stream-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            # tool_call 轮：脏形态三 chunk（首 chunk 带 name/id，后续全空串）
            yield ChatGenerationChunk(message=AIMessageChunk(
                content="",
                tool_call_chunks=[{
                    "name": "get_time", "args": "", "id": "dt1",
                    "index": 0, "type": "tool_call_chunk",
                }],
            ))
            yield ChatGenerationChunk(message=AIMessageChunk(
                content="",
                tool_call_chunks=[{
                    "name": "", "args": '{"tz":', "id": "",
                    "index": 0, "type": "tool_call_chunk",
                }],
            ))
            yield ChatGenerationChunk(message=AIMessageChunk(
                content="",
                tool_call_chunks=[{
                    "name": "", "args": '"bj"}', "id": "",
                    "index": 0, "type": "tool_call_chunk",
                }],
            ))
        else:
            yield ChatGenerationChunk(message=AIMessageChunk(content="streamed "))
            yield ChatGenerationChunk(message=AIMessageChunk(content="answer"))


class SanitizedStreamModel(V3StreamSanitizerMixin, DirtyStreamModel):
    """与生产 provider 同构：脏 _astream 之上叠净化 shim。"""


async def test_streaming_tool_call_dirty_chunks_survive_v3(no_persist):
    """空串 name/id 的流式 tool_call chunk 经净化后 v3 正常终止（2 次 model 调用）。"""
    @tool
    def get_time(tz: str) -> str:
        """查时间。"""
        return f"time-for:{tz}"

    model = SanitizedStreamModel()
    agent = create_agent(model=model, tools=[get_time])

    chunks = await _consume(agent, thread_id="v3-dirty-stream")

    # graph 未循环：model 恰好调用 2 次（tool_call 轮 + 最终应答轮）
    assert model.calls == 2
    # 工具真实执行（name 聚合正确，ToolNode 找到了工具）
    frames = _tool_frames(chunks)
    assert [f["state"] for f in frames] == ["start", "end"]
    assert frames[0]["name"] == "get_time"
    assert frames[0]["run_id"]  # tool_call_id 保留（三帧一致契约）
    # 正文完整
    assert _text(chunks) == "streamed answer"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_sanitize_stream_chunk_strips_empty_name_id():
    """单测：空串 name/id 被剔除（字段缺失在 v3 桥合并里是 sticky 的）。"""
    dirty = ChatGenerationChunk(message=AIMessageChunk(
        content="",
        tool_call_chunks=[{
            "name": "", "args": '{"a":1}', "id": "",
            "index": 0, "type": "tool_call_chunk",
        }],
    ))
    out = sanitize_stream_chunk(dirty)
    tcc = out.message.tool_call_chunks[0]
    assert "name" not in tcc
    assert "id" not in tcc
    assert tcc["args"] == '{"a":1}'

    # 首 chunk（name/id 非空）不动
    first = ChatGenerationChunk(message=AIMessageChunk(
        content="",
        tool_call_chunks=[{
            "name": "tool_a", "args": "", "id": "c1",
            "index": 0, "type": "tool_call_chunk",
        }],
    ))
    out_first = sanitize_stream_chunk(first)
    assert out_first.message.tool_call_chunks[0]["name"] == "tool_a"

    # 无 tool_call_chunk / 无空串字段的 chunk 原样返回（热路径零拷贝）
    plain = ChatGenerationChunk(message=AIMessageChunk(content="hi"))
    assert sanitize_stream_chunk(plain) is plain


def test_all_providers_carry_sanitizer():
    """provider 实例（含 deepseek/bigmodel/token_plan 后台非流式单例）必须挂 V3StreamSanitizerMixin（防重构丢失）。"""
    from app.agent.llm.bigmodel import bigmodel_bg_llm, bigmodel_llm
    from app.agent.llm.dashscope import dashscope_llm
    from app.agent.llm.deepseek import deepseek_bg_llm, deepseek_llm
    from app.agent.llm.token_plan import token_plan_bg_llm, token_plan_llm

    for llm in (
        dashscope_llm,
        deepseek_llm,
        deepseek_bg_llm,
        bigmodel_llm,
        bigmodel_bg_llm,
        token_plan_llm,
        token_plan_bg_llm,
    ):
        assert isinstance(llm, V3StreamSanitizerMixin), type(llm).__mro__
