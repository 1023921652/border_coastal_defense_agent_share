"""态势分析智能体（situation_agent 包）单测：pydantic 契约（schema 进
prompt + model_validate）/ 解析防御 / 降级不抛 / consult 记忆注入（消息对
格式 + 降级轮不注入 + 失败不阻塞）/ supervisor-consult 会话注入（双 thread
分离透出，镜像 consult 范式）/ situation_agent trace span / 单例缓存。
纯内存（FakeAgent monkeypatch，不触 Redis/LLM）。"""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from pydantic import ValidationError

from app.agent import main as main_agent_mod
from app.agent.subagent.maritime import agent as maritime_agent_mod
from app.agent.subagent.situation_agent import agent as sit
from app.agent.subagent.situation_agent.prompts import SITUATION_AGENT_SYSTEM_PROMPT
from app.agent.subagent.situation_agent.schemas import AnalysisCardText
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

# synthesis 全量 fixture（targetSummaries 含 intent/threat/featuresSummary
# 全字段 + 全局三块）——TestUserSynthesisInjection 渠道划分断言用
_SYNTHESIS_FULL = {
    "globalThreatLevel": "severe", "globalLevelLabel": "严重",
    "mainAttackText": "东南(143°)（方向一致性 0.88）",
    "assetThreats": {"指挥中心": 0.82, "港口": 0.62},
    "priorityOrder": ["T-17", "T-09"],
    "alerts": [
        "红色告警：T-17 威胁指数 0.82（严重），研判意图 攻击突防",
        "橙色告警：T-09 威胁指数 0.55（重要），研判意图 例行巡逻",
        "黄色告警：T-21 威胁指数 0.40（一般），研判意图 侦察监视",
    ],
    "targetSummaries": [
        {
            "uuid": "T-17", "type": "boat", "typeLabel": "船", "iff": "hostile",
            "intent": {
                "primaryIntent": "attack", "primaryLabel": "攻击突防",
                "confidence": 0.86, "margin": 0.35, "uncertainty": 0.12,
                "ambiguous": False,
                "betp": {"attack": 0.86, "recon": 0.08, "patrol": 0.03,
                         "benign": 0.01, "evasion": 0.01, "unknown": 0.01},
            },
            "threat": {
                "threatIndex": 0.82, "threatLevel": "severe", "levelLabel": "严重",
                "criteria": {"目标能力": 0.62, "作战意图": 0.80,
                             "逼近态势": 0.75, "要地价值": 0.50},
                "primaryAsset": "指挥中心",
            },
            "featuresSummary": {
                "domain": "surface", "position": [121.63, 31.21],
                "altitude": 0.0, "speed": 12.5, "headingDeg": 187.0,
                "maneuver": "straight", "maneuverLabel": "直线突防",
                "primaryAsset": {"name": "指挥中心", "range": 4200.0,
                                 "cpa": 2000.0, "tcpa_s": 340.0, "closing": True},
                "zone": "核心禁区", "borderParallel": True,
                "borderDistMean": 3100.0, "bearingFromCenter": "东南(143°)",
            },
            "alerts": ["红色告警：T-17 威胁指数 0.82（严重），研判意图 攻击突防"],
        },
        {
            # 精简目标：顺带覆盖单元素 betp（次优省略）/空因子路径
            "uuid": "T-09", "type": "uav", "typeLabel": "无人机", "iff": "friendly",
            "intent": {"primaryIntent": "benign", "primaryLabel": "例行巡逻",
                       "confidence": 0.9, "ambiguous": False,
                       "betp": {"benign": 0.9}},
            "threat": {"threatIndex": 0.20, "threatLevel": "low",
                       "levelLabel": "低", "criteria": {},
                       "primaryAsset": "指挥中心"},
            "featuresSummary": {
                "domain": "air", "position": [121.70, 31.15],
                "altitude": 800.0, "speed": 30.0, "headingDeg": 270.0,
                "maneuver": "patrol", "maneuverLabel": "平行巡航",
                "primaryAsset": {"name": "港口", "range": 8000.0,
                                 "cpa": 8000.0, "tcpa_s": 600.0, "closing": False},
                "zone": "外围警戒带", "borderParallel": False,
                "borderDistMean": None, "bearingFromCenter": "东(88°)",
            },
            "alerts": [],
        },
    ],
}

