"""方案生成智能体（coa_agent）单测：prompt 契约 / 单例缓存 / generate_coa
@tool（成功/卡不存在/窗口过期/部分过期/算子不可达）/ generate_and_dispatch
五态（查不到 / 成功帧+回填 / LLM 失败 / publish 失败 / DB 故障）+
并发去重 / route_to_coa。

纯内存（service 命名空间 mock，不触 MySQL/Redis/LLM）。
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
    "reason": "威胁升级并越线",
    "headline": "T-17 越核心禁区，威胁升至高危",
    "generated_at": "2026-10-13T15:00:00+08:00",
    "targets": [
        {
            "tid": "T-17", "name": "不明导弹快艇", "type": "missile_boat",
            "type_label": "导弹快艇", "iff": "hostile", "intent_label": "攻击突防",
            "intent_confidence": 0.86, "threat_index": 0.82,
            "threat_level": "severe", "threat_level_label": "严重",
            "position": {"x": 1.0, "y": 2.0, "lon": 121.63, "lat": 31.21,
                         "speed": 20.0, "heading": 300.0},
            "domain": "surface", "status": "ok",
        },
        {
            "tid": "T-21", "name": "近海渔船", "type": "fishing",
            "type_label": "渔船", "iff": "unknown", "intent_label": "徘徊",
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
    "id": "T-17", "name": "不明导弹快艇", "type": "missile_boat",
    "iff": "hostile", "rcs": 0.4,
    "track": [{"t": 1, "x": 1.0, "y": 2.0, "alt": 0.0, "speed": 20.0}] * 2,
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
        # 工具使用（必调 + 底稿润色 + 禁编造）
        assert "generate_coa" in p and "底稿" in p and "禁止编造" in p
        assert "梯次" in p  # plan_generation 知识图谱分层梯次防御语义
        # 值班员指令采纳 + 约束遵守（人工意图闭环）
        assert "值班员处置指令" in p and "采纳体现" in p
        assert "值班员处置约束" in p and "严格遵守" in p
        # ROE 提示保留
        assert "ROE" in p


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


# ============ generate_coa @tool ============


def _install_tool_mocks(monkeypatch, *, card="unset", schemas=None, result=None, exc=None):
    """mock tools 命名空间（查卡 / 重建窗口目标 / plan_generation）。

    card："unset"→CARD；None→查不到；Exception→DB 故障。
    schemas：{tid: schema|None}（build_target_schema 按卡内 targets 逐个调用）。
    """
    calls = {"plan": []}
    the_card = CARD if card == "unset" else card

    async def fake_get(sid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_build(tid):
        if schemas is None:
            return dict(SCHEMA_T17, id=tid)
        return schemas.get(tid)

    async def fake_plan(targets, scenario, knowledge):
        calls["plan"].append({"targets": len(targets),
                              "scenario_name": scenario.get("name"),
                              "knowledge_units": len(knowledge.get("units") or [])})
        if exc:
            raise exc
        return result if result is not None else {"plan_text": PLAN_TEXT, "summary": {}}

    monkeypatch.setattr(tools_mod, "get_card_by_uuid", fake_get)
    monkeypatch.setattr(tools_mod, "build_target_schema", fake_build)
    monkeypatch.setattr(tools_mod, "af_plan_generation", fake_plan)
    return calls


class TestGenerateCoaTool:
    async def test_success_returns_plan_text(self, monkeypatch):
        calls = _install_tool_mocks(monkeypatch)
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out == PLAN_TEXT  # 底稿原样返回（LLM 在其上润色）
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
        assert out.startswith("（注意：T-21")
        assert PLAN_TEXT in out
        assert calls["plan"][0]["targets"] == 1  # 仅在窗目标

    async def test_operator_down_returns_warning(self, monkeypatch):
        from app.agent.tool._shared.exceptions import OperatorTimeoutError
        _install_tool_mocks(monkeypatch, exc=OperatorTimeoutError("重试耗尽"))
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "算子" in out

    async def test_empty_plan_text_returns_warning(self, monkeypatch):
        _install_tool_mocks(monkeypatch, result={"plan_text": "", "summary": {}})
        out = await tools_mod.generate_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "未返回方案文本" in out


# ============ 帧组装（纯函数） ============


class TestEnvelopeBuilders:
    def test_card_summary_target_keys_exact(self):
        s = svc._card_summary(CARD)
        assert s["priority"] == "P0" and s["headline"] == CARD["headline"]
        assert s["reason"] == CARD["reason"] and s["generated_at"] == CARD["generated_at"]
        assert {t["tid"] for t in s["targets"]} == {"T-17", "T-21"}
        assert set(s["targets"][0]) == {
            "tid", "name", "iff", "intent_label", "threat_index", "threat_level_label",
        }
        assert s["targets"][0]["threat_index"] == 0.82

    def test_situation_md_renders_new_fields(self):
        md = svc._situation_md(CARD)
        assert SID in md and "研判降级" in md  # degraded 提示
        assert "严重" in md  # global_level_label
        assert "T-17" in md and "攻击突防" in md and "0.82" in md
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
    """mock service 命名空间（get_card_by_uuid / update_coa / publish / invoke）。

    card："unset"→CARD；None→查不到；Exception→DB 故障。
    invoke："ok"→COA_MD；Exception→抛；callable→自定义 async。
    """
    published = []
    updates = []

    the_card = CARD if card == "unset" else card

    async def fake_get(sid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_update(sid, md):
        updates.append((sid, md))
        return True

    async def fake_publish(channel, payload):
        if fail_publish:
            raise RuntimeError("redis down")
        published.append((channel, json.loads(payload)))

    if invoke == "ok":
        async def fake_invoke(md):
            return COA_MD
    elif isinstance(invoke, Exception):
        async def fake_invoke(md):
            raise CoaAgentError(f"invoke failed: {invoke}")
    else:
        fake_invoke = invoke

    monkeypatch.setattr(svc, "get_card_by_uuid", fake_get)
    monkeypatch.setattr(svc, "update_coa", fake_update)
    monkeypatch.setattr(svc, "str_redis_client",
                        type("F", (), {"publish": staticmethod(fake_publish)}))
    monkeypatch.setattr(svc, "invoke_coa_agent", fake_invoke)
    return published, updates


class TestGenerateAndDispatch:
    async def test_not_found_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, card=None)
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and "不存在" in r
        assert len(published) == 1
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame.get("error") and "md" not in frame and "card" not in frame
        assert updates == []  # 未回填

    async def test_success_publishes_frame_with_card_summary(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(SID)
        assert r == COA_MD
        # 回填（方案与态势关联）
        assert updates == [(SID, COA_MD)]
        # 帧：md + 关联态势卡摘要（后端组装）
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame["md"] == COA_MD
        assert frame["card"]["headline"] == CARD["headline"]
        assert {t["tid"] for t in frame["card"]["targets"]} == {"T-17", "T-21"}

    async def test_suggestion_injected_into_agent_prompt(self, monkeypatch):
        """值班员指令/约束经 _situation_md 注入智能体态势摘要（invoke 入参含双段）。"""
        received = []

        async def capture_invoke(md):
            received.append(md)
            return COA_MD

        _install_service_mocks(monkeypatch, invoke=capture_invoke)
        sug, cons = "派艇前出查证，保持 500 米安全距离", "夜间不开探照灯"
        r = await svc.generate_and_dispatch(SID, sug, cons)
        assert r == COA_MD
        assert len(received) == 1
        assert "值班员处置指令" in received[0] and sug in received[0]
        assert "值班员处置约束" in received[0] and cons in received[0]

    async def test_empty_suggestion_generates_plainly(self, monkeypatch):
        """留空兼容：不注入指令/约束段，按态势数据直接生成。"""
        received = []

        async def capture_invoke(md):
            received.append(md)
            return COA_MD

        _install_service_mocks(monkeypatch, invoke=capture_invoke)
        r = await svc.generate_and_dispatch(SID, "", "")
        assert r == COA_MD
        assert "值班员处置指令" not in received[0]
        assert "值班员处置约束" not in received[0]

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, invoke=RuntimeError("LLM 超时"))
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and "方案生成失败" in r
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame.get("error")

    async def test_publish_failure_returns_md_anyway(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, fail_publish=True)
        r = await svc.generate_and_dispatch(SID)  # 不抛
        assert r == COA_MD
        assert updates == [(SID, COA_MD)]  # 回填先于 publish，不受影响

    async def test_db_failure_degrades(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, card=RuntimeError("mysql down"))
        r = await svc.generate_and_dispatch(SID)
        assert r.startswith("⚠️") and published[0][1].get("error")

    async def test_concurrent_second_request_returns_inflight(self, monkeypatch):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_invoke(md):
            started.set()
            await release.wait()
            return COA_MD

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
