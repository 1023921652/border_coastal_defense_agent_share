"""方案生成服务（coa_agent，V1.0 直推算子原文版）单测。

润色链（LLM targets-only / 战术库 T01~T12）已随 V1.0 契约整体退役，
本文件锁定新链路：render 序列化 / headline 模板与追加段纯函数 /
generate_and_dispatch 九态（无卡 / 卡无 sid / 全 missing / 部分 missing /
回灌降级 / 算子不可达 / 空方案 / 成功帧+回填 / 推送与回填失败降级）+
in-flight 去重（键=uuid 元组）/ refresh_override / route_to_coa @tool /
威胁跃变自动推方案（_maybe_auto_coa——正向用例归本文件，test_maritime
的 autouse fixture 已将其 no-op 打桩）。

纯内存（service 命名空间 mock，不触 MySQL/Redis/LLM/HTTP）。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.agent.subagent.coa_agent import service as svc
from app.agent.subagent.coa_agent import tools as tools_mod
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.subagent.coa_agent.render import summarize_plan
from app.c2 import client as c2_mod
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset

SID = "37"

# 算子 generate_defense_plan 原文六键（V1.0 7.3 camel 契约）
PLAN = {
    "summary": {"globalThreatLevel": 0.72, "globalLevelLabel": "严重",
                "nTargets": 2, "nIntercepted": 1, "nMonitored": 1,
                "nConstrained": 0, "nSkipped": 0,
                "graphNodes": 5, "graphEdges": 4},
    "targetPlans": [
        {
            "uuid": "T-17", "intentLabel": "攻击突防", "threatIndex": 0.82,
            "threatLevelLabel": "严重", "tcpa": 120.0,
            "policyNote": "双艇梯次拦截，保持 500 米距离",
            "monitorOnly": False, "assigned": True, "skipReason": None,
            "softKill": {"unitName": "光电干扰系统", "capability": "光电干扰",
                         "layerName": "软杀伤", "distance": 1800.0,
                         "launch": 20.0, "pkEffective": 0.6, "feasible": True},
            "interceptLayers": [
                {"unitUid": "UNIT-CG-01", "unitName": "海警执法艇",
                 "capability": "拦截管制", "layer": 2, "layerName": "中程",
                 "pkEffective": 0.78, "distance": 2600.0, "launch": 30.0,
                 "intercept": 120.0, "feasible": True},
            ],
            "cumulativePk": 0.91,
            "actions": [{"tOffsetS": 30, "actor": "海警执法艇",
                         "actorUid": "UNIT-CG-01",
                         "action": "VHF 双语通告驱离", "uuid": "T-17"}],
        },
        {
            "uuid": "T-21", "intentLabel": "正常过境", "threatIndex": 0.30,
            "threatLevelLabel": "低", "tcpa": 600.0, "policyNote": "保持监视",
            "monitorOnly": True, "assigned": False, "skipReason": None,
            "softKill": None, "interceptLayers": [], "cumulativePk": 0.0,
            "actions": [],
        },
    ],
    "timeline": [{"tOffsetS": 30, "uuid": "T-17", "actor": "海警执法艇",
                  "action": "VHF 双语通告驱离"}],
    "resourceUsage": [{"uid": "UNIT-CG-01", "name": "海警执法艇", "kind": "hard",
                       "asset": "值班警戒锚地", "used": 1, "magazine": -1}],
    "planText": "T-17 攻击突防，双艇梯次拦截；T-21 正常过境保持监视。",
}

# af_assess_situation 返回体（回灌链用：targetSummaries 携带 intent/threat 子 dict）
SITUATION_RESULT = {
    "globalThreatLevel": "severe", "globalLevelLabel": "严重",
    "targetSummaries": [
        {"uuid": "T-17",
         "intent": {"primaryIntent": "confrontation", "primaryLabel": "对抗活动",
                    "confidence": 0.9, "ambiguous": False},
         "threat": {"threatIndex": 0.82, "threatLevel": "severe",
                    "levelLabel": "严重", "primaryAsset": "指挥中心"}},
        {"uuid": "T-21",
         "intent": {"primaryIntent": "normal_transit", "primaryLabel": "正常过境",
                    "confidence": 0.8, "ambiguous": False},
         "threat": {"threatIndex": 0.30, "threatLevel": "low",
                    "levelLabel": "低", "primaryAsset": "指挥中心"}},
    ],
}

SUMMARY = summarize_plan(PLAN)


# ============ render：summarize_plan（format_plan 归 test_report_agent） ============


class TestSummarizePlan:
    def test_summary_line(self):
        s = summarize_plan(PLAN)
        assert "T-17,T-21" in s and "拦截 1" in s and "监视 1" in s
        assert s.startswith("处置方案已生成")

    def test_empty(self):
        assert summarize_plan(None) == "处置方案已生成（无内容条目）"
        assert "无目标条目" in summarize_plan({"summary": {}, "targetPlans": []})


# ============ 纯函数：headline 模板 + 值班员追加段 ============


class TestPureBuilders:
    def test_headline_template(self):
        assert svc._build_headline(["T-17"]) == "T-17处置方案"
        assert svc._build_headline(["T-17", "T-21"]) == "T-17,T-21处置方案"

    def test_headline_truncated_to_60(self):
        # 接口文档 6.2 headline ≤60 字符——uuid 串过长截断
        many = [f"TGT-{i:03d}" for i in range(20)]
        assert len(svc._build_headline(many)) <= 60

    def test_append_sections_both_empty_unchanged(self):
        text = "方案原文。\n\n"
        assert svc._append_operator_sections(text, "", "") == "方案原文。"

    def test_append_sections_suggestion_only(self):
        out = svc._append_operator_sections("方案原文", "派艇前出查证", "")
        assert out.startswith("方案原文")
        assert "## 值班员处置指令\n派艇前出查证" in out
        assert "处置约束" not in out

    def test_append_sections_constraints_only(self):
        out = svc._append_operator_sections("方案原文", "", "夜间不开探照灯")
        assert "## 值班员处置约束\n夜间不开探照灯" in out
        assert "处置指令" not in out

    def test_append_sections_order(self):
        out = svc._append_operator_sections("方案原文", "派艇", "夜间不开灯")
        assert out.index("值班员处置指令") < out.index("值班员处置约束")


# ============ generate_and_dispatch：九态 + 去重 ============


def _install_service_mocks(
    monkeypatch, *, card="unset", schemas=None, plan="unset",
    plan_exc=None, situation_exc=None, fail_publish=False, update_false=False,
):
    """mock service 命名空间（svc 内 from-import 直绑，须打 svc 属性）+ c2 推送。

    card："unset"→{situationId:37}；None→无卡；Exception→DB 故障；dict→变体。
    schemas：{uuid: schema|None}（默认返回占位 schema——窗口重建成功）。
    plan："unset"→PLAN；Exception→算子抛错；dict→变体（如空 targetPlans）。
    situation_exc：af_assess_situation 抛错（回灌降级路径）。
    fail_publish：推送返 False；update_false：update_coa 返 False。
    """
    published: list[dict] = []
    updates: list[tuple[str, dict]] = []
    calls = {"plan": [], "situation": 0}
    the_card = {"situationId": SID} if card == "unset" else card
    the_plan = PLAN if plan == "unset" else plan

    async def fake_latest():
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_build(uuid):
        if schemas is None:
            return {"uuid": uuid, "type": "boat",
                    "track": [{"t": 0, "longitude": 121.63, "latitude": 31.21,
                               "altitude": 0.0, "speed": 20.0}] * 2}
        return schemas.get(uuid)

    async def fake_scenario():
        return {"name": "海警跨域协同", "enemySide": "north"}

    async def fake_knowledge():
        return {"units": [{"uid": "U-01", "name": "海警执法艇"}]}

    async def fake_situation(schemas_, scenario, intent_results=None,
                             threat_results=None):
        nonlocal calls
        calls["situation"] += 1
        if situation_exc:
            raise situation_exc
        return SITUATION_RESULT

    async def fake_plan(targets, scenario, knowledge, intent_results=None,
                        threat_results=None):
        calls["plan"].append({"targets": [t["uuid"] for t in targets],
                              "intent_results": intent_results,
                              "threat_results": threat_results})
        if plan_exc:
            raise plan_exc
        return the_plan

    async def fake_update(sid, structured):
        updates.append((sid, structured))
        return not update_false

    async def fake_push(envelope):
        if fail_publish:
            return False
        published.append(dict(envelope))
        return True

    monkeypatch.setattr(svc, "get_latest_card", fake_latest)
    monkeypatch.setattr(svc, "build_target_schema", fake_build)
    monkeypatch.setattr(svc, "aget_scenario", fake_scenario)
    monkeypatch.setattr(svc, "aget_knowledge", fake_knowledge)
    monkeypatch.setattr(svc, "af_assess_situation", fake_situation)
    monkeypatch.setattr(svc, "af_plan_generation", fake_plan)
    monkeypatch.setattr(svc, "update_coa", fake_update)
    monkeypatch.setattr(c2_mod, "push_coa_result", fake_push)
    return published, updates, calls


class TestGenerateAndDispatch:
    async def test_no_card_no_publish(self, monkeypatch):
        """无最新研判卡 → ⚠️ 且不推任何帧（无 situationId 可关联）。"""
        published, updates, calls = _install_service_mocks(monkeypatch, card=None)
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "无研判态势卡" in r
        assert published == [] and updates == [] and calls["plan"] == []

    async def test_card_query_failure_same_path(self, monkeypatch):
        published, _, _ = _install_service_mocks(
            monkeypatch, card=RuntimeError("mysql down")
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "无研判态势卡" in r
        assert published == []

    async def test_card_without_situation_id(self, monkeypatch):
        published, _, _ = _install_service_mocks(monkeypatch, card={})
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and published == []

    async def test_all_targets_missing(self, monkeypatch):
        """目标全不在窗口 → ⚠️ + error 帧（指挥端方案卡显示错误态）。"""
        published, updates, calls = _install_service_mocks(
            monkeypatch, schemas={"T-17": None, "T-21": None}
        )
        r = await svc.generate_and_dispatch(["T-17", "T-21"])
        assert r.startswith("⚠️") and "不在航迹窗口" in r
        assert calls["plan"] == [] and updates == []
        frame = published[0]
        assert frame["situationId"] == SID
        assert frame.get("error") and "不在航迹窗口" in frame["error"]
        assert set(frame) == {"situationId", "error"}

    async def test_partial_missing_proceeds(self, monkeypatch):
        """部分目标 missing：跳过 WARN 照常生成，该目标不进算子。"""
        published, _, calls = _install_service_mocks(
            monkeypatch, schemas={"T-17": {"uuid": "T-17"}, "T-21": None}
        )
        r = await svc.generate_and_dispatch(["T-17", "T-21"])
        assert r.startswith("处置方案已生成")
        assert calls["plan"][0]["targets"] == ["T-17"]
        assert published[0]["summary"] == PLAN["summary"]

    async def test_backfill_chain_passes_operator_conclusions(self, monkeypatch):
        """链式回灌：assess_situation 的 intent/threat 子 dict 回灌 plan。"""
        _, _, calls = _install_service_mocks(monkeypatch)
        await svc.generate_and_dispatch(["T-17", "T-21"])
        pc = calls["plan"][0]
        assert pc["intent_results"]["T-17"]["primaryLabel"] == "对抗活动"
        assert pc["threat_results"]["T-21"]["threatIndex"] == 0.30

    async def test_backfill_failure_degrades_to_no_backfill(self, monkeypatch):
        """回灌算子失败 → plan 内部自算（intentResults=None），链路不断。"""
        _, _, calls = _install_service_mocks(
            monkeypatch, situation_exc=RuntimeError("situation op down")
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("处置方案已生成")
        pc = calls["plan"][0]
        assert pc["intent_results"] is None and pc["threat_results"] is None

    async def test_operator_down_publishes_error_frame(self, monkeypatch):
        from app.agent.tool._shared.exceptions import OperatorTimeoutError
        published, updates, _ = _install_service_mocks(
            monkeypatch, plan_exc=OperatorTimeoutError("重试耗尽")
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "方案生成失败" in r
        assert updates == []
        assert "方案算子不可达" in published[0]["error"]

    async def test_empty_target_plans_publishes_error_frame(self, monkeypatch):
        published, updates, _ = _install_service_mocks(
            monkeypatch, plan={"summary": {}, "targetPlans": []}
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "未返回逐目标方案" in r
        assert "未返回逐目标方案" in published[0]["error"] and updates == []

    async def test_success_publishes_six_key_frame(self, monkeypatch):
        published, updates, _ = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(["T-17", "T-21"])
        assert r == SUMMARY and "T-17,T-21" in r
        # 回填：算子原文五键（planText 无追加段时=原文）
        assert updates == [(SID, {
            "summary": PLAN["summary"], "targetPlans": PLAN["targetPlans"],
            "timeline": PLAN["timeline"], "resourceUsage": PLAN["resourceUsage"],
            "planText": PLAN["planText"],
        })]
        # 帧：situationId + headline 模板 + 算子五键原文 + source=generate
        frame = published[0]
        assert frame["situationId"] == SID
        assert frame["headline"] == "T-17,T-21处置方案"
        assert frame["summary"] == PLAN["summary"]
        assert frame["targetPlans"] == PLAN["targetPlans"]
        assert frame["timeline"] == PLAN["timeline"]
        assert frame["resourceUsage"] == PLAN["resourceUsage"]
        assert frame["planText"] == PLAN["planText"]
        assert frame["source"] == "generate"
        assert "error" not in frame

    async def test_suggestions_appended_to_plan_text(self, monkeypatch):
        """指令/约束纯文本追加段并入 planText 尾部（帧与回填同源）。"""
        published, updates, _ = _install_service_mocks(monkeypatch)
        sug, cons = "派艇前出查证，保持 500 米安全距离", "夜间不开探照灯"
        r = await svc.generate_and_dispatch(["T-17"], sug, cons)
        assert r == SUMMARY
        expected = svc._append_operator_sections(PLAN["planText"], sug, cons)
        assert updates[0][1]["planText"] == expected
        frame = published[0]
        assert frame["planText"] == expected
        assert "## 值班员处置指令" in frame["planText"]
        assert "## 值班员处置约束" in frame["planText"]
        # 算子其余五键不受追加段影响（原文直推）
        assert frame["summary"] == PLAN["summary"]

    async def test_publish_failure_still_returns_summary(self, monkeypatch):
        """推送失败：方案已回填 MySQL（真相源），返回摘要不抛。"""
        published, updates, _ = _install_service_mocks(
            monkeypatch, fail_publish=True
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r == SUMMARY and published == []
        assert len(updates) == 1

    async def test_update_miss_still_publishes(self, monkeypatch):
        """回填未命中行（记录被清理）仅 WARN：帧照推（方案已生成不下发是更大故障）。"""
        published, updates, _ = _install_service_mocks(monkeypatch, update_false=True)
        r = await svc.generate_and_dispatch(["T-17"])
        assert r == SUMMARY and len(published) == 1 and len(updates) == 1

    async def test_inflight_dedup_same_targets(self, monkeypatch):
        """同目标集合生成中去重：第二次调用直返「生成中」（不比较指令差异）。"""
        started, release = asyncio.Event(), asyncio.Event()
        base = _install_service_mocks(monkeypatch)

        async def slow_plan(targets, scenario, knowledge, intent_results=None,
                            threat_results=None):
            started.set()
            await release.wait()
            return PLAN

        monkeypatch.setattr(svc, "af_plan_generation", slow_plan)
        published, updates, _ = base
        t1 = asyncio.create_task(svc.generate_and_dispatch(["T-17"]))
        await asyncio.wait_for(started.wait(), timeout=2)
        r2 = await svc.generate_and_dispatch(["T-17"], "另一条指令")
        assert "生成中" in r2 and not r2.startswith("⚠️")
        release.set()
        r1 = await asyncio.wait_for(t1, timeout=2)
        assert r1 == SUMMARY
        assert len(published) == 1 and len(updates) == 1

    async def test_inflight_different_targets_both_run(self, monkeypatch):
        """去重键=uuid 元组：不同目标集合互不阻塞，各自成帧。"""
        published, _, calls = _install_service_mocks(monkeypatch)
        await asyncio.gather(
            svc.generate_and_dispatch(["T-17"]),
            svc.generate_and_dispatch(["T-21"]),
        )
        assert len(calls["plan"]) == 2 and len(published) == 2
        assert {p["headline"] for p in published} == {"T-17处置方案", "T-21处置方案"}


# ============ coa_round span（L1 树「处置方案」节点数据源） ============


class TestTraceSpan:
    @staticmethod
    def _last_span():
        for span in reversed(recorder._BUFFER):
            if span["interface"] == "coa_round":
                return span
        return None

    async def test_success_and_error_spans(self, monkeypatch):
        recorder.reset_for_test()
        try:
            _install_service_mocks(monkeypatch)
            await svc.generate_and_dispatch(["T-17"])
            ok_span = self._last_span()
            assert ok_span["ok"] is True
            assert ok_span["agent"] == "plan" and ok_span["stage_no"] == 4
            assert ok_span["request"]["targets"] == ["T-17"]
            assert ok_span["error_text"] is None

            _install_service_mocks(monkeypatch, plan_exc=RuntimeError("op down"))
            await svc.generate_and_dispatch(["T-17"])
            err_span = self._last_span()
            assert err_span["ok"] is False
            assert err_span["error_text"] and "⚠️" in err_span["error_text"]
            assert err_span["output_summary"] is None
        finally:
            recorder.reset_for_test()


# ============ refresh_override_and_publish（PUT coa 后帧刷新） ============


class TestRefreshOverride:
    async def test_success_publishes_override_frame(self, monkeypatch):
        published = []

        async def fake_push(envelope):
            published.append(dict(envelope))
            return True

        override = {
            "summary": PLAN["summary"], "targetPlans": PLAN["targetPlans"][:1],
            "timeline": PLAN["timeline"], "resourceUsage": PLAN["resourceUsage"],
            "planText": "指挥员定稿方案文本",
        }

        async def fake_record(sid):
            return {"situation_id": sid,
                    "coa_structured_json": PLAN, "coa_override_json": override,
                    "coa_override_at": None, "expert_review": None}

        monkeypatch.setattr(c2_mod, "push_coa_result", fake_push)
        monkeypatch.setattr(svc, "get_coa_record", fake_record)
        assert await svc.refresh_override_and_publish(SID) is True
        frame = published[0]
        # 帧取 override 六键（非 structured），headline=planText 截断
        assert frame["situationId"] == SID
        assert frame["headline"] == "指挥员定稿方案文本"
        assert frame["targetPlans"] == override["targetPlans"]
        assert frame["planText"] == "指挥员定稿方案文本"
        assert frame["source"] == "override"  # 回写刷新帧 → 前端不重弹

    async def test_missing_row_returns_false(self, monkeypatch):
        async def fake_record(sid):
            return None

        monkeypatch.setattr(svc, "get_coa_record", fake_record)
        assert await svc.refresh_override_and_publish(SID) is False

    async def test_empty_plan_text_headline_none(self, monkeypatch):
        """override 无 planText → headline=None（前端按缺省渲染）。"""
        published = []

        async def fake_push(envelope):
            published.append(dict(envelope))
            return True

        async def fake_record(sid):
            return {"situation_id": sid, "coa_structured_json": PLAN,
                    "coa_override_json": {"summary": {}, "targetPlans": [],
                                          "timeline": [], "resourceUsage": [],
                                          "planText": ""},
                    "coa_override_at": None, "expert_review": None}

        monkeypatch.setattr(c2_mod, "push_coa_result", fake_push)
        monkeypatch.setattr(svc, "get_coa_record", fake_record)
        assert await svc.refresh_override_and_publish(SID) is True
        assert published[0]["headline"] is None


# ============ route_to_coa（主控侧 @tool） ============


class TestRouteToCoa:
    async def test_success_wraps_result(self, monkeypatch):
        async def fake_dispatch(targets, suggestions="", constraints=""):
            assert targets == ["T-17", "T-21"]
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke(
            {"targets": ["T-17", "T-21"]}
        )
        assert out.startswith("[处置方案已生成 · 目标 T-17,T-21]")
        assert SUMMARY in out

    async def test_suggestion_and_constraints_passthrough(self, monkeypatch):
        calls = []

        async def fake_dispatch(targets, suggestions="", constraints=""):
            calls.append((targets, suggestions, constraints))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        sug, cons = "派艇前出查证", "夜间不开探照灯"
        await tools_mod.route_to_coa.ainvoke(
            {"targets": ["T-17"], "suggestion": sug, "constraints": cons}
        )
        assert calls == [(["T-17"], sug, cons)]

    async def test_blank_targets_rejected_without_service(self, monkeypatch):
        """空/全空白目标：工具层前置拦截（不触 service）。"""
        called = []

        async def fake_dispatch(*a, **k):
            called.append(1)
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        for targets in ([], ["  "]):
            out = await tools_mod.route_to_coa.ainvoke({"targets": targets})
            assert out.startswith("⚠️") and "未给出目标" in out
        assert called == []

    async def test_blank_entries_dropped_valid_kept(self, monkeypatch):
        """空白条目剔除、有效条目保留：["", "T-17"] 清洗后照常下发。"""
        calls = []

        async def fake_dispatch(targets, suggestions="", constraints=""):
            calls.append(list(targets))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["", "T-17"]})
        assert calls == [["T-17"]]
        assert out.startswith("[处置方案已生成 · 目标 T-17]")

    async def test_warning_result_passthrough(self, monkeypatch):
        async def fake_dispatch(targets, suggestions="", constraints=""):
            return "⚠️ 当前无研判态势卡，无法关联处置方案"

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "[处置方案已生成" not in out

    async def test_coa_error_wrapped(self, monkeypatch):
        async def boom(targets, suggestions="", constraints=""):
            raise CoaAgentError("LLM 超时")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "C_COA_ERROR" in out

    async def test_unexpected_crash_wrapped(self, monkeypatch):
        async def boom(targets, suggestions="", constraints=""):
            raise RuntimeError("意外崩溃")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "C_UNKNOWN" in out


# ============ 威胁跃变自动推方案（graph._maybe_auto_coa 正向用例） ============


@pytest.fixture()
def auto_coa_state():
    """隔离 graph 模块级状态（_last_global_level/_last_auto_coa_ts/任务集）。"""
    from app.agent.subagent.maritime import graph as graph_mod

    saved = (graph_mod._last_global_level, graph_mod._last_auto_coa_ts)
    graph_mod._last_global_level = None
    graph_mod._last_auto_coa_ts = 0.0
    yield graph_mod
    for t in list(graph_mod._AUTO_COA_TASKS):
        t.cancel()
    graph_mod._AUTO_COA_TASKS.clear()
    graph_mod._last_global_level, graph_mod._last_auto_coa_ts = saved


_MATRIX = {
    "T-17": {"uuid": "T-17", "threatIndex": 0.82},
    "T-21": {"uuid": "T-21", "threatIndex": 0.30},
}


class TestAutoCoa:
    """等级上跳 + 冷却窗外 + 存在 threatIndex≥0.55 目标 → fire-and-forget。"""

    @staticmethod
    def _patch_dispatch(monkeypatch):
        calls = []

        async def fake_dispatch(targets, suggestions="", constraints=""):
            calls.append(list(targets))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        return calls

    async def test_level_jump_triggers_dispatch(self, monkeypatch, auto_coa_state):
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        # 首轮仅记录基线（prev=None 不算跃变）
        await graph_mod._maybe_auto_coa(
            _MATRIX, {"globalThreatLevel": "moderate"}
        )
        assert calls == [] and graph_mod._last_global_level == "moderate"
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "severe"})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        # 目标筛选：仅 threatIndex≥0.55 的 T-17
        assert calls == [["T-17"]]
        assert graph_mod._last_global_level == "severe"

    async def test_same_level_no_dispatch(self, monkeypatch, auto_coa_state):
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "severe"})
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "severe"})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []

    async def test_cooldown_blocks_second_jump(self, monkeypatch, auto_coa_state):
        """冷却窗（5min）内跃变只记不触发（防持续高威胁每拍重算）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "low"})
        graph_mod._last_auto_coa_ts = time.monotonic()  # 模拟刚触发过
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "high"})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [] and graph_mod._last_global_level == "high"

    async def test_no_target_above_threshold(self, monkeypatch, auto_coa_state):
        """全局上跳但逐目标未达 0.55 → 宁可漏推不瞎推。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        matrix = {"T-21": {"uuid": "T-21", "threatIndex": 0.40}}
        await graph_mod._maybe_auto_coa(matrix, {"globalThreatLevel": "moderate"})
        await graph_mod._maybe_auto_coa(matrix, {"globalThreatLevel": "severe"})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []

    async def test_descending_records_state_no_dispatch(
        self, monkeypatch, auto_coa_state
    ):
        """回落不上跳；状态机推进——回落后再上跳仍算跃变。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "severe"})
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "low"})
        assert calls == [] and graph_mod._last_global_level == "low"
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "severe"})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [["T-17"]]

    async def test_invalid_level_recorded_safely(self, monkeypatch, auto_coa_state):
        """未知等级值：记录但不触发不抛（算子契约演进容错）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX, {"globalThreatLevel": "weird"})
        assert graph_mod._last_global_level == "weird"
        assert calls == [] and not graph_mod._AUTO_COA_TASKS
