"""方案生成智能体（coa_agent/agent.py，跨次推演记忆结构化）单测：prompt
契约（schema + 记忆段）/ 输出契约校验（_parse_plan_output 防御链）/ 单例
缓存 / checkpointer 接线 / ainvoke 降级链（构建/LLM/超时/校验拒 →
PlanAgentError，service 层回退算子链）/ 成功轮记忆滑窗。

纯内存（FakeAgent monkeypatch，不触 Redis/LLM）。
"""
from __future__ import annotations

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.subagent.coa_agent import agent as agent_mod
from app.agent.subagent.coa_agent.agent import (
    PLAN_AGENT_THREAD_ID,
    _parse_plan_output,
    reset_plan_agent,
)
from app.agent.subagent.coa_agent.exceptions import PlanAgentError
from app.agent.subagent.coa_agent.prompts import (
    PLAN_AGENT_NAME,
    PLAN_AGENT_SYSTEM_PROMPT,
)
from app.agent.subagent.coa_agent.schemas import AgentPlanOutput, plan_schema_json
from app.core.config import settings

pytestmark = pytest.mark.no_db_reset

# AgentPlanOutput 合法最小输出（五键齐全；schemas 契约见 plan_schema_json）
VALID_PLAN = {
    "summary": {"globalThreatLevel": "high", "globalLevelLabel": "重要",
                "nTargets": 1, "nIntercepted": 1, "nMonitored": 0,
                "nConstrained": 0, "nSkipped": 0},
    "targetPlans": [
        {"uuid": "T-17", "intentLabel": "对抗活动", "threatLevel": "high",
         "threatLevelLabel": "重要", "threatIndex": 0.82,
         "policyNote": "梯次拦截", "monitorOnly": False,
         "softKill": None, "interceptLayers": [], "actions": []},
    ],
    "timeline": [],
    "resourceUsage": [],
    "planText": "一、态势综述：……\n二、逐目标处置策略：……",
}


def _valid_json() -> str:
    return json.dumps(VALID_PLAN, ensure_ascii=False)


class FakeAgent:
    def __init__(self, reply_text: str = "ok"):
        self.reply_text = reply_text
        self.config_seen = None
        self.messages_seen = None

    async def ainvoke(self, messages, config):
        self.config_seen = config
        self.messages_seen = messages
        return {"messages": [AIMessage(content=self.reply_text)]}


@pytest.fixture(autouse=True)
def _reset():
    reset_plan_agent()
    yield
    reset_plan_agent()


# ============ prompt 契约（schema 单一真相源嵌入） ============


class TestPrompt:
    def test_prompt_contract(self):
        p = PLAN_AGENT_SYSTEM_PROMPT
        assert PLAN_AGENT_NAME == "plan_agent"
        # 角色（方案席）+ 八段材料说明
        assert "方案生成智能体" in p
        for section in ("防御知识图谱", "想定上下文", "目标航迹", "意图研判结果",
                        "威胁评估结果", "值班员处置指令", "处置约束", "处置目标"):
            assert section in p, section
        # 铁律：装备/能力只能取自知识库 / 研判数字原值 / 纯 JSON 禁围栏
        assert "禁止编造" in p and "原值" in p and "禁止 markdown 围栏" in p
        assert "不得超" in p or "不得超过" in p  # 资源审计 used ≤ magazine

    def test_memory_section_in_prompt(self):
        """记忆段：连贯性取材 + 当轮材料优先 + 无记忆禁编造。"""
        p = PLAN_AGENT_SYSTEM_PROMPT
        assert "方案推演记忆" in p
        assert "以当轮材料为准" in p
        assert "禁止编造历史方案" in p
        # 铁律：禁照抄失效研判数字（记忆仅连贯性参考）
        assert "禁止照抄已失效的研判数字" in p

    def test_schema_embedded_in_prompt(self):
        """schema JSON 由 AgentPlanOutput 自动生成嵌入（永不漂移）。"""
        assert plan_schema_json() in PLAN_AGENT_SYSTEM_PROMPT
        # 关键字段规范随 schema 嵌入（description 生效证据）
        assert "targetPlans" in PLAN_AGENT_SYSTEM_PROMPT
        assert "resourceUsage" in PLAN_AGENT_SYSTEM_PROMPT