_CARD_JSON = '{"headline": "T-17 快艇突防核心禁区 威胁严重", "synthesis_text": "全域指数抬升，T-17 连续抵近。"}'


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
async def _reset():
    sit.reset_situation_agent()
    maritime_agent_mod.reset_maritime_agent()
    yield
    sit.reset_situation_agent()
    maritime_agent_mod.reset_maritime_agent()


@pytest.fixture
def _no_writeback(monkeypatch):
    """TestAinvoke / TestTraceSpan 等只关心研判本体的用例隔离双回写
    （防真构建 consult 实例触 Redis / 主控 get_main_agent 旁路）——注入本体
    在 TestWritebackToConsult / TestWritebackToSupervisor 测。"""

    async def noop(user_text: str, ai_text: str) -> None:
        pass

    monkeypatch.setattr(sit, "_writeback_to_consult", noop)
    monkeypatch.setattr(sit, "_writeback_to_supervisor", noop)


def _human_text(agent: FakeAgent) -> str:
    return agent.messages_seen["messages"][0].content


def _stub_situation_agent(monkeypatch, agent: FakeAgent):
    async def fake_get():
        return agent

    monkeypatch.setattr(sit, "get_situation_agent", fake_get)


def _stub_consult(monkeypatch, consult: FakeAgent):
    async def fake_get():
        return consult

    monkeypatch.setattr(maritime_agent_mod, "get_maritime_consult_agent", fake_get)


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


# ============ prompt 契约 ============


class TestPromptContract:
    def test_prompt_carries_pydantic_schema(self):
        p = SITUATION_AGENT_SYSTEM_PROMPT
        # 自称（拆包后新身份）
        assert "态势分析智能体" in p
        # 严格 JSON 契约 + schema 由 AnalysisCardText 生成（单一真相源）
        assert "严格 JSON" in p and "只输出 JSON" in p
        assert "synthesis_text" in p and "minLength" in p
        # 双字段契约：headline + synthesis_text；reason/priority 不在契约
        assert '"headline"' in p and "maxLength" in p
        assert '"priority"' not in p and '"reason"' not in p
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


# ============ _parse_card_text：解析防御 + pydantic 校验 ============


class TestParseCardText:
    def test_plain_json(self):
        r = sit._parse_card_text(_CARD_JSON)
        assert r is not None and r.synthesis_text.startswith("全域")

    def test_fenced_json(self):
        r = sit._parse_card_text(f"```json\n{_CARD_JSON}\n```")
        assert r is not None

    def test_json_with_prefix_noise(self):
        r = sit._parse_card_text(f"分析如下：{_CARD_JSON} 以上。")
        assert r is not None  # 正则回退提取 {...}

    def test_garbage_returns_none(self):
        assert sit._parse_card_text("不是 JSON") is None
        assert sit._parse_card_text("") is None
        assert sit._parse_card_text('[1,2]') is None

    def test_schema_violation_returns_none(self):
        # JSON 合法但违反 schema（空 synthesis_text / 空 headline / 缺字段）→ pydantic 拒绝 → 降级
        assert sit._parse_card_text('{"synthesis_text": ""}') is None
        assert sit._parse_card_text('{"headline": "x"}') is None
        assert sit._parse_card_text('{"headline": "", "synthesis_text": "s"}') is None


# ============ ainvoke_situation_agent：成功 / 降级 ============


class TestAinvoke:
    async def test_success(self, monkeypatch, _no_writeback):
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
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
        assert cfg["thread_id"] == sit.SITUATION_AGENT_THREAD_ID == "situation-auto"
        assert cfg["tenant_id"] > 0 and cfg["user_id"] > 0
        # user message 只含当轮矩阵/态势，三段凭 checkpoint 记忆
        text = _human_text(agent)
        assert "目标研判矩阵" in text
        assert "轮间变化事实" not in text

    async def test_build_failure_degrades_to_none(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(sit, "get_situation_agent", boom)
        assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None

    async def test_bad_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")  # 非 JSON 文本
        _stub_situation_agent(monkeypatch, agent)
        assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None

    async def test_schema_violating_output_degrades_to_none(self, monkeypatch):
        agent = FakeAgent(reply_text='{"synthesis_text": ""}')
        _stub_situation_agent(monkeypatch, agent)
        assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None

    async def test_epilogue_false_skips_epilogue(self, monkeypatch):
        """epilogue=False（route_to_situation_agent 工具版）：跳过整段收尾
        （双回写 + 滑窗）——工具结果已在 supervisor-consult 会话，防同会话
        重复注入（用户裁定锁定，防回退成带回写）；默认路径收尾不受影响。"""
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        calls: list[str] = []

        def rec(name: str):
            async def _rec(*args, **kwargs):
                calls.append(name)
            return _rec

        monkeypatch.setattr(sit, "_epilogue", rec("epilogue"))
        monkeypatch.setattr(sit, "_writeback_to_consult", rec("consult"))
        monkeypatch.setattr(sit, "_writeback_to_supervisor", rec("supervisor"))
        monkeypatch.setattr(sit, "prune_thread_memory", rec("prune"))
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS, epilogue=False)
        assert r is not None
        assert calls == []  # epilogue=False：收尾三步一步不走
        r2 = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r2 is not None
        assert calls == ["consult", "supervisor", "prune"]  # 默认串行收尾照常


