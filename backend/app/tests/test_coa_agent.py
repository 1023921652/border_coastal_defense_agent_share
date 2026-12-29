"""方案生成服务（coa_agent，双路径路由）单测。

本文件锁定：render 计数摘要 / headline 模板·追加段·分组展平纯函数 /
generate_and_dispatch 算子链（无卡 / 卡无 sid / 全 missing / 部分
missing / 组剔空 / 回灌降级 / 想定不可达 / 单组算子失败跳过 / 空 tasks /
契约漂移可识别 / 单组异常聚合首因 / 成功三键帧+回填 / 推送与回填失败
降级 / 多组逐组调用）+ **planText 填充**（算子严格四字段 → LLM 单次总结
按 key 回填 / 整体失败全模板 / 部分 key 缺失逐项模板）+ **路径路由**
（suggestions 空 → 快速路径不触完整链 LLM；非空 → 智能体链：八段材料 /
意图·威胁单目标降级 / 成功帧（智能体）headline / taskTypeLabel 纠偏 /
失败回退算子链）+ in-flight 去重（键=分组展平元组）/ route_to_coa
@tool 两参 / 逐目标威胁上跳自动推方案（_maybe_auto_coa——正向用例归本
文件，test_maritime 的 autouse fixture 已将其 no-op 打桩）。

纯内存（service 命名空间 mock，不触 MySQL/Redis/LLM/HTTP）。
"""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from app.agent.subagent.coa_agent import service as svc
from app.agent.subagent.coa_agent import tools as tools_mod
from app.agent.subagent.coa_agent.exceptions import CoaAgentError, PlanAgentError
from app.agent.subagent.coa_agent.render import (
    fallback_task_plan_text,
    plan_brief,
    summarize_plan,
)
from app.agent.subagent.coa_agent.prompts import PLAN_AGENT_SYSTEM_PROMPT
from app.agent.subagent.coa_agent.schemas import PlanTextItem, PlanTextSummaries
from app.c2 import client as c2_mod
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset

SID = "37"

# 算子 generate_defense_plan 输出（严格四字段——planText 由 coa_agent 总结）
TASK_INTERCEPT = {
    "targetUuids": ["T-17"],
    "taskType": "intercept",
    "taskTypeLabel": "拦截",
    "equipments": [
        {"equipmentType": "舰载侦察无人机", "equipmentTypeCode": "UNIT-UAV",
         "domain": "air", "quantity": 1},
        {"equipmentType": "无人拦截艇", "equipmentTypeCode": "UNIT-USV",
         "domain": "surface", "quantity": 2},
    ],
}
TASK_MONITOR = {
    "targetUuids": ["T-21"],
    "taskType": "monitor",
    "taskTypeLabel": "监视",
    "equipments": [],
}
PLAN = {"tasks": [TASK_INTERCEPT, TASK_MONITOR]}

# planText LLM 总结成功路径输出（key=targetUuids 逗号串；行式格式）
PLAN_TEXT_T17 = (
    "T-17（对抗活动｜威胁严重 0.82）\n策略：LLM 总结梯次拦截处置\n"
    "装备：舰载侦察无人机×1、无人拦截艇×2"
)
PLAN_TEXT_T21 = "T-21（正常过境｜威胁低 0.30）\n策略：LLM 总结持续监视"
PLAN_TEXT_BY_KEY = {"T-17": PLAN_TEXT_T17, "T-21": PLAN_TEXT_T21}
# 快速路径推帧/落库的 targetPlans 期望：四字段 + planText 回填
FILLED_TASKS = [
    dict(TASK_INTERCEPT, planText=PLAN_TEXT_T17),
    dict(TASK_MONITOR, planText=PLAN_TEXT_T21),
]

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

def _dispatch_return(plan: dict) -> str:
    """镜像 service 尾部返回体：单行摘要 + plan_brief 逐任务明细。"""
    s = summarize_plan(plan)
    brief = plan_brief(plan)
    return f"{s}\n\n方案任务明细：\n{brief}" if brief else s


SUMMARY = _dispatch_return({"targetPlans": FILLED_TASKS})

# 方案生成智能体输出（AgentPlanOutput tasks 契约与算子输出同构；
# taskTypeLabel 故意抖动——service 确定性纠偏的断言依据）
AGENT_PLAN = {
    "tasks": [
        {
            "targetUuids": ["T-17"],
            "taskType": "intercept",
            "taskTypeLabel": "拦截处置",
            "planText": "T-17 按值班员指令保持 500 米安全距离梯次拦截。",
            "equipments": [
                {"equipmentType": "无人拦截艇", "equipmentTypeCode": "UNIT-USV",
                 "domain": "surface", "quantity": 2},
            ],
        },
        {
            "targetUuids": ["T-21"],
            "taskType": "monitor",
            "taskTypeLabel": "跟踪监视",
            "planText": "T-21 保持监视并记录航迹。",
            "equipments": [],
        },
    ],
}
AGENT_TASKS_RECTIFIED = [
    dict(t, taskTypeLabel=svc.TASK_TYPE_LABELS[t["taskType"]])
    for t in AGENT_PLAN["tasks"]
]
# 智能体路径断言用纠偏后 tasks：plan_brief 含 taskTypeLabel，
# service 实际返回以 TASK_TYPE_LABELS 纠偏后的标签渲染
AGENT_SUMMARY = _dispatch_return({"targetPlans": AGENT_TASKS_RECTIFIED})


# ============ render：summarize_plan（format_plan 归 test_report_agent） ============


