"""海防智能体（agent.py）单测：双实例契约隔离 / pydantic 校验路径
（schema 进 prompt + model_validate）/ 解析防御 / 降级不抛 / 记忆滑窗
（含工具轮）/ consult / maritime_agent trace span。纯内存（FakeAgent
monkeypatch，不触 Redis/LLM）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from pydantic import ValidationError

from app.agent.subagent.maritime import agent as ana
from app.agent.subagent.maritime.agent import AnalysisCardText
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.tool.maritime import refresh_maritime_assessment
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset

_MATRIX = {
    "T-17": {"uuid": "T-17", "type": "boat", "typeLabel": "船",
             "iff": "hostile", "intentLabel": "攻击突防", "primaryIntent": "attack",
             "confidence": 0.86, "ambiguous": False,
             "threatIndex": 0.82, "threatLevel": "severe", "threatLevelLabel": "严重",
             "primaryAsset": "指挥中心", "zone": "核心禁区", "maneuver": "直线突防",
             "cpa": 2000.0, "tcpa": 120.0, "domain": "surface", "status": "ok"},
    "T-09": {"uuid": "T-09", "type": "uav", "typeLabel": "无人机",
             "iff": "friendly", "intentLabel": "例行巡逻", "primaryIntent": "benign",
             "confidence": 0.9, "ambiguous": False,
             "threatIndex": 0.20, "threatLevel": "low", "threatLevelLabel": "低",
             "primaryAsset": "指挥中心", "zone": "外围警戒带", "maneuver": "平行巡航",
             "cpa": 8000.0, "tcpa": 600.0, "domain": "air", "status": "ok"},
}
_SYNTHESIS = {
    "globalThreatLevel": "severe", "globalLevelLabel": "严重",
    "mainAttackText": "东侧不明快艇高速抵近指挥中心",
    "priorityOrder": ["T-17", "T-09"],
}

_CARD_JSON = '{"headline": "T-17 快艇突防核心禁区 威胁严重", "synthesis_text": "全域指数抬升，T-17 连续抵近。"}'


class FakeAgent:
    def __init__(self, reply_text: str = "ok", state_messages=None, final: dict | None = None):
        self.reply = final if final is not None else {"messages": [AIMessage(content=reply_text)]}
        self.state_messages = state_messages or []
        self.config_seen = None
        self.messages_seen = None
        self.updates: list[tuple[dict, str]] = []

    async def ainvoke(self, messages, config):
        self.config_seen = config
        self.messages_seen = messages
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
    def test_empty_synthesis_text_rejected(self):
        with pytest.raises(ValidationError):
            AnalysisCardText(headline="h", synthesis_text="")

    def test_empty_or_overlong_headline_rejected(self):
        with pytest.raises(ValidationError):
            AnalysisCardText(headline="", synthesis_text="s")
        with pytest.raises(ValidationError):
            AnalysisCardText(headline="长" * 61, synthesis_text="s")

    def test_missing_field_rejected(self):
        with pytest.raises(ValidationError):
            AnalysisCardText(headline="h")  # 缺 synthesis_text
        with pytest.raises(ValidationError):
            AnalysisCardText(synthesis_text="s")  # 缺 headline

    def test_extra_field_ignored(self):
        # LLM 多吐字段不拒绝（pydantic 默认 ignore，只校验契约字段）
        obj = AnalysisCardText.model_validate(
            {"headline": "h", "synthesis_text": "x", "priority": "P9"})
        assert obj.synthesis_text == "x" and obj.headline == "h"

    def test_valid_model_dump(self):
        obj = AnalysisCardText(headline="h", synthesis_text="s")
        assert set(obj.model_dump()) == {"headline", "synthesis_text"}


# ============ prompt 契约隔离 ============


class TestPromptIsolation:
    def test_analysis_prompt_carries_pydantic_schema(self):
        p = ana.MARITIME_ANALYSIS_SYSTEM_PROMPT
        # 严格 JSON 契约 + schema 由 AnalysisCardText 生成（单一真相源）
        assert "严格 JSON" in p and "只输出 JSON" in p
        assert "synthesis_text" in p and "minLength" in p
        # 双字段契约：headline + synthesis_text；reason/priority 不在契约
        assert '"headline"' in p and "maxLength" in p
        assert '"priority"' not in p and '"reason"' not in p
        assert "分级职责" not in p
        # 等级已外移：铁律声明由态势综合算子确定性输出、无需输出等级
        assert "无需输出等级" in p and "态势综合算子确定性输出" in p
        # 历史态势记忆视角保留（四段取材核心）
        assert "演变趋势" in p and "不要臆测" in p and "禁止编造" in p
        # 四段结构契约：【全局态势】每轮必出，后三段对话记忆驱动
        assert "【全局态势】" in p and "每轮必出" in p
        assert "【轮间变化】" in p and "【前兆预警】" in p and "【预警抖动】" in p
        # 三段取材源 = checkpoint 对话记忆与当轮对比；无记忆只出【全局态势】
        assert "对话记忆" in p and "对比" in p
        assert "记忆中无历史研判记录" in p and "只输出【全局态势】段" in p
        assert "结论抖动" in p and "勿随单轮结论反复调整" in p
        assert "200字" in p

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

        async def fake_build(system_prompt, name, tools=(), model=None):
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

        async def fake_build(system_prompt, name, tools=(), model=None):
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
        assert r is not None and r.synthesis_text.startswith("全域")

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
        # JSON 合法但违反 schema（空 synthesis_text / 空 headline / 缺字段）→ pydantic 拒绝 → 降级
        assert ana._parse_card_text('{"synthesis_text": ""}') is None
        assert ana._parse_card_text('{"headline": "x"}') is None
        assert ana._parse_card_text('{"headline": "", "synthesis_text": "s"}') is None


# ============ ainvoke_maritime_agent：成功 / 降级 ============


class TestAinvoke:
    async def test_success(self, monkeypatch):
        agent = FakeAgent(reply_text=_CARD_JSON)

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        r = await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        # 智能体产文案三键：headline + synthesis_text + analysis_md（无 priority/reason）
        assert set(r) == {"headline", "synthesis_text", "analysis_md"}
        assert r["synthesis_text"].startswith("全域")
        assert r["headline"] == "T-17 快艇突防核心禁区 威胁严重"
        # analysis_md 标题即 AI headline（与卡片一致；降级路径才是模板标题）
        assert r["analysis_md"].startswith("**T-17 快艇突防核心禁区 威胁严重**")
        assert "T-17" in r["analysis_md"]
        # config 带 thread + tenant 三元组（后台 task contextvar 为空的补偿）
        cfg = agent.config_seen["configurable"]
        assert cfg["thread_id"] == ana.MARITIME_AGENT_THREAD_ID
        assert cfg["tenant_id"] > 0 and cfg["user_id"] > 0
        # facts 注入段已废除：user message 只含当轮矩阵/态势，三段凭 checkpoint 记忆
        text = _human_text(agent)
        assert "目标研判矩阵" in text
        assert "轮间变化事实" not in text

    async def test_build_failure_degrades_to_none(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", boom)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS) is None

    async def test_bad_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")  # 非 JSON 文本

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS) is None

    async def test_schema_violating_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text='{"synthesis_text": ""}')

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS) is None


# ============ maritime_agent trace span（L1 树「态势分析」节点数据源） ============


def _last_span(interface: str):
    for span in reversed(recorder._BUFFER):
        if span["interface"] == interface:
            return span
    return None


class TestTraceSpan:
    async def test_success_records_span(self, monkeypatch):
        agent = FakeAgent(reply_text=_CARD_JSON)

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        recorder.reset_for_test()
        try:
            r = await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS)
            span = _last_span("maritime_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None
        assert span["ok"] is True
        assert span["agent"] == "research" and span["stage_no"] == 3
        assert span["name"] == "态势综合智能体"
        # request = 注入 LLM 的完整 user 消息（矩阵行 + 综合标签）
        assert "目标研判矩阵" in span["request"]["user_prompt"]
        assert "T-17" in span["request"]["user_prompt"]
        # response = AI 文案两键（与返回值一致）
        assert span["response"]["headline"] == r["headline"]
        assert span["response"]["synthesis_text"] == r["synthesis_text"]
        assert span["output_summary"] == r["headline"]

    async def test_invoke_failure_records_error_span(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", boom)
        recorder.reset_for_test()
        try:
            assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS) is None
            span = _last_span("maritime_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None and span["ok"] is False
        assert "invoke failed" in span["error_text"]
        assert span["response"] is None

    async def test_parse_failure_records_error_span(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")  # 非 JSON 文本

        async def fake_get():
            return agent

        monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
        recorder.reset_for_test()
        try:
            assert await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS) is None
            span = _last_span("maritime_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None and span["ok"] is False
        assert "校验" in span["error_text"]  # 输出未过 AnalysisCardText 校验


# ============ user message 组装（三段凭 checkpoint 记忆，无 facts 注入段） ============


def _human_text(agent: FakeAgent) -> str:
    return agent.messages_seen["messages"][0].content


async def test_overlong_synthesis_text_truncated_240(monkeypatch):
    long_json = '{"headline": "h", "synthesis_text": "%s"}' % ("长" * 300)
    agent = FakeAgent(reply_text=long_json)

    async def fake_get():
        return agent

    monkeypatch.setattr(ana, "get_maritime_analysis_agent", fake_get)
    r = await ana.ainvoke_maritime_agent(_MATRIX, _SYNTHESIS)
    assert len(r["synthesis_text"]) == 240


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
