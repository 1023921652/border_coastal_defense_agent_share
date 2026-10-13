"""海防智能体（agent.py）单测：双实例契约隔离 / pydantic 校验路径
（schema 进 prompt + model_validate）/ 解析防御 / 降级不抛 / 记忆滑窗
（含工具轮）/ consult。纯内存（FakeAgent monkeypatch，不触 Redis/LLM）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from pydantic import ValidationError

from app.agent.subagent.maritime import agent as ana
from app.agent.subagent.maritime.agent import AnalysisCardText
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.tool.maritime import refresh_maritime_assessment

pytestmark = pytest.mark.no_db_reset

_MATRIX = {
    "T-17": {"flag": "black", "intent": "抵近敏感目标", "confidence": 0.86,
             "threat_score": 82, "threat_level": "high",
             "anomaly_tags": ["geo_violation"], "status": "ok"},
    "T-09": {"flag": "white", "intent": "常规巡逻", "confidence": 0.9,
             "threat_score": 20, "threat_level": "low", "anomaly_tags": [], "status": "ok"},
}
_SYNTHESIS = {"global_index": 60, "summary": "T-17 高危", "focus_order": ["T-17", "T-09"]}

_CARD_JSON = (
    '{"headline": "T-17 越核心禁区，威胁升至高危", '
    '"synthesis_text": "全域指数抬升，T-17 连续抵近。", '
    '"reason_polish": "威胁升级并越线"}'
)


class FakeAgent:
    def __init__(self, reply_text: str = "ok", state_messages=None, final: dict | None = None):
        self.reply = final if final is not None else {"messages": [AIMessage(content=reply_text)]}
        self.state_messages = state_messages or []
        self.config_seen = None
        self.updates: list[tuple[dict, str]] = []

    async def ainvoke(self, messages, config):
        self.config_seen = config
        return self.reply

    async def aget_state(self, config):
        return SimpleNamespace(values={"messages": self.state_messages})

    async def aupdate_state(self, config, values, as_node):
        self.updates.append((values, as_node))

    def get_graph(self, xray=False):
        return SimpleNamespace(nodes={"__start__": None, "model": None, "tools": None})


@pytest.fixture(autouse=True)
def _reset():
    ana.reset_maritime_agent()
    yield
    ana.reset_maritime_agent()


# ============ 结构化 schema ============


class TestAnalysisCardTextSchema:
    def test_empty_headline_rejected(self):
        with pytest.raises(ValidationError):
            AnalysisCardText(headline="", synthesis_text="x", reason_polish="y")

    def test_valid_model_dump(self):
        obj = AnalysisCardText(headline="h", synthesis_text="s", reason_polish="r")
        assert set(obj.model_dump()) == {"headline", "synthesis_text", "reason_polish"}


# ============ prompt 契约隔离 ============


class TestPromptIsolation:
    def test_analysis_prompt_carries_pydantic_schema(self):
        p = ana.MARITIME_ANALYSIS_SYSTEM_PROMPT
        # 严格 JSON 契约 + schema 由 AnalysisCardText 生成（单一真相源）
        assert "严格 JSON" in p and "只输出 JSON" in p
        assert '"headline"' in p and "minLength" in p
        assert "synthesis_text" in p and "reason_polish" in p

    def test_consult_prompt_is_natural_language(self):
        p = ana.MARITIME_CONSULT_SYSTEM_PROMPT
        assert "自然语言" in p and "禁止输出 JSON" in p and "禁止臆测" in p
        assert "严格 JSON" not in p
        # 工具使用指引：refresh_maritime_assessment（最新态势快照）
        assert "refresh_maritime_assessment" in p and "当前最新" in p


# ============ 双实例：契约绑定 / 单例缓存 / 构建异常 ============


class TestDualInstances:
    async def test_distinct_instances_with_own_prompt(self, monkeypatch):
        built = {}
        tools_by_name = {}

        async def fake_build(system_prompt, name, tools=()):
            agent = FakeAgent(reply_text=system_prompt)  # 借 reply 携带 prompt
            built[name] = system_prompt
            tools_by_name[name] = list(tools)
            return agent

        monkeypatch.setattr(ana, "_build_maritime_agent", fake_build)
        a1 = await ana.get_maritime_analysis_agent()
        a2 = await ana.get_maritime_consult_agent()
        assert a1 is not a2
        assert built["maritime_agent"] is ana.MARITIME_ANALYSIS_SYSTEM_PROMPT
        assert built["maritime_consult_agent"] is ana.MARITIME_CONSULT_SYSTEM_PROMPT
        # 工具挂载：分析实例空（确定性快路径），咨询实例挂最新态势工具
        assert tools_by_name["maritime_agent"] == []
        assert refresh_maritime_assessment in tools_by_name["maritime_consult_agent"]

    async def test_singleton_cached_per_instance(self, monkeypatch):
        calls = []

        async def fake_build(system_prompt, name, tools=()):
            calls.append(name)
            return FakeAgent()

        monkeypatch.setattr(ana, "_build_maritime_agent", fake_build)
        assert (await ana.get_maritime_analysis_agent()) is (await ana.get_maritime_analysis_agent())
        assert (await ana.get_maritime_consult_agent()) is (await ana.get_maritime_consult_agent())
        assert calls == ["maritime_agent", "maritime_consult_agent"]

    async def test_consult_build_failure_raises_maritime_error(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(ana, "get_maritime_consult_agent", boom)
        with pytest.raises(MaritimeError):
            await ana.consult_maritime_agent("T-17 最近什么情况")


# ============ _parse_card_text：解析防御 + pydantic 校验 ============


class TestParseCardText:
    def test_plain_json(self):
        r = ana._parse_card_text(_CARD_JSON)
        assert r is not None and r.headline.startswith("T-17")

    def test_fenced_json(self):
        r = ana._parse_card_text(f"```json\n{_CARD_JSON}\n```")
        assert r is not None

    def test_json_with_prefix_noise(self):
        r = ana._parse_card_text(f"分析如下：{_CARD_JSON} 以上。")
        assert r is not None  # 正则回退提取 {...}

    def test_garbage_returns_none(self):
        assert ana._parse_card_text("不是 JSON") is None
        assert ana._parse_card_text("") is None
        assert ana._parse_card_text('[1,2]') is None

    def test_schema_violation_returns_none(self):
        # JSON 合法但违反 schema（空 headline）→ pydantic 拒绝 → 降级
        assert ana._parse_card_text(
            '{"headline": "", "synthesis_text": "x", "reason_polish": "y"}') is None
        assert ana._parse_card_text('{"synthesis_text": "x"}') is None


# ============ ainvoke_maritime_agent：成功 / 降级 ============


class TestAinvoke:
    async def test_success(self, monkeypatch):
        agent = FakeAgent(reply_text=_CARD_JSON)

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        r = await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P0", "威胁升级")
        assert r is not None
        assert r["headline"].startswith("T-17")
        assert "analysis_md" in r and "T-17" in r["analysis_md"]
        # config 带 thread + tenant 三元组（后台 task contextvar 为空的补偿）
        cfg = agent.config_seen["configurable"]
        assert cfg["thread_id"] == ana.MARITIME_AGENT_THREAD_ID
        assert cfg["tenant_id"] > 0 and cfg["user_id"] > 0

    async def test_build_failure_degrades_to_none(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", boom)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P2", "心跳") is None

    async def test_bad_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")  # 非 JSON 文本

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P2", "心跳") is None

    async def test_schema_violating_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text='{"headline": "", "synthesis_text": "x", "reason_polish": "y"}')

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P2", "心跳") is None


# ============ 记忆滑窗（按完整轮，含工具轮） ============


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
        await ana._prune_memory(agent)
        assert len(agent.updates) == 1
        values, as_node = agent.updates[0]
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
        await ana._prune_memory(agent)
        values, _ = agent.updates[0]
        removes = values["messages"]
        # 整轮删（Human + AI(tool_calls) + ToolMessage），无孤儿 tool_call 残留
        assert len(removes) == 6
        assert [m.id for m in removes] == ["h0", "ai0", "tm0", "h1", "ai1", "tm1"]

    async def test_no_prune_under_limit(self):
        msgs = []
        for i in range(5):
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        await ana._prune_memory(agent)
        assert agent.updates == []

    async def test_prune_failure_swallowed(self):
        class BoomAgent(FakeAgent):
            async def aget_state(self, config):
                raise RuntimeError("redis 挂了")
        await ana._prune_memory(BoomAgent())  # 不抛即过


# ============ consult（咨询实例） ============


class TestConsult:
    async def test_success(self, monkeypatch):
        agent = FakeAgent(reply_text="T-17 近三轮威胁 40→65→82，持续抵近钻井平台。")

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_consult_agent", fake_get)
        text = await ana.consult_maritime_agent("T-17 最近什么情况")
        assert "T-17" in text
        # 与分析实例同 thread —— 记忆互通
        assert agent.config_seen["configurable"]["thread_id"] == ana.MARITIME_AGENT_THREAD_ID

    async def test_failure_raises_maritime_error(self, monkeypatch):
        class TimeoutAgent(FakeAgent):
            async def ainvoke(self, messages, config):
                raise TimeoutError("LLM 超时")

        async def fake_get():
            return TimeoutAgent()

        monkeypatch.setattr(ana, "get_maritime_consult_agent", fake_get)
        with pytest.raises(MaritimeError):
            await ana.consult_maritime_agent("T-17 最近什么情况")


# ============ 节点名探测 ============


def test_model_node_name_detection():
    assert ana._model_node_name(FakeAgent()) == "model"
    legacy = FakeAgent()
    legacy.get_graph = lambda xray=False: SimpleNamespace(nodes={"agent": 1})
    assert ana._model_node_name(legacy) == "agent"
    broken = SimpleNamespace()  # 无 get_graph
    assert ana._model_node_name(broken) == "model"