class TestSummarizePlan:
    def test_summary_line(self):
        s = summarize_plan({"targetPlans": PLAN["tasks"]})
        assert s.startswith("处置方案已生成")
        assert "目标 2" in s and "拦截 1" in s and "监视 1" in s

    def test_uuids_dedup_across_tasks(self):
        """目标数=展平 targetUuids 去重计数（同 uuid 跨任务不重复计）。"""
        plan = {"targetPlans": [TASK_INTERCEPT,
                                dict(TASK_MONITOR, targetUuids=["T-17"])]}
        assert "目标 1" in summarize_plan(plan)

    def test_empty(self):
        assert summarize_plan(None) == "处置方案已生成（无任务条目）"
        s = summarize_plan({"headline": "x", "targetPlans": []})
        assert "目标 0" in s and "拦截 0" in s and "监视 0" in s


class TestPlanBrief:
    def test_brief_lines(self):
        """逐任务行：目标｜任务类型｜装备 类型×数量；无装备如实标「无配置」。"""
        b = plan_brief({"targetPlans": PLAN["tasks"]})
        lines = b.splitlines()
        assert lines == [
            "- 目标 T-17｜拦截｜装备：舰载侦察无人机×1、无人拦截艇×2",
            "- 目标 T-21｜监视｜装备：无配置",
        ]

    def test_brief_empty(self):
        assert plan_brief(None) == ""
        assert plan_brief({"headline": "x", "targetPlans": []}) == ""

    def test_brief_skips_non_dict(self):
        b = plan_brief({"targetPlans": ["bad", TASK_INTERCEPT]})
        assert b.splitlines() == [
            "- 目标 T-17｜拦截｜装备：舰载侦察无人机×1、无人拦截艇×2"]


# ============ 纯函数：分组展平 + headline 模板 + 值班员追加段 ============


class TestGroupHelpers:
    def test_flatten(self):
        assert svc._flatten(["A", ["B", "C"], "D"]) == ["A", "B", "C", "D"]

    def test_as_groups(self):
        assert svc._as_groups(["A", ["B", "C"]]) == [["A"], ["B", "C"]]


class TestPureBuilders:
    def test_headline_template(self):
        assert svc._build_headline(["T-17"]) == "T-17的处置方案"
        assert svc._build_headline(["T-17", "T-21"]) == "T-17,T-21的处置方案"
        assert svc._build_headline(["T-17", ["T-21"]]) == "T-17,T-21的处置方案"

    def test_headline_agent_suffix(self):
        assert svc._build_headline(["T-17"], agent=True) == "T-17的处置方案（智能体）"

    def test_headline_truncated_to_60(self):
        # 接口文档 6.2 headline ≤60 字符——uuid 串过长截断
        many = [f"TGT-{i:03d}" for i in range(20)]
        assert len(svc._build_headline(many)) <= 60

    def test_append_section_empty_suggestion_untouched(self):
        tasks = [dict(TASK_INTERCEPT, planText=PLAN_TEXT_T17)]
        svc._append_operator_section(tasks, "")
        assert tasks[0]["planText"] == PLAN_TEXT_T17

    def test_append_section_per_task(self):
        """逐任务 planText 尾部追加（rstrip 后接空行，原文多任务各自命中）。"""
        tasks = [dict(TASK_INTERCEPT, planText=PLAN_TEXT_T17),
                 dict(TASK_MONITOR, planText=PLAN_TEXT_T21)]
        svc._append_operator_section(tasks, "派艇前出查证")
        for t in tasks:
            assert t["planText"].endswith("## 值班员处置指令\n派艇前出查证")

    def test_append_section_skips_blank_plan_text(self):
        tasks = [{"targetUuids": ["T-9"], "taskType": "none",
                  "taskTypeLabel": "无", "planText": "", "equipments": []}]
        svc._append_operator_section(tasks, "派艇")
        assert tasks[0]["planText"] == ""


class TestFallbackPlanText:
    """render.fallback_task_plan_text：行式格式与 LLM 总结输出同构（无人
    平台按行解析），缺研判数据降级 uuid 裸行。"""

    _INTENT = {"primaryLabel": "对抗活动", "ambiguous": False}
    _THREAT = {"threatIndex": 0.82, "levelLabel": "严重"}

    def test_full_material_lines(self):
        text = fallback_task_plan_text(TASK_INTERCEPT, self._INTENT, self._THREAT)
        lines = text.splitlines()
        assert lines[0] == "T-17（对抗活动｜威胁严重 0.82）"
        assert lines[1] == "策略：分配拦截梯次，梯次封堵处置"
        assert lines[2] == "装备：舰载侦察无人机×1、无人拦截艇×2"

    def test_monitor_no_equipment_line(self):
        text = fallback_task_plan_text(
            TASK_MONITOR, {"primaryLabel": "正常过境"}, self._THREAT)
        assert "策略：仅保持跟踪监视" in text
        assert "装备：" not in text

    def test_none_task_reason_line(self):
        task = {"targetUuids": ["T-01"], "taskType": "none", "equipments": []}
        text = fallback_task_plan_text(task, None, None)
        assert text == "T-01\n策略：不列入处置（我方目标或政策否决）"

    def test_missing_research_degrades_to_uuid_line(self):
        """研判数据 None/畸形：首行降级 uuid 裸行（解析不受影响）。"""
        text = fallback_task_plan_text(TASK_INTERCEPT, None, None)
        assert text.splitlines()[0] == "T-17"
        assert fallback_task_plan_text(
            TASK_INTERCEPT, "畸形", {"threatIndex": "x"}
        ).splitlines()[0] == "T-17"

    def test_ambiguous_intent_marked(self):
        text = fallback_task_plan_text(
            TASK_INTERCEPT, {"primaryLabel": "侦察窥探", "ambiguous": True},
            self._THREAT)
        assert "侦察窥探（意图待定）" in text.splitlines()[0]


