"""海防智能体（agent.py）单测：JSON 解析防御 / 降级不抛 / 记忆滑窗 / consult。
纯内存（FakeAgent monkeypatch，不触 Redis/LLM）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage

from app.agent.subagent.maritime import agent as ana
from app.agent.subagent.maritime.exceptions import MaritimeError

pytestmark = pytest.mark.no_db_reset

_MATRIX = {
    "T-17": {"flag": "black", "intent": "抵近敏感目标", "confidence": 0.86,
             "threat_score": 82, "threat_level": "high",
             "anomaly_tags": ["geo_violation"], "status": "ok"},
    "T-09": {"flag": "white", "intent": "常规巡逻", "confidence": 0.9,
             "threat_score": 20, "threat_level": "low", "anomaly_tags": [], "status": "ok"},
}
_SYNTHESIS = {"global_index": 60, "summary": "T-17 高危", "focus_order": ["T-17", "T-09"]}

_GOOD_JSON = '{"headline": "T-17 越核心禁区，威胁升至高危", "synthesis_text": "全域指数抬升，T-17 连续抵近。", "reason_polish": "威胁升级并越线"}'


class FakeAgent:
    def __init__(self, reply_text: str = _GOOD_JSON, state_messages=None):
        self.reply = {"messages": [AIMessage(content=reply_text)]}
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


# ============ JSON 解析防御 ============


class TestParseJson:
    def test_plain_json(self):
        r = ana._parse_agent_json(_GOOD_JSON)
        assert r is not None and r["headline"].startswith("T-17")

    def test_fenced_json(self):
        r = ana._parse_agent_json(f"```json\n{_GOOD_JSON}\n```")
        assert r is not None

    def test_json_with_prefix_noise(self):
        r = ana._parse_agent_json(f"分析如下：{_GOOD_JSON} 以上。")
        assert r is not None  # 正则回退提取 {...}

    def test_garbage_returns_none(self):
        assert ana._parse_agent_json("不是 JSON") is None
        assert ana._parse_agent_json("") is None
        assert ana._parse_agent_json('[1,2]') is None

    def test_missing_headline_returns_none(self):
        assert ana._parse_agent_json('{"synthesis_text": "x"}') is None


# ============ ainvoke_maritime_agent：成功 / 降级 ============


class TestAinvoke:
    async def test_success(self, monkeypatch):
        agent = FakeAgent()
        async def fake_get():
            return agent
        monkeypatch.setattr(ana, "get_maritime_agent", fake_get)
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
        monkeypatch.setattr(ana, "get_maritime_agent", boom)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P2", "心跳") is None

    async def test_bad_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")
        async def fake_get():
            return agent
        monkeypatch.setattr(ana, "get_maritime_agent", fake_get)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS, "P2", "心跳") is None


# ============ 记忆滑窗 ============


class TestPrune:
    @staticmethod
    def _pair(i: int):
        return (
            HumanMessage(content=f"q{i}", id=f"h{i}"),
            AIMessage(content=f"a{i}", id=f"ai{i}"),
        )

    async def test_prune_removes_oldest_pairs(self, monkeypatch):
        msgs = []
        for i in range(25):  # 50 条 > 上限 40
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        async def fake_get():
            return agent
        monkeypatch.setattr(ana, "get_maritime_agent", fake_get)
        await ana._prune_memory(agent)
        assert len(agent.updates) == 1
        values, as_node = agent.updates[0]
        removes = values["messages"]
        assert all(isinstance(m, RemoveMessage) for m in removes)
        # 删到 ≤ 上限（50-40=10 → 删 5 轮对 = 10 条 RemoveMessage）
        assert len(removes) == 10
        assert removes[0].id == "h0" and removes[1].id == "ai0"
        assert as_node == "model"

    async def test_no_prune_under_limit(self, monkeypatch):
        msgs = []
        for i in range(5):
            msgs.extend(self._pair(i))
        agent = FakeAgent(state_messages=msgs)
        await ana._prune_memory(agent)
        assert agent.updates == []

    async def test_prune_failure_swallowed(self, monkeypatch):
        class BoomAgent(FakeAgent):
            async def aget_state(self, config):
                raise RuntimeError("redis 挂了")
        await ana._prune_memory(BoomAgent())  # 不抛即过


# ============ consult ============


class TestConsult:
    async def test_success(self, monkeypatch):
        agent = FakeAgent(reply_text="T-17 近三轮威胁 40→65→82，持续抵近钻井平台。")
        async def fake_get():
            return agent
        monkeypatch.setattr(ana, "get_maritime_agent", fake_get)
        text = await ana.consult_maritime_agent("T-17 最近什么情况")
        assert "T-17" in text
        assert agent.config_seen["configurable"]["thread_id"] == ana.MARITIME_AGENT_THREAD_ID

    async def test_failure_raises_maritime_error(self, monkeypatch):
        class TimeoutAgent(FakeAgent):
            async def ainvoke(self, messages, config):
                raise TimeoutError("LLM 超时")
        async def fake_get():
            return TimeoutAgent()
        monkeypatch.setattr(ana, "get_maritime_agent", fake_get)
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