# ============ _parse_plan_output（防御链：剥围栏→loads→正则回退→校验） ============


class TestParsePlanOutput:
    def test_plain_json(self):
        out = _parse_plan_output(_valid_json())
        assert isinstance(out, AgentPlanOutput)
        assert out.targetPlans[0].uuid == "T-17"

    def test_fenced_json_stripped(self):
        text = f"```json\n{_valid_json()}\n```"
        assert _parse_plan_output(text).planText == VALID_PLAN["planText"]

    def test_regex_fallback_extracts_object(self):
        """LLM 违规带前言后语：正则回退提取首个 {...} 整包。"""
        text = f"好的，方案如下：\n{_valid_json()}\n以上请查收。"
        assert _parse_plan_output(text).summary.nTargets == 1

    def test_empty_text_rejected(self):
        with pytest.raises(PlanAgentError):
            _parse_plan_output("   \n  ")

    def test_non_json_rejected(self):
        with pytest.raises(PlanAgentError):
            _parse_plan_output("这是方案全文，不是 JSON")

    def test_non_object_rejected(self):
        with pytest.raises(PlanAgentError):
            _parse_plan_output(json.dumps([VALID_PLAN]))

    def test_missing_key_rejected(self):
        """缺键（如 timeline）→ 整包拒绝不部分采纳。"""
        bad = {k: v for k, v in VALID_PLAN.items() if k != "timeline"}
        with pytest.raises(PlanAgentError):
            _parse_plan_output(json.dumps(bad))

    def test_empty_target_plans_rejected(self):
        bad = dict(VALID_PLAN, targetPlans=[])
        with pytest.raises(PlanAgentError):
            _parse_plan_output(json.dumps(bad))

    def test_layer_out_of_range_rejected(self):
        bad = json.loads(_valid_json())
        bad["targetPlans"][0]["interceptLayers"] = [
            {"unitUid": "U-01", "unitName": "艇", "unitKind": "hard",
             "unitAsset": "要地", "capability": "拦截", "layer": 4,
             "layerName": "越界", "pkEffective": 0.5},
        ]
        with pytest.raises(PlanAgentError):
            _parse_plan_output(json.dumps(bad))

    def test_threat_index_out_of_range_rejected(self):
        bad = json.loads(_valid_json())
        bad["targetPlans"][0]["threatIndex"] = 1.5
        with pytest.raises(PlanAgentError):
            _parse_plan_output(json.dumps(bad))


# ============ 单例缓存 ============


class TestSingleton:
    async def test_singleton_cached(self, monkeypatch):
        calls = []

        async def fake_build():
            calls.append(1)
            return FakeAgent()

        monkeypatch.setattr(agent_mod, "_build_plan_agent", fake_build)
        a1 = await agent_mod.get_plan_agent()
        a2 = await agent_mod.get_plan_agent()
        assert a1 is a2 and len(calls) == 1


# ============ checkpointer 接线（saver 工厂 → create_agent） ============


class TestBuild:
    async def test_checkpointer_wired(self, monkeypatch):
        """saver 工厂（namespace="plan"）返回值直传 create_agent。"""
        sentinel = object()
        seen: dict = {}

        def fake_create_agent(**kwargs):
            seen.update(kwargs)
            return object()

        async def fake_saver(name):
            assert name == "plan"
            return sentinel

        monkeypatch.setattr(agent_mod, "create_agent", fake_create_agent)
        monkeypatch.setattr(agent_mod, "get_subagent_checkpointer", fake_saver)
        await agent_mod.get_plan_agent()
        assert seen["checkpointer"] is sentinel

    async def test_checkpointer_none_stateless(self, monkeypatch):
        """工厂返 None（禁用/Redis 故障）→ 无状态构建照常（不抛）。"""
        seen: dict = {}

        def fake_create_agent(**kwargs):
            seen.update(kwargs)
            return object()

        async def fake_saver(name):
            return None

        monkeypatch.setattr(agent_mod, "create_agent", fake_create_agent)
        monkeypatch.setattr(agent_mod, "get_subagent_checkpointer", fake_saver)
        await agent_mod.get_plan_agent()
        assert seen["checkpointer"] is None

    def test_thread_id_constant(self):
        assert PLAN_AGENT_THREAD_ID == "plan-auto"
        assert ":" not in PLAN_AGENT_THREAD_ID  # 无冒号铁律（Windows 文件名）
        cfg = agent_mod._agent_config()
        assert cfg["configurable"]["thread_id"] == PLAN_AGENT_THREAD_ID