# ============ generate_and_dispatch：全态 + 去重 ============


def _install_service_mocks(
    monkeypatch, *, card="unset", schemas=None, plan="unset",
    plan_exc=None, situation_exc=None, fail_publish=False, update_false=False,
    situation_result="unset", agent_out="unset", agent_exc=None,
    plan_texts="unset", plan_texts_exc=None,
):
    """mock service 命名空间（svc 内 from-import 直绑，须打 svc 属性）+ c2 推送。

    card："unset"→{situationId:37}；None→无卡；Exception→DB 故障；dict→变体。
    schemas：{uuid: schema|None}（默认返回占位 schema——窗口重建成功）。
    plan："unset"→PLAN；"echo"→按组 uuids 回显监视任务（逐组调用断言）；
          Exception→算子抛错；dict→变体（如空 tasks / 旧契约 targetPlans）。
    situation_exc：af_assess_situation 抛错（双路径回灌降级）。
    situation_result：af_assess_situation 返回变体（默认 SITUATION_RESULT；
    单目标缺 intent/threat 键的降级变体供滤 None 契约断言）。
    fail_publish：推送返 False；update_false：update_coa 返 False。
    agent_out："unset"→AGENT_PLAN；dict→变体；agent_exc：ainvoke_plan_agent 抛错。
    plan_texts："unset"→按材料 key 全命中（LLM 成功路径）；dict→只回所含
    key（部分缺失走模板回退）；plan_texts_exc：ainvoke_plan_texts 抛错
    （整体失败全模板）。
    """
    published: list[dict] = []
    updates: list[tuple[str, dict]] = []
    calls = {"plan": [], "situation": [], "agent": [], "plan_text": []}
    the_situation = SITUATION_RESULT if situation_result == "unset" else situation_result
    the_card = {"situationId": SID} if card == "unset" else card
    the_agent = AGENT_PLAN if agent_out == "unset" else agent_out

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
        return {"units": [{"uid": "UNIT-USV", "name": "无人拦截艇"}]}

    async def fake_situation(schemas_, scenario, intent_results=None,
                             threat_results=None):
        nonlocal calls
        calls["situation"].append([t["uuid"] for t in schemas_])
        if situation_exc:
            raise situation_exc
        return the_situation

    async def fake_plan(targets, scenario, knowledge, intent_results=None,
                        threat_results=None):
        uuids = [t["uuid"] for t in targets]
        calls["plan"].append({"targets": uuids,
                              "intent_results": intent_results,
                              "threat_results": threat_results})
        if plan_exc:
            raise plan_exc
        if plan == "echo":
            return {"tasks": [dict(TASK_MONITOR, targetUuids=uuids)]}
        return PLAN if plan == "unset" else plan

    async def fake_agent(material):
        from app.agent.subagent.coa_agent.schemas import AgentPlanOutput
        calls["agent"].append(material)
        if agent_exc:
            raise agent_exc
        return AgentPlanOutput.model_validate(the_agent)

    async def fake_plan_texts(material):
        calls["plan_text"].append(material)
        if plan_texts_exc:
            raise plan_texts_exc
        # 从材料行提任务 key（- key=T-17 taskType=… 格式，与生产构建器对齐）
        if isinstance(plan_texts, dict):
            items = [PlanTextItem(key=k, planText=v) for k, v in plan_texts.items()]
        else:
            keys = re.findall(r"key=([^\s]+)", material)
            items = [
                PlanTextItem(key=k, planText=PLAN_TEXT_BY_KEY.get(
                    k, f"{k}（LLM 总结）\n策略：LLM 总结处置策略"))
                for k in keys
            ]
        return PlanTextSummaries(plans=items)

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
    monkeypatch.setattr(svc, "ainvoke_plan_agent", fake_agent)
    monkeypatch.setattr(svc, "ainvoke_plan_texts", fake_plan_texts)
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
        assert r == SUMMARY
        assert calls["plan"][0]["targets"] == ["T-17"]
        assert published[0]["targetPlans"] == FILLED_TASKS

    async def test_group_fully_missing_drops_group(self, monkeypatch):
        """组内目标全 missing → 整组消失；其余组照常进算子。"""
        published, _, calls = _install_service_mocks(
            monkeypatch, schemas={"T-17": {"uuid": "T-17"},
                                  "T-21": None, "T-22": None}
        )
        r = await svc.generate_and_dispatch(["T-17", ["T-21", "T-22"]])
        assert r == SUMMARY
        assert [c["targets"] for c in calls["plan"]] == [["T-17"]]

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
        assert r == SUMMARY
        pc = calls["plan"][0]
        assert pc["intent_results"] is None and pc["threat_results"] is None

    async def test_scenario_unreachable_publishes_error_frame(self, monkeypatch):
        """想定拉取炸（外层 try 兜底）→ ⚠️ + error 帧「方案算子不可达」。"""
        published, updates, _ = _install_service_mocks(monkeypatch)

        async def boom():
            raise RuntimeError("scenario down")

        monkeypatch.setattr(svc, "aget_scenario", boom)
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "方案算子不可达" in r
        assert updates == []
        assert "方案算子不可达" in published[0]["error"]

    async def test_single_group_failure_skipped_others_proceed(
        self, monkeypatch
    ):
        """单组算子失败 WARN 跳过：其余组任务照常拼接推送（方案必达）。"""
        from app.agent.tool._shared.exceptions import OperatorTimeoutError

        published, updates, _ = _install_service_mocks(monkeypatch, plan="echo")
        orig = svc.af_plan_generation

        async def fake_plan(targets, scenario, knowledge, intent_results=None,
                            threat_results=None):
            if targets and targets[0].get("uuid") == "T-17":
                raise OperatorTimeoutError("重试耗尽")
            return await orig(targets, scenario, knowledge,
                              intent_results, threat_results)

        monkeypatch.setattr(svc, "af_plan_generation", fake_plan)
        r = await svc.generate_and_dispatch(["T-17", ["T-21", "T-22"]])
        assert [t["targetUuids"] for t in published[0]["targetPlans"]] == [
            ["T-21", "T-22"]]
        assert r == _dispatch_return(
            {"targetPlans": published[0]["targetPlans"]})
        assert len(updates) == 1

    async def test_empty_tasks_publishes_error_frame(self, monkeypatch):
        published, updates, _ = _install_service_mocks(
            monkeypatch, plan={"tasks": []}
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "方案算子未返回任务条目" in r
        assert "方案算子未返回任务条目" in published[0]["error"]
        assert updates == []
        assert set(published[0]) == {"situationId", "error"}

    async def test_contract_mismatch_error_frame(self, monkeypatch):
        """算子 200 但返回旧契约（targetPlans/summary 无 tasks 键）→
        error 帧文案可诊断「契约不匹配」（曾静默误报「未返回任务条目」）。"""
        published, updates, calls = _install_service_mocks(
            monkeypatch,
            plan={"targetPlans": [{"targetUuids": ["T-17"], "planText": "旧"}],
                  "summary": "旧契约"},
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "契约不匹配" in r
        assert "契约不匹配" in published[0]["error"]
        assert "旧版本" in published[0]["error"]
        assert updates == [] and calls["plan_text"] == []

    async def test_group_failure_aggregated_first_cause(self, monkeypatch):
        """全组算子异常 → error 帧聚合首因（组名+异常类型，非笼统文案）。"""
        from app.agent.tool._shared.exceptions import OperatorTimeoutError

        published, _, _ = _install_service_mocks(
            monkeypatch, plan_exc=OperatorTimeoutError("重试耗尽")
        )
        r = await svc.generate_and_dispatch(["T-17"])
        assert r.startswith("⚠️") and "方案算子调用失败" in r
        assert "T-17：OperatorTimeoutError" in r
        assert "T-17：OperatorTimeoutError" in published[0]["error"]
        assert set(published[0]) == {"situationId", "error"}

    async def test_plan_text_llm_material_and_fill(self, monkeypatch):
        """LLM 成功：材料（任务清单四字段+研判摘要）→ planText 按 key 回填。"""
        published, updates, calls = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch([["T-17", "T-21"]])
        assert r == SUMMARY and len(calls["plan_text"]) == 1
        mat = calls["plan_text"][0]
        assert "【任务清单】" in mat and "【研判材料·意图】" in mat
        assert "【研判材料·威胁】" in mat
        assert "key=T-17 taskType=intercept" in mat
        assert "对抗活动" in mat and "0.82" in mat
        # 帧任务五字段：四字段原样 + LLM 总结 planText
        for t, filled in zip(published[0]["targetPlans"], FILLED_TASKS):
            assert t == filled and t["planText"]
        assert updates[0][1]["targetPlans"] == FILLED_TASKS

    async def test_plan_text_llm_failure_falls_back_template(self, monkeypatch):
        """LLM 整体失败（异常/超时/校验拒）→ 全模板渲染（行式含「策略：」，
        方案必达：planText 永不为空）。"""
        published, _, _ = _install_service_mocks(
            monkeypatch, plan_texts_exc=PlanAgentError("LLM 超时")
        )
        r = await svc.generate_and_dispatch([["T-17", "T-21"]])
        assert r == SUMMARY
        for t in published[0]["targetPlans"]:
            assert t["planText"] and "策略：" in t["planText"]
        # 模板取回灌研判数据：首行态势摘要（意图/威胁等级/指数）
        texts = {",".join(t["targetUuids"]): t["planText"]
                 for t in published[0]["targetPlans"]}
        assert "对抗活动" in texts["T-17"] and "威胁严重 0.82" in texts["T-17"]
        assert "装备：舰载侦察无人机×1、无人拦截艇×2" in texts["T-17"]
        assert "威胁低 0.30" in texts["T-21"]

    async def test_plan_text_partial_keys_template_per_task(self, monkeypatch):
        """LLM 只回部分 key：命中用总结、缺失逐项模板（粒度回退不断链）。"""
        published, _, _ = _install_service_mocks(
            monkeypatch, plan_texts={"T-17": PLAN_TEXT_T17}
        )
        r = await svc.generate_and_dispatch([["T-17", "T-21"]])
        assert r == SUMMARY
        texts = {",".join(t["targetUuids"]): t["planText"]
                 for t in published[0]["targetPlans"]}
        assert texts["T-17"] == PLAN_TEXT_T17
        assert "策略：" in texts["T-21"] and "威胁低 0.30" in texts["T-21"]

    async def test_success_publishes_three_key_frame(self, monkeypatch):
        published, updates, calls = _install_service_mocks(monkeypatch)
        # 单组两目标（组内共享弹药额度）→ 一次算子调用出双任务
        r = await svc.generate_and_dispatch([["T-17", "T-21"]])
        assert r == SUMMARY
        # 回填：三键（headline 模板 + planText 填充后的任务）
        assert updates == [(SID, {"headline": "T-17,T-21的处置方案",
                                  "targetPlans": FILLED_TASKS})]
        # 帧：situationId + headline 模板 + 填充后任务（无 source）
        frame = published[0]
        assert set(frame) == {"situationId", "headline", "targetPlans"}
        assert frame["situationId"] == SID
        assert frame["headline"] == "T-17,T-21的处置方案"
        assert frame["targetPlans"] == FILLED_TASKS
        assert "error" not in frame
        assert [c["targets"] for c in calls["plan"]] == [["T-17", "T-21"]]

    async def test_multi_group_calls_operator_per_group(self, monkeypatch):
        """异构 targets 逐组调算子拼接 tasks（接口 6.2 多目标/多目标组）。"""
        published, updates, calls = _install_service_mocks(
            monkeypatch, plan="echo"
        )
        r = await svc.generate_and_dispatch(["T-17", ["T-21", "T-22"]])
        assert [c["targets"] for c in calls["plan"]] == [["T-17"], ["T-21", "T-22"]]
        assert [t["targetUuids"] for t in published[0]["targetPlans"]] == [
            ["T-17"], ["T-21", "T-22"]]
        assert updates[0][1]["targetPlans"] == published[0]["targetPlans"]
        assert r == _dispatch_return(
            {"targetPlans": published[0]["targetPlans"]})

    async def test_suggestions_not_appended_in_fallback_plan_text(self, monkeypatch):
        """智能体失败回退算子链时指令不注入 planText：`_append_operator_section`
        指令段尾部追加随行式化退役（破坏三行结构），回退链 planText 纯行式。"""
        published, updates, _ = _install_service_mocks(
            monkeypatch, agent_exc=PlanAgentError("invoke failed")
        )
        sug = "派艇前出查证，保持 500 米安全距离"
        r = await svc.generate_and_dispatch([["T-17", "T-21"]], sug)
        assert r == SUMMARY
        for t in updates[0][1]["targetPlans"]:
            assert "## 值班员处置指令" not in t["planText"]
            assert sug not in t["planText"]
        for t in published[0]["targetPlans"]:
            assert "## 值班员处置指令" not in t["planText"]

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
        """去重键=分组展平元组：不同目标集合互不阻塞，各自成帧。"""
        published, _, calls = _install_service_mocks(monkeypatch)
        await asyncio.gather(
            svc.generate_and_dispatch(["T-17"]),
            svc.generate_and_dispatch(["T-21"]),
        )
        assert len(calls["plan"]) == 2 and len(published) == 2
        assert {p["headline"] for p in published} == {
            "T-17的处置方案", "T-21的处置方案"}

    async def test_inflight_group_key_normalized(self, monkeypatch):
        """混合形态同分组集合（str/list 交错）→ 同键去重不双跑。"""
        started, release = asyncio.Event(), asyncio.Event()
        base = _install_service_mocks(monkeypatch)

        async def slow_plan(targets, scenario, knowledge, intent_results=None,
                            threat_results=None):
            started.set()
            await release.wait()
            return PLAN

        monkeypatch.setattr(svc, "af_plan_generation", slow_plan)
        published, updates, _ = base
        t1 = asyncio.create_task(svc.generate_and_dispatch(["T-17", ["T-21"]]))
        await asyncio.wait_for(started.wait(), timeout=2)
        r2 = await svc.generate_and_dispatch([["T-17"], "T-21"])
        assert "生成中" in r2 and not r2.startswith("⚠️")
        release.set()
        r1 = await asyncio.wait_for(t1, timeout=2)
        assert r1.startswith("处置方案已生成") and "⚠️" not in r1
        assert len(published) == 1 and len(updates) == 1


# ============ 路径路由：智能体链（suggestions 非空） ============


class TestGenerateAgentRoute:
    async def test_empty_inputs_never_touch_full_agent(self, monkeypatch):
        """指令空 → 快速路径（自动链语义）：完整链 LLM 零调用，算子四字段
        + planText LLM 单次总结，帧三键。"""
        published, updates, calls = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(["T-17"])
        assert r == SUMMARY and calls["agent"] == [] and calls["plan"]
        assert len(calls["plan_text"]) == 1
        assert set(published[0]) == {"situationId", "headline", "targetPlans"}
        assert len(updates) == 1

    async def test_suggestion_routes_to_agent(self, monkeypatch):
        """指令非空 → 智能体链：综合算子恰一次（2N 次逐目标 HTTP → 1 次回灌）、
        覆盖全部目标；plan 算子仅作预案参考（第八段材料）调用一次。"""
        published, _, calls = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(["T-17", "T-21"], "派艇前出查证")
        assert r == AGENT_SUMMARY
        assert len(calls["plan"]) == 1 and len(calls["agent"]) == 1
        assert calls["situation"] == [["T-17", "T-21"]]
        # 回灌契约：plan 算子收到 targetSummaries 拆出的 IntentResult/
        # ThreatResult 子对象（非整包；null 值目标不进 payload）
        summaries = {s["uuid"]: s for s in SITUATION_RESULT["targetSummaries"]}
        assert calls["plan"][0]["intent_results"] == {
            "T-17": summaries["T-17"]["intent"],
            "T-21": summaries["T-21"]["intent"],
        }
        assert calls["plan"][0]["threat_results"] == {
            "T-17": summaries["T-17"]["threat"],
            "T-21": summaries["T-21"]["threat"],
        }
        assert published[0]["headline"].endswith("（智能体）")

    async def test_agent_material_eight_sections(self, monkeypatch):
        """八段材料标题 + 指令/目标（组语义）/算子预案参考注入材料。"""
        _, _, calls = _install_service_mocks(monkeypatch)
        sug = "派艇前出查证，保持 500 米安全距离"
        await svc.generate_and_dispatch(["T-17", ["T-21", "T-22"]], sug)
        mat = calls["agent"][0]
        for section in ("【防御知识图谱】", "【想定上下文】", "【目标航迹】",
                        "【意图研判结果】", "【威胁评估结果】",
                        "【值班员处置指令】", "【算子预案参考】", "【处置目标】"):
            assert section in mat, section
        assert "【处置约束】" not in mat
        assert f"【值班员处置指令】\n{sug}" in mat
        assert "- 单目标：T-17" in mat
        assert "T-21、T-22" in mat and "合并为一个任务项" in mat
        # 算子预案参考：四字段任务 JSON 注入（无 planText）
        assert '"taskType": "intercept"' in mat and "T-17" in mat
        assert "【算子预案参考】" in mat
        # 研判摘要与威胁全量注入
        assert "对抗活动" in mat and "0.82" in mat

    async def test_agent_success_frame_exact(self, monkeypatch):
        """成功：headline 智能体后缀 + tasks=纠偏后 AgentPlanOutput dump（三键）。"""
        published, updates, _ = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(["T-17", "T-21"], "派艇")
        assert r == AGENT_SUMMARY
        frame = published[0]
        assert set(frame) == {"situationId", "headline", "targetPlans"}
        assert frame["situationId"] == SID
        assert frame["headline"] == "T-17,T-21的处置方案（智能体）"
        # taskTypeLabel 确定性纠偏（LLM 抖动标签被重写为映射值）
        assert frame["targetPlans"] == AGENT_TASKS_RECTIFIED
        assert updates == [(SID, {"headline": "T-17,T-21的处置方案（智能体）",
                                  "targetPlans": AGENT_TASKS_RECTIFIED})]
        assert "error" not in frame

    async def test_agent_failure_falls_back_to_operator(self, monkeypatch):
        """LLM 失败（构建/超时/校验拒）→ WARN 回退算子链：headline 无后缀。"""
        published, updates, calls = _install_service_mocks(
            monkeypatch, agent_exc=PlanAgentError("invoke failed: TimeoutError")
        )
        r = await svc.generate_and_dispatch(["T-17"], "派艇前出查证")
        # 回退后摘要=算子方案摘要（方案必达）
        assert r == SUMMARY and calls["plan"]
        assert published[0]["headline"] == "T-17的处置方案"
        assert updates[0][1]["targetPlans"][0]["targetUuids"] == ["T-17"]
        # 回退链 planText 纯行式（_append_operator_section 已无调用点——
        # 「## 值班员处置指令」尾部追加段破坏三行结构，随行式化退役）
        assert updates[0][1]["targetPlans"][0]["planText"] == PLAN_TEXT_T17
        assert "## 值班员处置指令" not in updates[0][1]["targetPlans"][0]["planText"]

    async def test_agent_no_card_falls_back(self, monkeypatch):
        """无研判卡 → 回退算子链统一 ⚠️ 语义（不触 LLM）。"""
        published, _, calls = _install_service_mocks(monkeypatch, card=None)
        r = await svc.generate_and_dispatch(["T-17"], "派艇")
        assert r.startswith("⚠️") and "无研判态势卡" in r
        assert calls["agent"] == [] and published == []

    async def test_agent_all_missing_falls_back_error_frame(self, monkeypatch):
        """全目标 missing → 回退算子链既有 error 帧语义（窗口过期）。"""
        published, _, calls = _install_service_mocks(
            monkeypatch, schemas={"T-17": None}
        )
        r = await svc.generate_and_dispatch(["T-17"], "派艇")
        assert r.startswith("⚠️") and "不在航迹窗口" in r
        assert calls["agent"] == []
        assert "不在航迹窗口" in published[0]["error"]

    async def test_agent_scenario_failure_falls_back(self, monkeypatch):
        """想定/知识库不可得 → 回退算子链（算子链内 scenario 同炸 → 统一
        ⚠️ + error 帧语义；mock 环境 c2 客户端无真实本地兜底回退）。"""
        published, _, calls = _install_service_mocks(monkeypatch)

        async def boom_scenario():
            raise RuntimeError("scenario down")

        monkeypatch.setattr(svc, "aget_scenario", boom_scenario)
        r = await svc.generate_and_dispatch(["T-17"], "派艇")
        assert calls["agent"] == []
        assert r.startswith("⚠️") and "方案算子不可达" in r
        assert "方案算子不可达" in published[0]["error"]

    async def test_agent_research_failure_degrades_in_material(
        self, monkeypatch
    ):
        """综合算子失败 → 材料逐目标标注「研判不可得」，不阻断智能体。"""
        published, _, calls = _install_service_mocks(
            monkeypatch, situation_exc=RuntimeError("situation op down")
        )
        r = await svc.generate_and_dispatch(["T-17"], "派艇")
        assert r == AGENT_SUMMARY and len(calls["agent"]) == 1
        assert calls["agent"][0].count("（研判不可得）") >= 2
        assert published[0]["headline"].endswith("（智能体）")

    async def test_agent_operator_reference_gets_clean_backfill(
        self, monkeypatch
    ):
        """滤 None 契约守护：单目标 summary 缺 threat（算子侧降级）→ 材料
        该目标「（研判不可得）」行在，但 plan 算子回灌不含该键（operator
        契约 IntentResult/ThreatResult 值非 Optional，null 值 422）。"""
        degraded = {
            "globalThreatLevel": "high", "globalLevelLabel": "重要",
            "targetSummaries": [
                # T-17 有意图无威胁（threat 键缺失 → None）
                {"uuid": "T-17",
                 "intent": SITUATION_RESULT["targetSummaries"][0]["intent"]},
                {"uuid": "T-21",
                 "intent": SITUATION_RESULT["targetSummaries"][1]["intent"],
                 "threat": SITUATION_RESULT["targetSummaries"][1]["threat"]},
            ],
        }
        _, _, calls = _install_service_mocks(
            monkeypatch, situation_result=degraded
        )
        r = await svc.generate_and_dispatch(["T-17", "T-21"], "派艇")
        assert r == AGENT_SUMMARY and len(calls["agent"]) == 1
        mat = calls["agent"][0]
        # 材料口径：T-17 意图行有值、威胁行「（研判不可得）」
        assert "对抗活动" in mat and mat.count("（研判不可得）") == 1
        # 回灌口径：intentResults 两目标、threatResults 仅 T-21（滤 None）
        assert set(calls["plan"][0]["intent_results"]) == {"T-17", "T-21"}
        assert set(calls["plan"][0]["threat_results"]) == {"T-21"}

    async def test_agent_publish_failure_still_returns_summary(
        self, monkeypatch
    ):
        """推送失败：方案已回填（真相源），返回摘要不抛。"""
        published, updates, _ = _install_service_mocks(
            monkeypatch, fail_publish=True
        )
        r = await svc.generate_and_dispatch(["T-17"], "派艇")
        assert r == AGENT_SUMMARY and published == []
        assert len(updates) == 1

    def test_prompt_plan_text_line_format(self):
        """完整链 system prompt 的 planText 行式格式段与快速路径同构（防回归）。"""
        assert "## planText 行式格式" in PLAN_AGENT_SYSTEM_PROMPT
        assert "60~200" in PLAN_AGENT_SYSTEM_PROMPT
        assert "120~400" not in PLAN_AGENT_SYSTEM_PROMPT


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

            _install_service_mocks(monkeypatch)

            async def boom():
                raise RuntimeError("op down")

            monkeypatch.setattr(svc, "aget_scenario", boom)
            await svc.generate_and_dispatch(["T-17"])
            err_span = self._last_span()
            assert err_span["ok"] is False
            assert err_span["error_text"] and "⚠️" in err_span["error_text"]
            assert err_span["output_summary"] is None
        finally:
            recorder.reset_for_test()

    async def test_agent_path_span_names_plan_agent(self, monkeypatch):
        """智能体路径 span agent=plan_agent（W1 流水 agent 列表含此值）；
        LLM 失败回退后仍算智能体轮（调用方语义）。"""
        recorder.reset_for_test()
        try:
            _install_service_mocks(monkeypatch)
            await svc.generate_and_dispatch(["T-17"], "派艇")
            span = self._last_span()
            assert span["ok"] is True and span["agent"] == "plan_agent"
            assert span["request"]["suggestions"] == "派艇"

            _install_service_mocks(monkeypatch, agent_exc=PlanAgentError("超时"))
            await svc.generate_and_dispatch(["T-17"], "派艇")
            span = self._last_span()
            assert span["agent"] == "plan_agent" and span["ok"] is True
        finally:
            recorder.reset_for_test()


# ============ route_to_coa（主控侧 @tool，两参） ============


class TestRouteToCoa:
    async def test_success_wraps_result(self, monkeypatch):
        async def fake_dispatch(targets, suggestions=""):
            assert targets == ["T-17", "T-21"]
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke(
            {"targets": ["T-17", "T-21"]}
        )
        assert out.startswith("[处置方案已生成 · 目标 T-17,T-21]")
        assert SUMMARY in out

    async def test_suggestion_passthrough(self, monkeypatch):
        calls = []

        async def fake_dispatch(targets, suggestions=""):
            calls.append((targets, suggestions))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        await tools_mod.route_to_coa.ainvoke(
            {"targets": ["T-17"], "suggestion": "派艇前出查证"}
        )
        assert calls == [(["T-17"], "派艇前出查证")]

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

        async def fake_dispatch(targets, suggestions=""):
            calls.append(list(targets))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["", "T-17"]})
        assert calls == [["T-17"]]
        assert out.startswith("[处置方案已生成 · 目标 T-17]")

    async def test_warning_result_passthrough(self, monkeypatch):
        async def fake_dispatch(targets, suggestions=""):
            return "⚠️ 当前无研判态势卡，无法关联处置方案"

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "[处置方案已生成" not in out

    async def test_coa_error_wrapped(self, monkeypatch):
        async def boom(targets, suggestions=""):
            raise CoaAgentError("LLM 超时")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "C_COA_ERROR" in out

    async def test_unexpected_crash_wrapped(self, monkeypatch):
        async def boom(targets, suggestions=""):
            raise RuntimeError("意外崩溃")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"targets": ["T-17"]})
        assert out.startswith("⚠️") and "C_UNKNOWN" in out