# ============ user 注入渠道（synthesis 全量 + matrix 降级兜底） ============


class TestUserSynthesisInjection:
    def _lines(self, text: str) -> list[str]:
        return text.splitlines()

    async def test_full_synthesis_injection(self, monkeypatch, _no_writeback):
        """synthesis 全量渠道：全局三块 + 目标详情块（意图/威胁/运动全字段）；
        synthesis 全覆盖时矩阵兜底块省略（渠道划分回归守护）。"""
        matrix = copy.deepcopy(_MATRIX)
        matrix["T-09"]["status"] = "failed"  # 研判降级目标（synthesis 内部重算覆盖）
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(matrix, _SYNTHESIS_FULL)
        assert r is not None
        text = _human_text(agent)
        # 全局块
        assert "要地威胁：指挥中心 0.82、港口 0.62" in text
        assert "处置优先级：T-17 > T-09" in text
        assert "分级告警（3 条）：" in text
        assert "红色告警：T-17 威胁指数 0.82（严重），研判意图 攻击突防" in text
        # 详情块 + 兜底块省略
        assert "目标研判详情（2 目标）：" in text
        assert "目标研判矩阵" not in text
        # T-17 行全量字段（数值格式 + m→km 换算 + 次优意图）
        t17 = next(l for l in self._lines(text) if l.startswith("- T-17"))
        assert "意图 攻击突防（置信 0.86 次优 recon 0.08）" in t17
        assert "威胁 0.82（严重） 首要要地 指挥中心" in t17
        assert "因子 目标能力0.62·作战意图0.80·逼近态势0.75·要地价值0.50" in t17
        assert "航向187°" in t17 and "高度0m" in t17 and "速度12.5m/s" in t17
        assert "位置121.630,31.210" in t17 and "@核心禁区" in t17
        assert "沿基线平行" in t17 and "方位 东南(143°)" in t17
        assert "CPA 2.0km" in t17 and "TCPA 340s" in t17
        assert "距要地「指挥中心」4.2km 接近中" in t17
        assert "距基线 3.1km" in t17
        assert "（研判降级）" not in t17  # matrix status=ok 不标降级
        # T-09 研判降级标注（行尾）+ 单元素 betp 次优省略 + 空因子省略
        t09 = next(l for l in self._lines(text) if l.startswith("- T-09"))
        assert t09.endswith("（研判降级）")
        assert "次优" not in t09 and "因子" not in t09
        assert "距要地「港口」8.0km" in t09  # closing=False 不注「接近中」

    async def test_partial_uncovered_falls_back_to_matrix(
        self, monkeypatch, _no_writeback
    ):
        """synthesis 只覆盖部分目标：未覆盖目标回落矩阵兜底块。"""
        syn = copy.deepcopy(_SYNTHESIS_FULL)
        syn["targetSummaries"] = syn["targetSummaries"][:1]  # 只留 T-17
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, syn)
        assert r is not None
        text = _human_text(agent)
        assert "目标研判详情（1 目标）：" in text
        assert "目标研判矩阵（降级兜底 1 目标）：" in text
        assert "- T-09" in text

    async def test_no_summaries_full_matrix_fallback(self, monkeypatch, _no_writeback):
        """synthesis 无 targetSummaries（fallback_synthesis 降级路径）：
        全量矩阵兜底——与旧版行为一致（现有断言「目标研判矩阵」天然兼容）。"""
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        text = _human_text(agent)
        assert "目标研判矩阵（降级兜底 2 目标）：" in text
        assert "目标研判详情" not in text
        assert "- T-17" in text and "- T-09" in text

    async def test_alerts_truncated(self, monkeypatch, _no_writeback):
        """分级告警超 _ALERTS_MAX_LINES 截断标注。"""
        syn = copy.deepcopy(_SYNTHESIS_FULL)
        syn["alerts"] = [
            f"黄色告警：T-xx{i} 威胁指数 0.40（一般），研判意图 侦察监视"
            for i in range(31)
        ]
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        await sit.ainvoke_situation_agent(_MATRIX, syn)
        text = _human_text(agent)
        assert "分级告警（31 条）：" in text
        assert "仅列前 30，余 1 略" in text

    async def test_targets_truncated(self, monkeypatch, _no_writeback):
        """目标详情行超 _TARGETS_MAX_LINES 截断标注（matrix 空=无降级标注）。"""
        syn = copy.deepcopy(_SYNTHESIS_FULL)
        base = syn["targetSummaries"][0]
        syn["targetSummaries"] = [
            {**copy.deepcopy(base), "uuid": f"X-{i:03d}"} for i in range(51)
        ]
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        await sit.ainvoke_situation_agent({}, syn)
        text = _human_text(agent)
        assert "目标研判详情（51 目标）：" in text
        assert "仅列前 50，余 1 略" in text


