"""海防智能体（maritime/agent.py，咨询单实例）单测：consult 契约 / prompt
铁律 / 单例缓存 / 构建异常转 MaritimeError / 记忆滑窗（_shared.prune_thread_memory
同源，含工具轮）/ 节点名探测（_shared.model_node_name）。
分析侧用例已随拆包迁至 test_situation_agent.py。
纯内存（FakeAgent monkeypatch，不触 Redis/LLM）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage

from app.agent.subagent import _shared
from app.agent.subagent.maritime import agent as ana
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.tool.maritime import refresh_maritime_assessment

pytestmark = pytest.mark.no_db_reset


class FakeAgent:
    def __init__(self, reply_text: str = "ok", state_messages=None, final: dict | None = None):
        self.reply = final if final is not None else {"messages": [AIMessage(content=reply_text)]}
        self.state_messages = state_messages or []
        self.config_seen = None
        self.messages_seen = None
        self.updates: list[tuple[dict, dict, str]] = []

    async def ainvoke(self, messages, config):
        self.config_seen = config
        self.messages_seen = messages
        return self.reply

    async def aget_state(self, config):
        return SimpleNamespace(values={"messages": self.state_messages})

    async def aupdate_state(self, config, values, as_node):
        self.updates.append((config, values, as_node))

    def get_graph(self, xray=False):
        return SimpleNamespace(nodes={"__start__": None, "model": None, "tools": None})


@pytest.fixture(autouse=True)
def _reset():
    ana.reset_maritime_agent()
    yield
    ana.reset_maritime_agent()


# ============ consult prompt 契约 ============


class TestConsultPrompt:
    def test_consult_prompt_is_natural_language(self):
        p = ana.MARITIME_CONSULT_SYSTEM_PROMPT
        assert "自然语言" in p and "禁止输出 JSON" in p and "禁止臆测" in p
        assert "严格 JSON" not in p
        # 工具使用指引：refresh_maritime_assessment（最新态势快照）
        assert "refresh_maritime_assessment" in p and "当前最新" in p
        # 记忆来源含态势分析智能体注入的历轮研判（拆包后双来源）
        assert "历轮自动研判记录" in p


# ============ 单例缓存 / 构建异常 ============


class TestConsultInstance:
    async def test_singleton_cached(self, monkeypatch):
        calls = []

        async def fake_build(system_prompt, name, tools=(), model=None):
            calls.append(name)
            return FakeAgent()

        monkeypatch.setattr(ana, "_build_maritime_agent", fake_build)
        assert (await ana.get_maritime_consult_agent()) is (await ana.get_maritime_consult_agent())
        assert calls == ["maritime_consult_agent"]

    async def test_build_binds_prompt_and_tool(self, monkeypatch):
        built = {}

        async def fake_build(system_prompt, name, tools=(), model=None):
            agent = FakeAgent()
            built["prompt"] = system_prompt
            built["tools"] = list(tools)
            return agent

        monkeypatch.setattr(ana, "_build_maritime_agent", fake_build)
        await ana.get_maritime_consult_agent()
        assert built["prompt"] is ana.MARITIME_CONSULT_SYSTEM_PROMPT
        assert refresh_maritime_assessment in built["tools"]

    async def test_consult_build_failure_raises_maritime_error(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(ana, "get_maritime_consult_agent", boom)
        with pytest.raises(MaritimeError):
            await ana.consult_maritime_agent("T-17 最近什么情况")


# ============ consult（咨询入口） ============


class TestConsult:
    async def test_success(self, monkeypatch):
        agent = FakeAgent(reply_text="T-17 近三轮威胁 40→65→82，持续抵近钻井平台。")

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_consult_agent", fake_get)
        text = await ana.consult_maritime_agent("T-17 最近什么情况")
        assert "T-17" in text
        # consult 记忆 thread（写入方=自身问答 + situation_agent 注入）
        assert agent.config_seen["configurable"]["thread_id"] == ana.MARITIME_AGENT_THREAD_ID
        assert agent.config_seen["configurable"]["tenant_id"] > 0

    async def test_failure_raises_maritime_error(self, monkeypatch):
        class TimeoutAgent(FakeAgent):
            async def ainvoke(self, messages, config):
                raise TimeoutError("LLM 超时")

        async def fake_get():
            return TimeoutAgent()

        monkeypatch.setattr(ana, "get_maritime_consult_agent", fake_get)
        with pytest.raises(MaritimeError):
            await ana.consult_maritime_agent("T-17 最近什么情况")

    async def test_empty_answer_raises_maritime_error(self, monkeypatch):
        agent = FakeAgent(reply_text="  ")

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_consult_agent", fake_get)
        with pytest.raises(MaritimeError):
            await ana.consult_maritime_agent("T-17 最近什么情况")


# ============ 记忆滑窗（_shared.prune_thread_memory，按完整轮含工具轮） ============


class TestPrune:
    @staticmethod
    def _pair(i: int):
        return (
            HumanMessage(content=f"q{i}", id=f"h{i}"),
            AIMessage(content=f"a{i}", id=f"ai{i}"),
        )

    @staticmethod
    def _tool_turn(i: int):
        """工具轮三消息：Human + AIMessage(tool_calls) + ToolMessage。"""
        return [
            HumanMessage(content=f"q{i}", id=f"h{i}"),
            AIMessage(content="", id=f"ai{i}",
                      tool_calls=[{"name": "SomeTool", "args": {}, "id": f"tc{i}"}]),
            ToolMessage(content="ok", name="SomeTool", id=f"tm{i}",
                        tool_call_id=f"tc{i}"),
        ]

    async def test_prune_removes_oldest_pairs(self):
        msgs = []
        for i in range(25):  # 50 条 > 上限 40
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        await _shared.prune_thread_memory(agent, "maritime-auto")
        assert len(agent.updates) == 1
        _, values, as_node = agent.updates[0]
        removes = values["messages"]
        assert all(isinstance(m, RemoveMessage) for m in removes)
        # 删到 ≤ 上限（50-40=10 → 删 5 轮对话对 = 10 条 RemoveMessage）
        assert len(removes) == 10
        assert removes[0].id == "h0" and removes[1].id == "ai0"
        assert as_node == "model"

    async def test_prune_removes_full_tool_turns(self):
        msgs = []
        for i in range(15):  # 15 轮 × 3 条 = 45 > 40，budget=5 → 整轮删 2 轮
            msgs.extend(self._tool_turn(i))
        agent = FakeAgent(state_messages=msgs)
        await _shared.prune_thread_memory(agent, "maritime-auto")
        _, values, _ = agent.updates[0]
        removes = values["messages"]
        # 整轮删（Human + AI(tool_calls) + ToolMessage），无孤儿 tool_call 残留
        assert len(removes) == 6
        assert [m.id for m in removes] == ["h0", "ai0", "tm0", "h1", "ai1", "tm1"]

    async def test_explicit_limit_overrides_default(self):
        msgs = []
        for i in range(10):  # 20 条，limit=8 → 删 12 条（6 轮对）
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        await _shared.prune_thread_memory(agent, "supervisor-timer", limit=8)
        _, values, _ = agent.updates[0]
        assert len(values["messages"]) == 12

    async def test_no_prune_under_limit(self):
        msgs = []
        for i in range(5):
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        await _shared.prune_thread_memory(agent, "maritime-auto")
        assert agent.updates == []

    async def test_prune_failure_swallowed(self):
        class BoomAgent(FakeAgent):
            async def aget_state(self, config):
                raise RuntimeError("redis 挂了")
        await _shared.prune_thread_memory(BoomAgent(), "maritime-auto")  # 不抛即过


# ============ 节点名探测（_shared.model_node_name） ============


def test_model_node_name_detection():
    assert _shared.model_node_name(FakeAgent()) == "model"
    legacy = FakeAgent()
    legacy.get_graph = lambda xray=False: SimpleNamespace(nodes={"agent": 1})
    assert _shared.model_node_name(legacy) == "agent"
    broken = SimpleNamespace()  # 无 get_graph
    assert _shared.model_node_name(broken) == "model"


# ============ last_ai_text（_shared，末条 AI 文本归一化） ============


def test_last_ai_text():
    assert _shared.last_ai_text({"messages": [AIMessage(content="答")]}) == "答"
    assert _shared.last_ai_text({}) == ""
    # 多模态 list content 归空串（非 str）
    assert _shared.last_ai_text({"messages": [AIMessage(content=[{"type": "text"}])]}) == ""