# ============ 逐目标威胁上跳自动推方案（graph._maybe_auto_coa 正向用例） ============


@pytest.fixture()
def auto_coa_state():
    """隔离 graph 模块级状态（上轮等级记忆/冷却起点/任务集）。"""
    from app.agent.subagent.maritime import graph as graph_mod

    saved = graph_mod._last_auto_coa_ts
    graph_mod._last_auto_coa_ts = 0.0
    graph_mod._prev_levels.clear()
    yield graph_mod
    for t in list(graph_mod._AUTO_COA_TASKS):
        t.cancel()
    graph_mod._AUTO_COA_TASKS.clear()
    graph_mod._prev_levels.clear()
    graph_mod._last_auto_coa_ts = saved


_MATRIX = {
    "T-17": {"uuid": "T-17", "threatIndex": 0.82, "threatLevel": "high"},
    "T-21": {"uuid": "T-21", "threatIndex": 0.30, "threatLevel": "low"},
}


class TestAutoCoa:
    """逐目标威胁上跳自动推方案：与上轮比较任一目标等级**上升**（任何档位
    上跳，含 low→moderate），或**首轮**（无上轮记录）threatLevel∈{high,
    severe} → fire-and-forget 调 generate_and_dispatch（fired 逐目标各成
    一组——弹药额度独立核算、任务不合并；指令空串走快速路径）。记忆恒推进
    （冷却挡推不回滚）；300s 冷却防多目标交替上跳风暴。"""

    @staticmethod
    def _patch_dispatch(monkeypatch):
        calls = []

        async def fake_dispatch(targets, suggestions=""):
            calls.append((targets, suggestions))
            return SUMMARY

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        return calls

    async def test_first_round_high_triggers_dispatch(
        self, monkeypatch, auto_coa_state
    ):
        """首轮（无上轮基准）：high/severe 达标触发、low/moderate 不触发。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX)
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        # 目标筛选：仅首轮 high 的 T-17，fired 逐目标各成一组下发；指令空串
        assert calls == [([["T-17"]], "")]

    async def test_first_round_severe_triggers_dispatch(
        self, monkeypatch, auto_coa_state
    ):
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        matrix = {
            "T-17": {"uuid": "T-17", "threatLevel": "high"},
            "T-21": {"uuid": "T-21", "threatLevel": "severe"},
        }
        await graph_mod._maybe_auto_coa(matrix)
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [([["T-17"], ["T-21"]], "")]

    async def test_first_round_moderate_no_dispatch(
        self, monkeypatch, auto_coa_state
    ):
        """首轮 moderate/low：未达 {high,severe} 档不触发（宁可漏推不瞎推）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        matrix = {
            "T-17": {"uuid": "T-17", "threatLevel": "moderate"},
            "T-21": {"uuid": "T-21", "threatLevel": "low"},
        }
        await graph_mod._maybe_auto_coa(matrix)
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [] and not graph_mod._AUTO_COA_TASKS

    async def test_same_level_second_round_no_dispatch(
        self, monkeypatch, auto_coa_state
    ):
        """恒 high 第二轮不触发（上跳语义核心：无上升即不推，T-17 剧本
        恒 high 只推首轮）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX)
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert len(calls) == 1
        await graph_mod._maybe_auto_coa(_MATRIX)  # 同等级第二轮
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert len(calls) == 1

    async def test_uplift_triggers_dispatch(self, monkeypatch, auto_coa_state):
        """moderate→high 上跳触发（上升即推）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa({
            "T-17": {"uuid": "T-17", "threatLevel": "moderate"},
            "T-21": {"uuid": "T-21", "threatLevel": "low"},
        })
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []
        await graph_mod._maybe_auto_coa(_MATRIX)  # T-17 moderate→high
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [([["T-17"]], "")]

    async def test_low_to_moderate_uplift_triggers(
        self, monkeypatch, auto_coa_state
    ):
        """最小档位上跳（low→moderate）也触发（任何上升即推）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(
            {"T-21": {"uuid": "T-21", "threatLevel": "low"}})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []
        await graph_mod._maybe_auto_coa(
            {"T-21": {"uuid": "T-21", "threatLevel": "moderate"}})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == [([["T-21"]], "")]

    async def test_cooldown_blocks_but_memory_advances(
        self, monkeypatch, auto_coa_state
    ):
        """冷却窗内上跳挡推但记忆恒推进：冷却期内跃变丢失由下一次跃变兜底
        （防风暴优先）；冷却后同等级不重推（记忆已是高档）。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(
            {"T-17": {"uuid": "T-17", "threatLevel": "moderate"}})
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []
        graph_mod._last_auto_coa_ts = time.monotonic()  # 模拟刚触发过
        await graph_mod._maybe_auto_coa(_MATRIX)  # 冷却内上跳：挡推
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []
        assert graph_mod._prev_levels == {"T-17": "high", "T-21": "low"}
        graph_mod._last_auto_coa_ts = 0.0  # 冷却结束
        await graph_mod._maybe_auto_coa(_MATRIX)  # 同等级无上跳不推
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert calls == []

    async def test_target_reappear_judged_as_first_round(
        self, monkeypatch, auto_coa_state
    ):
        """目标消失（记忆清除）后重现按首轮判：重现 high 再触发。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(_MATRIX)
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert len(calls) == 1
        await graph_mod._maybe_auto_coa({})  # 目标消失
        assert graph_mod._prev_levels == {}
        graph_mod._last_auto_coa_ts = 0.0
        await graph_mod._maybe_auto_coa(_MATRIX)  # 重现按首轮判
        await asyncio.gather(*graph_mod._AUTO_COA_TASKS)
        assert len(calls) == 2

    async def test_empty_matrix_safe(self, monkeypatch, auto_coa_state):
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa({})
        assert calls == [] and not graph_mod._AUTO_COA_TASKS

    async def test_missing_level_keys_safe(self, monkeypatch, auto_coa_state):
        """matrix 条目缺 threatLevel/uuid 键：安全跳过不触发不抛。"""
        graph_mod = auto_coa_state
        calls = self._patch_dispatch(monkeypatch)
        await graph_mod._maybe_auto_coa(
            {"T-17": {"uuid": "T-17"}, "X": {"threatLevel": "severe"}}
        )
        assert calls == [] and not graph_mod._AUTO_COA_TASKS
