"""方案生成智能体（coa_agent）单测：prompt 契约 / 单例缓存 / 结构化解析链 /
generate_coa @tool（成功/卡不存在/窗口过期/部分过期/算子不可达）/
generate_and_dispatch 五态（查不到 / 成功帧+回填 / LLM 失败 / 推送失败 /
DB 故障）+ 智能体结构化输出入库与帧透传 / 并发去重 / route_to_coa。

纯内存（service/tools 命名空间 mock，不触 MySQL/Redis/LLM/HTTP）。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.agent.subagent.coa_agent import agent as agent_mod
from app.agent.subagent.coa_agent import service as svc
from app.agent.subagent.coa_agent import tools as tools_mod
from app.agent.subagent.coa_agent.agent import reset_coa_agent
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.subagent.coa_agent.prompts import COA_AGENT_SYSTEM_PROMPT
from app.c2 import client as c2_mod

pytestmark = pytest.mark.no_db_reset

SID = "37"
PLAN_TEXT = (
    "## 态势综述\n全域威胁「严重」。\n\n## 逐目标策略与分配\n### T-17\n- VHF 通告驱离\n"
    "### T-21\n- 光电侦察取证\n\n## 统一步调时间线\n- t+60s 软杀伤先行\n\n"
    "## 资源占用与审计\n- 海巡3102 消耗弹药 1/2\n方案须经值班指挥员确认（ROE）"
)
COA_MD = "## 态势综述\n全域威胁「严重」。\n\n## 逐目标策略与分配\n### T-17\n- VHF 通告驱离（值班员指令：保持 500 米距离）"

CARD = {
    "situation_id": SID,
    "priority": "P0",
    "headline": "T-17 越核心禁区，威胁升至高危",
    "generated_at": "2026-10-13T15:00:00+08:00",
    "targets": [
        {
            "tid": "T-17", "name": "不明导弹艇", "type": "missile_boat",
            "type_label": "导弹艇", "iff": "hostile", "intent_label": "对抗活动",
            "intent_confidence": 0.86, "threat_index": 0.82,
            "threat_level": "severe", "threat_level_label": "严重",
            "position": {"x": 1.0, "y": 2.0, "lon": 121.63, "lat": 31.21,
                         "speed": 72.0, "heading": 300.0},
            "domain": "surface", "status": "ok",
        },
        {
            "tid": "T-21", "name": "近海测量船", "type": "survey_ship",
            "type_label": "测量船", "iff": "unknown", "intent_label": "可疑活动",
            "intent_confidence": 0.6, "threat_index": 0.30,
            "threat_level": "low", "threat_level_label": "低",
            "position": None, "domain": "surface", "status": "ok",
        },
    ],
    "synthesis": {
        "global_threat_level": "severe", "global_level_label": "严重",
        "text": "全域威胁抬升", "main_attack_text": "东侧不明快艇高速抵近",
        "priority_order": ["T-17", "T-21"],
    },
    "degraded_targets": ["T-21"],
}

# build_target_schema 重建出的 TargetSchema（tools 命名空间 mock 用）
SCHEMA_T17 = {
    "id": "T-17", "name": "不明导弹艇", "type": "missile_boat",
    "iff": "hostile", "rcs": 0.4,
    "track": [{"t": 1, "x": 1.0, "y": 2.0, "alt": 0.0, "speed": 0.02}] * 2,
}

# af_assess_situation 返回体（回灌链用：target_summaries 携带 intent/threat）
SITUATION_RESULT = {
    "global_threat_level": "severe", "global_level_label": "严重",
    "target_summaries": [
        {"tid": "T-17",
         "intent": {"primary_intent": "confrontation", "primary_label": "对抗活动",
                    "confidence": 0.86, "ambiguous": False, "betp": {}, "uncertainty": 0.1},
         "threat": {"threat_index": 0.82, "threat_level": "severe", "level_label": "严重",
                    "primary_asset": "指挥中心"}},
    ],
}

# af_plan_generation 返回体（operator PlanGenerationOutput 2026-11 规范 v2
# 契约；plan_text 应被工具层剔除——LLM 直接在结构化底稿上调整）
OPERATOR_RESULT = {
    "summary": {"n_targets": 2, "n_intercepted": 1, "n_monitored": 1,
                "n_constrained": 0, "n_skipped": 0,
                "global_threat_level": "severe", "global_level_label": "严重",
                "graph_nodes": 8, "graph_edges": 6},
    "target_plans": [
        {
            "tid": "T-17", "name": "不明导弹艇", "intent_label": "对抗活动",
            "threat_index": 0.82, "threat_level_label": "严重", "tcpa_s": 600.0,
            "policy_note": "包夹管控", "monitor_only": False, "skip_reason": None,
            "soft_kill": {"unit_uid": "U-01", "unit_name": "海警执法艇",
                          "unit_kind": "hard", "unit_asset": "母港A",
                          "capability": "VHF双语通告", "layer": 0,
                          "layer_name": "软杀伤先导", "pk_effective": 0.5,
                          "distance_km": 4.2, "launch_t_s": 30.0,
                          "intercept_t_s": 30.0, "feasible": True, "reason": ""},
            "intercept_layers": [
                {"unit_uid": "U-03", "unit_name": "无人拦截艇",
                 "unit_kind": "hard", "unit_asset": "母港A",
                 "capability": "航线封堵拦截", "layer": 2,
                 "layer_name": "第2层·中程", "pk_effective": 0.75,
                 "distance_km": 6.5, "launch_t_s": 60.0,
                 "intercept_t_s": 300.0, "feasible": True, "reason": ""},
            ],
            "cumulative_pk": 0.875,
            "actions": [{"t_offset_s": 30, "actor": "海警执法艇",
                         "action": "VHF双语通告开机（对T-17，预计效果50%）"}],
        }
    ],
    "timeline": [{"tid": "T-17", "t_offset_s": 60, "actor": "无人拦截艇",
                  "action": "第2层·中程·航线封堵拦截发射（T+300s 预计拦截，有效杀伤概率75%）"}],
    "resource_usage": [{"uid": "U-03", "name": "无人拦截艇", "kind": "hard",
                        "asset": "母港A", "used": 1, "magazine": 4}],
    "plan_text": PLAN_TEXT,
}

# 智能体结构化输出（CoaStructuredOutput.model_dump 契约样本）
STRUCTURED_OUT = {
    "overview": "底稿包夹管控；采纳值班员指令保持 500 米距离。",
    "summary": {"n_targets": 2},
    "target_plans": [
        {"tid": "T-17", "tactics": "VHF通告驱离+双艇协同管控",
         "soft_kills": [], "intercept_layers": [], "actions": [],
         "monitor_only": False, "policy_note": "", "skip_reason": None},
    ],
    "timeline": [],
    "resource_usage": [],
}

# aget_knowledge 返回体样本（service 层 _knowledge_md 格式化源；2026-11 规范 v2 字典结构）
KNOWLEDGE = {
    "units": [{"uid": "U-01", "name": "海警执法艇", "kind": "hard", "domain": "surface",
               "asset": "母港A", "capabilities": ["VHF双语通告", "登临检查"],
               "range_km": 12.0, "reaction_s": 120.0, "intercept_speed_mps": 12.0,
               "magazine": 4, "simultaneous": 2}],
    "capabilities": {
        "VHF双语通告": {"label": "VHF双语通告", "engages": ["armed_fishing", "merchant"],
                        "pk": 0.5, "soft": True, "layer": 0},
        "登临检查": {"label": "登临检查", "engages": ["armed_fishing"],
                     "pk": 0.9, "soft": False, "layer": 3},
    },
    "feature_rules": {"低空掠海": {"label": "低空掠海高速突击",
                                   "degrade": {"航线封堵拦截": 0.8}}},
    "intent_policies": {"confrontation": {"intercept": True, "soft": True,
                                          "monitor": True, "note": "全面拦截+登临检查"}},
}


class FakeAgent:
    def __init__(self):
        self.updates: list[tuple[dict, str]] = []
        self.state_messages = []

    async def aget_state(self, config):
        class _Snap:
            values = {"messages": list(self.state_messages)}
        return _Snap()

    async def aupdate_state(self, config, values, as_node):
        self.updates.append((values, as_node))


@pytest.fixture(autouse=True)
def _reset():
    reset_coa_agent()
    yield
    reset_coa_agent()


# ============ prompt 契约 ============


class TestPrompt:
    def test_prompt_contract(self):
        p = COA_AGENT_SYSTEM_PROMPT
        # 记忆使用（常驻参谋席）
        assert "历次" in p and "处置沿革" in p
        # 工具使用（必调 + 结构化底稿 + 禁编造）
        assert "generate_coa" in p and "底稿" in p and "禁止编造" in p
        assert "梯次" in p  # plan_generation 知识图谱分层梯次防御语义
        # 输出契约 schema 嵌入（CoaStructuredOutput 单一真相源）
        assert '"overview"' in p and '"tactics"' in p and '"target_plans"' in p
        assert "只输出一个 JSON 代码块" in p
        # 值班员指令/约束最高优先级（与算子底稿冲突以指令为准）
        assert "最高优先级" in p and "以指令和约束为准" in p
        # 战术库选取铁律（tactics 字段来源约束）
        assert "【战术库】" in p and "tactics" in p
        # 弹药上限铁律
        assert "magazine" in p


# ============ 单例缓存 ============


class TestSingleton:
    async def test_singleton_cached(self, monkeypatch):
        calls = []

        async def fake_build():
            calls.append(1)
            return FakeAgent()

        monkeypatch.setattr(agent_mod, "_build_coa_agent", fake_build)
        a1 = await agent_mod.get_coa_agent()
        a2 = await agent_mod.get_coa_agent()
        assert a1 is a2 and len(calls) == 1

    async def test_thread_id_no_colon(self):
        # 无冒号铁律（chat history 文件名兼容）
        assert ":" not in agent_mod.COA_AGENT_THREAD_ID


# ============ 结构化输出解析链（剥围栏→loads→正则提块→validate） ============

_VALID_OBJ = {"overview": "综述", "target_plans": [{"tid": "T-17"}]}


class TestParseStructured:
    def test_plain_json(self):
        out = agent_mod._parse_structured(json.dumps(_VALID_OBJ, ensure_ascii=False))
        assert out is not None and out.overview == "综述"

    def test_fenced_json(self):
        text = f"```json\n{json.dumps(_VALID_OBJ, ensure_ascii=False)}\n```"
        out = agent_mod._parse_structured(text)
        assert out is not None and out.target_plans[0].tid == "T-17"

    def test_json_embedded_in_text(self):
        """loads 失败后正则提取首个大括号块再 loads。"""
        text = f"方案如下：\n{json.dumps(_VALID_OBJ, ensure_ascii=False)}\n以上。"
        out = agent_mod._parse_structured(text)
        assert out is not None and out.overview == "综述"

    def test_invalid_json_returns_none(self):
        assert agent_mod._parse_structured("这不是 JSON") is None

    def test_non_dict_json_returns_none(self):
        assert agent_mod._parse_structured("[1, 2, 3]") is None

    def test_contract_violation_returns_none(self):
        """target_plan 缺 tid 必填字段 → 契约校验失败 → None（降级 md-only）。"""
        assert agent_mod._parse_structured('{"overview": "x", "target_plans": [{}]}') is None


# ============ generate_coa @tool ============


def _install_tool_mocks(monkeypatch, *, card="unset", schemas=None, result=None, exc=None,
                        situation_exc=None):
    """mock tools 命名空间（查卡 / 重建窗口目标 / 态势回灌 / plan_generation）。

    card："unset"→CARD；None→查不到；Exception→DB 故障。
    schemas：{tid: schema|None}（build_target_schema 按卡内 targets 逐个调用）。
    situation_exc：af_assess_situation 抛错（回灌降级路径——plan 内部自算）。
    """
    calls = {"plan": [], "situation": []}
    the_card = CARD if card == "unset" else card

    async def fake_get(sid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_build(tid):
        if schemas is None:
            return dict(SCHEMA_T17, id=tid)
        return schemas.get(tid)

    async def fake_situation(schemas_, scenario):
        calls["situation"].append({"targets": len(schemas_)})
        if situation_exc:
            raise situation_exc
        return SITUATION_RESULT

    async def fake_plan(targets, scenario, knowledge, intent_results=None,
                        threat_results=None):
        calls["plan"].append({"targets": len(targets),
                              "scenario_name": scenario.get("name"),
                              "knowledge_units": len(knowledge.get("units") or []),
                              "intent_results": intent_results,
                              "threat_results": threat_results})
        if exc:
            raise exc
        return result if result is not None else OPERATOR_RESULT

    monkeypatch.setattr(tools_mod, "get_card_by_uuid", fake_get)
    monkeypatch.setattr(tools_mod, "build_target_schema", fake_build)
    monkeypatch.setattr(tools_mod, "af_assess_situation", fake_situation)
    monkeypatch.setattr(tools_mod, "af_plan_generation", fake_plan)
    return calls


class TestGenerateCoaTool:
    async def test_success_returns_structured_draft(self, monkeypatch):
        calls = _install_tool_mocks(monkeypatch)
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        payload = json.loads(out)
        # 结构化底稿四键（plan_text 剔除——LLM 直接在底稿上调整）
        assert set(payload) == {"summary", "target_plans", "timeline", "resource_usage"}
        assert payload["target_plans"][0]["tid"] == "T-17"
        assert calls["plan"][0]["targets"] == 2  # 卡内两目标全部重建
        assert calls["plan"][0]["knowledge_units"] > 0  # 知识库由 backend 传入

    async def test_card_not_found(self, monkeypatch):
        _install_tool_mocks(monkeypatch, card=None)
        out = await tools_mod.generate_coa.ainvoke({"situation_id": "99"})
        assert out.startswith("⚠️") and "不存在" in out

    async def test_card_query_failure(self, monkeypatch):
        _install_tool_mocks(monkeypatch, card=RuntimeError("mysql down"))
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "查询失败" in out

    async def test_window_all_expired(self, monkeypatch):
        """全部目标窗口过期（<2 点）→ 无法重建算子输入。"""
        _install_tool_mocks(monkeypatch, schemas={"T-17": None, "T-21": None})
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "窗口已过期" in out

    async def test_window_partial_expired_prefixes_warning(self, monkeypatch):
        """部分目标过期：照常生成，底稿前附告警行且该目标不进算子。"""
        calls = _install_tool_mocks(
            monkeypatch, schemas={"T-17": SCHEMA_T17, "T-21": None}
        )
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        prefix, _, draft = out.partition("\n\n")
        assert prefix.startswith("（注意：T-21")
        payload = json.loads(draft)
        assert len(payload["target_plans"]) == 1  # 仅在窗目标
        assert calls["plan"][0]["targets"] == 1

    async def test_operator_down_returns_warning(self, monkeypatch):
        from app.agent.tool._shared.exceptions import OperatorTimeoutError
        _install_tool_mocks(monkeypatch, exc=OperatorTimeoutError("重试耗尽"))
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "算子" in out

    async def test_empty_target_plans_returns_warning(self, monkeypatch):
        _install_tool_mocks(monkeypatch, result={"summary": {}, "target_plans": []})
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "未返回逐目标方案" in out


# ============ 帧组装（纯函数） ============


class TestEnvelopeBuilders:
    def test_card_summary_target_keys_exact(self):
        s = svc._card_summary(CARD)
        assert s["priority"] == "P0" and s["headline"] == CARD["headline"]
        assert s["generated_at"] == CARD["generated_at"]
        # reason 已永久删除（摘要四字段：priority/headline/generated_at/targets）
        assert "reason" not in s
        assert {t["tid"] for t in s["targets"]} == {"T-17", "T-21"}
        assert set(s["targets"][0]) == {
            "tid", "name", "iff", "intent_label", "threat_index", "threat_level_label",
        }
        assert s["targets"][0]["threat_index"] == 0.82

    def test_situation_md_renders_new_fields(self):
        md = svc._situation_md(CARD)
        assert SID in md and "研判降级" in md  # degraded 提示
        assert "严重" in md  # global_level_label
        assert "T-17" in md and "对抗活动" in md and "0.82" in md
        # 工具调用指令（situation_id 提取锚点）
        assert "generate_coa" in md and SID in md
        assert "值班员处置指令" not in md  # 无指令时无该段

    def test_situation_md_with_suggestion(self):
        sug = "派艇前出查证，保持 500 米安全距离"
        md = svc._situation_md(CARD, sug)
        assert "值班员处置指令" in md and sug in md
        assert "generate_coa" in md

    def test_situation_md_with_suggestion_and_constraints(self):
        """指令段→约束段顺序；约束原文注入。"""
        sug, cons = "派艇前出查证", "夜间不开探照灯"
        md = svc._situation_md(CARD, sug, cons)
        assert "值班员处置约束" in md and cons in md
        assert md.index("值班员处置指令") < md.index("值班员处置约束")

    def test_situation_md_constraints_only(self):
        """仅约束无指令：只有约束段（指令段不出现）。"""
        md = svc._situation_md(CARD, "", "夜间不开探照灯")
        assert "值班员处置约束" in md and "夜间不开探照灯" in md
        assert "值班员处置指令" not in md


# ============ generate_and_dispatch：五态 + 并发去重 ============


def _install_service_mocks(monkeypatch, *, card="unset", invoke="ok", fail_publish=False):
    """mock service 命名空间（get_card_by_uuid / update_coa / c2 推送 /
    invoke_coa_agent / aget_knowledge / get_coa_record）。

    card："unset"→CARD；None→查不到；Exception→DB 故障。
    invoke："ok"→(COA_MD, None)（解析失败降级）；Exception→抛；
    callable→自定义 async（签名 (md, knowledge_md)）。
    fail_publish：推送返 False（c2 客户端永不抛，失败以返回值承载）。
    """
    published = []
    updates = []

    the_card = CARD if card == "unset" else card

    async def fake_get(sid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_update(sid, md, structured=None):
        updates.append((sid, md, structured))
        return True

    async def fake_push(envelope):
        if fail_publish:
            return False
        published.append(dict(envelope))
        return True

    if invoke == "ok":
        async def fake_invoke(md, knowledge_md=""):
            return COA_MD, None
    elif isinstance(invoke, Exception):
        async def fake_invoke(md, knowledge_md=""):
            raise CoaAgentError(f"invoke failed: {invoke}")
    else:
        fake_invoke = invoke

    async def fake_knowledge():
        return KNOWLEDGE

    async def fake_record(sid):
        return None

    monkeypatch.setattr(svc, "get_card_by_uuid", fake_get)
    monkeypatch.setattr(svc, "update_coa", fake_update)
    monkeypatch.setattr(c2_mod, "push_coa_result", fake_push)
    monkeypatch.setattr(svc, "invoke_coa_agent", fake_invoke)
    monkeypatch.setattr(svc, "aget_knowledge", fake_knowledge)
    monkeypatch.setattr(svc, "get_coa_record", fake_record)
    return published, updates


class TestGenerateAndDispatch:
    async def test_not_found_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, card=None)
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and "不存在" in r
        assert len(published) == 1
        frame = published[0]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame.get("error") and "md" not in frame and "card" not in frame
        assert updates == []  # 未回填

    async def test_success_publishes_frame_with_card_summary(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(SID)
        assert r == COA_MD
        # 回填（方案与态势关联；structured=None——默认 mock 解析失败降级）
        assert updates == [(SID, COA_MD, None)]
        # 帧：md + 关联态势卡摘要（后端组装）+ structured/override 字段
        frame = published[0]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame["md"] == COA_MD
        assert frame["card"]["headline"] == CARD["headline"]
        assert {t["tid"] for t in frame["card"]["targets"]} == {"T-17", "T-21"}
        assert frame["structured"] is None and frame["override"] is None
        assert frame["source"] == "generate"  # 新生成帧 → 前端自动弹框

    async def test_suggestion_injected_into_agent_prompt(self, monkeypatch):
        """指令/约束注入态势摘要 + 知识库实时注入第二参（both 传 invoke）。"""
        received = []

        async def capture_invoke(md, knowledge_md=""):
            received.append((md, knowledge_md))
            return COA_MD, None

        _install_service_mocks(monkeypatch, invoke=capture_invoke)
        sug, cons = "派艇前出查证，保持 500 米安全距离", "夜间不开探照灯"
        r = await svc.generate_and_dispatch(SID, sug, cons)
        assert r == COA_MD
        assert len(received) == 1
        md, knowledge_md = received[0]
        assert "值班员处置指令" in md and sug in md
        assert "值班员处置约束" in md and cons in md
        # 知识库条目式格式化注入（装备/能力事实源）
        assert "【防御知识库】" in knowledge_md and "海警执法艇" in knowledge_md
        assert "VHF双语通告" in knowledge_md and "低空掠海" in knowledge_md

    async def test_empty_suggestion_generates_plainly(self, monkeypatch):
        """留空兼容：不注入指令/约束段，按态势数据直接生成。"""
        received = []

        async def capture_invoke(md, knowledge_md=""):
            received.append(md)
            return COA_MD, None

        _install_service_mocks(monkeypatch, invoke=capture_invoke)
        r = await svc.generate_and_dispatch(SID, "", "")
        assert r == COA_MD
        assert "值班员处置指令" not in received[0]
        assert "值班员处置约束" not in received[0]

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, invoke=RuntimeError("LLM 超时"))
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and "方案生成失败" in r
        frame = published[0]
        assert frame["type"] == "coa_result" and frame.get("error")

    async def test_publish_failure_returns_md_anyway(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, fail_publish=True)
        r = await svc.generate_and_dispatch(SID)  # 不抛
        assert r == COA_MD
        assert updates == [(SID, COA_MD, None)]  # 回填先于 publish，不受影响

    async def test_db_failure_degrades(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, card=RuntimeError("mysql down"))
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and published[0].get("error")


class TestStructuredSnapshot:
    """智能体结构化输出链：structured 入库 + override 随帧透传 + 解析失败降级。"""

    async def test_agent_structured_in_frame(self, monkeypatch):
        """智能体输出结构化 → 回填入库 + structured/override 随帧透传。"""
        override_out = {"target_plans": [{"tid": "T-17", "intercept_layers": [], "actions": []}]}

        async def fake_invoke(md, knowledge_md=""):
            return STRUCTURED_OUT["overview"], STRUCTURED_OUT

        async def fake_record(sid):
            return {
                "situation_id": sid, "coa_md": COA_MD,
                "coa_structured_json": STRUCTURED_OUT,
                "coa_override_json": override_out,
                "coa_override_at": None, "card_json": CARD,
            }

        published, updates = _install_service_mocks(monkeypatch, invoke=fake_invoke)
        monkeypatch.setattr(svc, "get_coa_record", fake_record)

        r = await svc.generate_and_dispatch(SID)
        assert r == STRUCTURED_OUT["overview"]  # overview 综述作 md 返回
        assert updates == [(SID, STRUCTURED_OUT["overview"], STRUCTURED_OUT)]
        frame = published[0]
        assert frame["structured"] == STRUCTURED_OUT
        assert frame["override"] == override_out
        assert frame["source"] == "generate"

    async def test_agent_parse_failure_degrades_md_only(self, monkeypatch):
        """解析失败降级 (raw_md, None)：md 主链路正常，structured=None 入库。"""
        raw_md = "方案纯文本叙述（LLM 未按契约输出 JSON）"

        async def fake_invoke(md, knowledge_md=""):
            return raw_md, None

        published, updates = _install_service_mocks(monkeypatch, invoke=fake_invoke)
        r = await svc.generate_and_dispatch(SID)
        assert r == raw_md
        assert updates == [(SID, raw_md, None)]
        frame = published[0]
        assert frame["md"] == raw_md and frame["structured"] is None

    async def test_refresh_override_publishes_full_envelope(self, monkeypatch):
        """PUT 回写后的帧刷新：取整行组装 envelope（md + card + structured + 新 override）。"""
        published = []

        async def fake_push(envelope):
            published.append(dict(envelope))
            return True

        record = {
            "situation_id": SID, "coa_md": COA_MD,
            "coa_structured_json": {"target_plans": []},
            "coa_override_json": {"target_plans": [{"tid": "T-17"}]},
            "coa_override_at": None, "card_json": CARD,
        }

        async def fake_record(sid):
            return record

        monkeypatch.setattr(c2_mod, "push_coa_result", fake_push)
        monkeypatch.setattr(svc, "get_coa_record", fake_record)

        ok = await svc.refresh_override_and_publish(SID)
        assert ok is True
        frame = published[0]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame["md"] == COA_MD
        assert frame["structured"] == {"target_plans": []}
        assert frame["override"] == {"target_plans": [{"tid": "T-17"}]}
        assert frame["source"] == "override"  # 回写刷新帧 → 前端不重弹
        assert frame["card"]["headline"] == CARD["headline"]

    async def test_refresh_override_missing_row(self, monkeypatch):
        """行不存在返 False 不抛（404 语义由 api 层承担）。"""
        async def fake_record(sid):
            return None

        monkeypatch.setattr(svc, "get_coa_record", fake_record)
        assert await svc.refresh_override_and_publish(SID) is False

    async def test_concurrent_second_request_returns_inflight(self, monkeypatch):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_invoke(md, knowledge_md=""):
            started.set()
            await release.wait()
            return COA_MD, None

        published, _ = _install_service_mocks(monkeypatch, invoke=slow_invoke)
        t1 = asyncio.create_task(svc.generate_and_dispatch(SID))
        await asyncio.wait_for(started.wait(), timeout=2)
        # 生成中重复请求 → 直返「生成中」，不重复调算子/LLM
        r2 = await svc.generate_and_dispatch(SID)
        assert "生成中" in r2 and r2.startswith("⚠️") is False
        release.set()
        r1 = await asyncio.wait_for(t1, timeout=2)
        assert r1 == COA_MD
        assert len(published) == 1  # 只有一帧结果


# ============ route_to_coa（主控侧 @tool） ============


class TestRouteToCoa:
    async def test_success_wraps_result(self, monkeypatch):
        async def fake_dispatch(sid, suggestion="", constraints=""):
            assert sid == SID
            return COA_MD

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith(f"[处置方案已生成 · 态势 {SID}]") and COA_MD in out

    async def test_suggestion_and_constraints_passed_through(self, monkeypatch):
        """值班员口头指令/约束经 suggestion/constraints 参数透传到 service。"""
        calls = []

        async def fake_dispatch(sid, suggestion="", constraints=""):
            calls.append((sid, suggestion, constraints))
            return COA_MD

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        sug, cons = "派艇前出查证，保持 500 米安全距离", "夜间不开探照灯"
        out = await tools_mod.route_to_coa.ainvoke(
            {"situation_id": SID, "suggestion": sug, "constraints": cons}
        )
        assert calls == [(SID, sug, cons)]
        assert out.startswith(f"[处置方案已生成 · 态势 {SID}]")

    async def test_warning_passthrough(self, monkeypatch):
        async def fake_dispatch(sid, suggestion="", constraints=""):
            return f"⚠️ 态势 {sid} 不存在或已过期"

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "[处置方案已生成" not in out

    async def test_service_crash_returns_warning(self, monkeypatch):
        async def boom(sid, suggestion="", constraints=""):
            raise RuntimeError("意外崩溃")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️")


# ============ 态势 id 取号（1~999 循环）+ save_card upsert ============


class TestSituationIdAndUpsert:
    """repository 取号 wrap 与 upsert 语句契约（mock session，不触 MySQL）。"""

    @staticmethod
    def _mock_scalar(monkeypatch, max_num):
        from app.situation import repository as repo

        class _FakeSession:
            async def scalar(self, stmt):
                return max_num
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeSession())
        return repo

    async def test_first_id_is_1(self, monkeypatch):
        repo = self._mock_scalar(monkeypatch, None)   # 空表
        assert await repo.new_situation_id() == "1"

    async def test_increment(self, monkeypatch):
        repo = self._mock_scalar(monkeypatch, 42)
        assert await repo.new_situation_id() == "43"

    async def test_wrap_999_to_1(self, monkeypatch):
        # 号池满 → wrap 回 1（配合 upsert 顶替最旧槽位）
        repo = self._mock_scalar(monkeypatch, 999)
        assert await repo.new_situation_id() == "1"

    async def test_save_card_upsert_clears_coa(self, monkeypatch):
        """upsert 语句：ON DUPLICATE KEY UPDATE 覆盖业务字段并置空 coa_md。"""
        from sqlalchemy.dialects import mysql

        from app.situation import repository as repo

        captured = {}

        class _FakeSession:
            async def execute(self, stmt):
                captured["compiled"] = stmt.compile(dialect=mysql.dialect())
            async def commit(self):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeSession())
        await repo.save_card(dict(CARD, headline="顶替卡"))
        compiled = captured["compiled"]
        sql = str(compiled)
        assert "ON DUPLICATE KEY UPDATE" in sql
        # 槽位顶替必须清空旧方案（NULL 走绑定参数，查 params 而非字面量）
        assert compiled.params["coa_md"] is None
        assert compiled.params["coa_generated_at"] is None
        assert compiled.params["headline"] == "顶替卡"  # 业务字段来自新卡