# ============ situation_agent trace span（L1 树「Ⅲ 态势分析智能体」数据源） ============


def _last_span(interface: str):
    for span in reversed(recorder._BUFFER):
        if span["interface"] == interface:
            return span
    return None


class TestTraceSpan:
    async def test_success_records_span(self, monkeypatch, _no_writeback):
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        recorder.reset_for_test()
        try:
            r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
            span = _last_span("situation_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None
        assert span["ok"] is True
        assert span["agent"] == "research" and span["stage_no"] == 3
        assert span["name"] == "态势分析智能体"
        # 对话面 flat 五键平铺（无工具链路故无 ToolMessage；request/response 弃用）
        flat = span["flat"]
        assert span["request"] is None and span["response"] is None
        assert flat["SystemMessage"] == SITUATION_AGENT_SYSTEM_PROMPT
        assert "目标研判矩阵" in flat["HumanMessage"]  # 注入 LLM 的完整材料
        assert "T-17" in flat["HumanMessage"]
        assert flat["AIMessage"] == _CARD_JSON  # LLM 原始输出
        assert flat["trigger"] == "timer"
        assert flat["thread_id"] == "situation-auto"
        # 键序锁：无工具链路三消息键 + 元属性（对话时序显示序，写侧构造序
        # 与读侧 aspan_detail 重排双保障）
        assert list(flat.keys()) == [
            "SystemMessage", "HumanMessage", "AIMessage", "trigger", "thread_id",
        ]
        # DB 列仍写（列表 tooltip 消费；详情 JSON 已不显示）
        assert span["output_summary"] == r["headline"]

    async def test_invoke_failure_records_error_span(self, monkeypatch):
        async def boom():
            raise RuntimeError("构建失败")

        monkeypatch.setattr(sit, "get_situation_agent", boom)
        recorder.reset_for_test()
        try:
            assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None
            span = _last_span("situation_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None and span["ok"] is False
        assert "invoke failed" in span["error_text"]
        # 失败轮对话面：系统提示与注入材料仍在（user 在 try 前构建），AIMessage 无从产出
        flat = span["flat"]
        assert flat["SystemMessage"] == SITUATION_AGENT_SYSTEM_PROMPT
        assert "目标研判矩阵" in flat["HumanMessage"]
        assert flat["AIMessage"] is None
        assert span["request"] is None and span["response"] is None

    async def test_parse_failure_records_error_span(self, monkeypatch):
        agent = FakeAgent(reply_text="随便聊聊")  # 非 JSON 文本
        _stub_situation_agent(monkeypatch, agent)
        recorder.reset_for_test()
        try:
            assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None
            span = _last_span("situation_agent")
        finally:
            recorder.reset_for_test()
        assert span is not None and span["ok"] is False
        assert "校验" in span["error_text"]  # 输出未过 AnalysisCardText 校验
        # 回复存在只是没过校验 → AIMessage 如实记录 LLM 原始输出
        assert span["flat"]["AIMessage"] == "随便聊聊"


# ============ consult 记忆注入（本设计核心） ============


class TestWritebackToConsult:
    async def test_success_injects_message_pair(self, monkeypatch):
        """成功轮把 (当轮材料 Human, LLM 原始 JSON AI) 对注入 consult 记忆
        （aupdate_state as_node="model"），格式与旧分析实例直接写入一致。"""
        consult = FakeAgent(state_messages=[])
        _stub_consult(monkeypatch, consult)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        assert len(consult.updates) == 1
        cfg, values, as_node = consult.updates[0]
        msgs = values["messages"]
        assert len(msgs) == 2
        assert isinstance(msgs[0], HumanMessage) and isinstance(msgs[1], AIMessage)
        # 注入内容 = 注入 LLM 的 user 原文 + LLM 原始输出（存量格式衔接）
        assert msgs[0].content == _human_text(agent)
        assert msgs[1].content == _CARD_JSON
        assert as_node == "model"
        # consult 侧 thread = maritime-auto（tenant 三元组显式进 config）
        assert cfg["configurable"]["thread_id"] == "maritime-auto"
        assert cfg["configurable"]["tenant_id"] > 0

    async def test_inject_failure_does_not_block(self, monkeypatch):
        """consult 构建/注入失败仅 WARN——研判已成功，结果照常返回。"""
        async def boom():
            raise RuntimeError("consult 构建失败")

        monkeypatch.setattr(maritime_agent_mod, "get_maritime_consult_agent", boom)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None  # 不反向阻塞

    async def test_degraded_round_not_injected(self, monkeypatch):
        """降级轮（解析失败）不注入——防坏输出污染 consult 记忆。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)
        agent = FakeAgent(reply_text="随便聊聊")
        _stub_situation_agent(monkeypatch, agent)
        assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None
        assert consult.updates == []

    async def test_prune_after_inject(self, monkeypatch):
        """注入后 consult 侧滑窗被调：state 超限时补一条 RemoveMessage 更新。"""
        msgs = []
        for i in range(25):  # 50 条 > 上限 40 → 删 5 轮对话对
            msgs.extend((HumanMessage(content=f"q{i}", id=f"h{i}"),
                         AIMessage(content=f"a{i}", id=f"ai{i}")))
        consult = FakeAgent(state_messages=msgs)
        _stub_consult(monkeypatch, consult)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        # 第一次 = 注入消息对；第二次 = 滑窗按完整轮删
        assert len(consult.updates) == 2
        inject_msgs = consult.updates[0][1]["messages"]
        prune_msgs = consult.updates[1][1]["messages"]
        assert isinstance(inject_msgs[0], HumanMessage)
        assert all(isinstance(m, RemoveMessage) for m in prune_msgs)
        assert len(prune_msgs) == 10  # 50-40


# ============ supervisor 会话注入（双 thread 分离透出） ============


def _stub_main_agent(monkeypatch, main):
    """sit._writeback_to_supervisor 函数内延迟 import app.agent.main 的
    get_main_agent——打桩模块级 _main_agent_ref（monkeypatch 自动恢复，
    防跨用例污染单例引用）。"""
    monkeypatch.setattr(main_agent_mod, "_main_agent_ref", main)


class TestWritebackToSupervisor:
    async def test_success_injects_message_pair(self, monkeypatch):
        """成功轮把 (当轮材料 Human, analysis_md AI) 对经主 graph 本尊
        aupdate_state 注入 supervisor-consult（as_node="model"）；问答对带
        ba_system_writeback 标记（偏好总结排除，防画像污染）。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)
        main = FakeAgent(state_messages=[])
        _stub_main_agent(monkeypatch, main)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        assert len(main.updates) == 1
        cfg, values, as_node = main.updates[0]
        msgs = values["messages"]
        assert len(msgs) == 2
        assert isinstance(msgs[0], HumanMessage) and isinstance(msgs[1], AIMessage)
        assert msgs[0].content == _human_text(agent)
        # AI 内容 = analysis_md（四段 markdown，非 LLM 原始裸 JSON）
        assert msgs[1].content == r["analysis_md"]
        # 问答对整体带系统回写标记（偏好水位/总结窗口排除）
        assert msgs[0].additional_kwargs.get("ba_system_writeback") is True
        assert msgs[1].additional_kwargs.get("ba_system_writeback") is True
        assert as_node == "model"
        # 主控侧 thread = supervisor-consult（tenant 三元组显式进 config）
        assert cfg["configurable"]["thread_id"] == "supervisor-consult"
        assert cfg["configurable"]["tenant_id"] > 0
        assert cfg["configurable"]["user_id"] > 0

    async def test_none_agent_skips(self, monkeypatch):
        """主控未装配（lifespan 降级 get_main_agent → None）→ 跳过不抛，
        研判照常返回。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)
        _stub_main_agent(monkeypatch, None)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None

    async def test_get_main_agent_failure_does_not_block(self, monkeypatch):
        """装配链异常（get_main_agent 调用抛错）仅 WARN——旁路增强铁律，
        研判结果照常返回。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)

        def boom():
            raise RuntimeError("装配链异常")

        monkeypatch.setattr(main_agent_mod, "get_main_agent", boom)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None

    async def test_inject_failure_does_not_block(self, monkeypatch):
        """主控 checkpoint 写入失败仅 WARN——研判已成功，结果照常返回。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)

        class BoomMain(FakeAgent):
            async def aupdate_state(self, config, values, as_node):
                raise RuntimeError("主控 checkpoint 写入失败")

        _stub_main_agent(monkeypatch, BoomMain(state_messages=[]))
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None

    async def test_degraded_round_not_injected(self, monkeypatch):
        """降级轮（解析失败）双回写均不触发——防坏输出污染主控会话。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)
        main = FakeAgent()
        _stub_main_agent(monkeypatch, main)
        agent = FakeAgent(reply_text="随便聊聊")
        _stub_situation_agent(monkeypatch, agent)
        assert await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS) is None
        assert consult.updates == [] and main.updates == []

    async def test_prune_after_inject(self, monkeypatch):
        """注入后 supervisor-consult 侧滑窗被调（limit=60，与值班员对话轮
        共享）：state 超限时补一条 RemoveMessage 更新按完整轮删。"""
        consult = FakeAgent()
        _stub_consult(monkeypatch, consult)
        msgs = []
        for i in range(40):  # 80 条 > 上限 60 → 删 10 轮对话对
            msgs.extend((HumanMessage(content=f"q{i}", id=f"h{i}"),
                         AIMessage(content=f"a{i}", id=f"ai{i}")))
        main = FakeAgent(state_messages=msgs)
        _stub_main_agent(monkeypatch, main)
        agent = FakeAgent(reply_text=_CARD_JSON)
        _stub_situation_agent(monkeypatch, agent)
        r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
        assert r is not None
        # 第一次 = 注入消息对（带系统回写标记）；第二次 = 滑窗按完整轮删
        assert len(main.updates) == 2
        inject_msgs = main.updates[0][1]["messages"]
        prune_msgs = main.updates[1][1]["messages"]
        assert isinstance(inject_msgs[0], HumanMessage)
        assert inject_msgs[0].additional_kwargs.get("ba_system_writeback") is True
        assert all(isinstance(m, RemoveMessage) for m in prune_msgs)
        assert len(prune_msgs) == 20  # 80-60