# ============ ainvoke（成功/降级链全转 PlanAgentError） ============


class TestAinvoke:
    async def test_success_returns_validated_output(self, monkeypatch):
        fake = FakeAgent(reply_text=_valid_json())
        monkeypatch.setattr(agent_mod, "_agent", fake)

        async def noop_prune(agent, thread_id, limit=None):
            pass

        monkeypatch.setattr(agent_mod, "prune_thread_memory", noop_prune)
        out = await agent_mod.ainvoke_plan_agent("八段材料")
        assert isinstance(out, AgentPlanOutput) and out.summary.nTargets == 1
        # 单条 HumanMessage 携材料；config 携记忆 thread（plan-auto）
        msg = fake.messages_seen["messages"][0]
        assert isinstance(msg, HumanMessage) and msg.content == "八段材料"
        assert fake.config_seen["configurable"]["thread_id"] == PLAN_AGENT_THREAD_ID
        assert fake.config_seen["recursion_limit"] == 4

    async def test_empty_answer_raises(self, monkeypatch):
        monkeypatch.setattr(
            agent_mod, "_agent", FakeAgent(reply_text="  ")
        )
        with pytest.raises(PlanAgentError):
            await agent_mod.ainvoke_plan_agent("材料")

    async def test_llm_failure_wrapped(self, monkeypatch):
        class BoomAgent:
            async def ainvoke(self, messages, config):
                raise TimeoutError("llm 挂了")

        monkeypatch.setattr(agent_mod, "_agent", BoomAgent())
        with pytest.raises(PlanAgentError):
            await agent_mod.ainvoke_plan_agent("材料")

    async def test_invalid_output_raises(self, monkeypatch):
        """LLM 返回垃圾文本 → 校验拒抛 PlanAgentError（service 回退算子链）。"""
        monkeypatch.setattr(
            agent_mod, "_agent", FakeAgent(reply_text="我认为应当梯次拦截……")
        )
        with pytest.raises(PlanAgentError):
            await agent_mod.ainvoke_plan_agent("材料")


# ============ 记忆滑窗（成功轮裁剪 / 失败轮不动） ============


class TestMemoryPrune:
    @staticmethod
    def _install_prune_spy(monkeypatch) -> list:
        calls: list = []

        async def spy(agent, thread_id, limit=None):
            calls.append((thread_id, limit))

        monkeypatch.setattr(agent_mod, "prune_thread_memory", spy)
        return calls

    async def test_success_prunes_memory(self, monkeypatch):
        """成功轮：按 coa_agent_memory_max_messages 裁剪 plan-auto thread。"""
        monkeypatch.setattr(
            agent_mod, "_agent", FakeAgent(reply_text=_valid_json())
        )
        calls = self._install_prune_spy(monkeypatch)
        await agent_mod.ainvoke_plan_agent("八段材料")
        assert calls == [(
            PLAN_AGENT_THREAD_ID,
            settings.coa_agent_memory_max_messages,
        )]

    async def test_failed_round_not_pruned(self, monkeypatch):
        """校验拒轮不裁剪（超窗由下次成功轮兜底）。"""
        monkeypatch.setattr(
            agent_mod, "_agent", FakeAgent(reply_text="非 JSON 垃圾输出")
        )
        calls = self._install_prune_spy(monkeypatch)
        with pytest.raises(PlanAgentError):
            await agent_mod.ainvoke_plan_agent("材料")
        assert calls == []