# ============ 截断 / 单例缓存 ============


async def test_overlong_synthesis_text_truncated_240(monkeypatch, _no_writeback):
    long_json = '{"headline": "h", "synthesis_text": "%s"}' % ("长" * 300)
    agent = FakeAgent(reply_text=long_json)
    _stub_situation_agent(monkeypatch, agent)
    r = await sit.ainvoke_situation_agent(_MATRIX, _SYNTHESIS)
    assert len(r["synthesis_text"]) == 240


class TestSingleton:
    async def test_singleton_cached(self, monkeypatch):
        calls = []

        async def fake_cp(ns):
            assert ns == "situation"
            return None

        def fake_create(**kw):
            calls.append(kw.get("name"))
            return FakeAgent()

        monkeypatch.setattr(sit, "get_subagent_checkpointer", fake_cp)
        monkeypatch.setattr(sit, "create_agent", fake_create)
        a1 = await sit.get_situation_agent()
        a2 = await sit.get_situation_agent()
        assert a1 is a2
        assert calls == ["situation_agent"]

    async def test_build_failure_raises(self, monkeypatch):
        async def boom(ns):
            raise RuntimeError("Redis 挂了")

        monkeypatch.setattr(sit, "get_subagent_checkpointer", boom)
        with pytest.raises(RuntimeError):
            await sit.get_situation_agent()
        # 失败不缓存单例（下次重建）
        assert sit._agent is None
