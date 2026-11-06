"""文书与报告生成智能体（report_agent）单测：prompt 契约 / 单例缓存 /
generate_and_dispatch 六态（查不到 / 日志拉取失败 / 无方案 / LLM 失败 /
成功帧+回填 / 推送失败）+ override 优先 + 并发去重 + 永不抛。

纯内存（service 命名空间 mock，不触 MySQL/Redis/LLM/HTTP）——范式镜像
test_coa_agent.py。
"""
from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage

from app.agent.subagent.coa_agent.render import format_structured_plan
from app.agent.subagent.report_agent import agent as agent_mod
from app.agent.subagent.report_agent import service as svc
from app.agent.subagent.report_agent.agent import reset_report_agent
from app.agent.subagent.report_agent.exceptions import ReportAgentError
from app.agent.subagent.report_agent.prompts import REPORT_AGENT_SYSTEM_PROMPT
from app.c2 import client as c2_mod

pytestmark = pytest.mark.no_db_reset

SID = "37"
REPORT_MD = (
    "# 任务简报：态势处置复盘（37 T-17 越核心禁区）\n\n## 一、任务概况\n任务完成。\n\n"
    "## 二、处置方案回顾\nVHF 通告驱离+双艇梯次拦截。\n\n## 三、执行过程纪实\n"
    "雷达发现→研判定级→方案生成→拦截→查证→终结。\n\n"
    "## 四、处置成效评估\n响应 45s，拦截成功。\n\n## 五、经验与改进建议\n保持双艇协同。"
)

CARD = {
    "situation_id": SID,
    "priority": "P1",
    "headline": "T-17 无AIS走私快艇逼近禁航区",
    "generated_at": "2026-11-05T15:00:00+08:00",
    "targets": [
        {
            "tid": "T-17", "name": "无AIS走私快艇", "iff": "hostile",
            "intent_label": "走私突防", "threat_index": 0.66,
            "threat_level_label": "高",
        },
        {
            "tid": "T-21", "name": "过路商船", "iff": "unknown",
            "intent_label": "过境", "threat_index": 0.30,
            "threat_level_label": "低",
        },
    ],
}

# 结构化处置指令（targets-only 下发载荷样本；coa_md 已废除）
STRUCTURED = {
    "situation_id": SID,
    "targets": [
        {
            "tid": "T-17", "name": "无AIS走私快艇", "tactic_ids": ["T01", "T03"],
            "tactics": "红外广域搜索确认+双艇协同包夹",
            "policy_note": "采纳值班员指令保持 500 米距离",
            "soft_kills": [],
            "intercept_layers": [],
            "actions": [
                {"action_id": "A1", "actor": "海警执法艇",
                 "time_offset": 30, "instruction": "VHF 双语通告驱离"},
            ],
        },
    ],
}
# 指挥员修改版（override 优先注入语义用）
OVERRIDE = {
    "situation_id": SID,
    "targets": [
        {"tid": "T-17", "name": "无AIS走私快艇", "tactic_ids": ["T02"],
         "tactics": "光电定向取证", "policy_note": "指挥员改为取证优先"},
    ],
}
PLAN_TEXT = format_structured_plan(STRUCTURED)
OVERRIDE_TEXT = format_structured_plan(OVERRIDE)

TASK_LOG = {
    "task": {"task_id": "TASK-37-101", "situation_id": SID, "duration_s": 1200},
    "outcome": {"result": "success", "summary": "主要威胁目标被有效控制"},
    "execution_timeline": [{"t_offset_s": 0, "action": "发现目标"}],
    "kpis": {"detection_to_assess_s": 40, "intercept_success_rate": 1.0},
}

RECORD = {
    "situation_id": SID,
    "coa_structured_json": STRUCTURED,
    "coa_override_json": None,
    "coa_override_at": None,
    "report_md": None,
    "report_generated_at": None,
    "expert_review": None,
    "expert_reviewed_at": None,
    "card_json": CARD,
}


class FakeAgent:
    async def ainvoke(self, messages, config):
        # LangChain 真实语义：messages 是 BaseMessage 实例（生产码访问 .content）
        return {"messages": [AIMessage(content=REPORT_MD)]}


@pytest.fixture(autouse=True)
def _reset():
    reset_report_agent()
    yield
    reset_report_agent()


# ============ prompt 契约 ============


class TestPrompt:
    def test_prompt_contract(self):
        p = REPORT_AGENT_SYSTEM_PROMPT
        # 角色（文书席）与输入材料（执行日志 + 处置指令注入 HumanMessage）
        assert "文书与报告生成智能体" in p
        assert "【任务执行过程日志】" in p and "【处置指令】" in p
        # 简报五节硬约束
        assert "任务概况" in p and "处置方案回顾" in p and "执行过程纪实" in p
        assert "处置成效评估" in p and "经验与改进建议" in p
        # 铁律：数字取自材料禁编造 / partial 不美化 / 纯 md 输出
        assert "禁止编造" in p and "不得美化" in p and "纯 markdown" in p
        # 铁律：战术名称原文复述（以「战术：」行为准，防 LLM 用 policy_note
        # 建议战术顶替实际下发战术）
        assert "原文引用" in p and "「战术：」行" in p


# ============ 单例缓存 ============


class TestSingleton:
    async def test_singleton_cached(self, monkeypatch):
        calls = []

        async def fake_build():
            calls.append(1)
            return FakeAgent()

        monkeypatch.setattr(agent_mod, "_build_report_agent", fake_build)
        a1 = await agent_mod.get_report_agent()
        a2 = await agent_mod.get_report_agent()
        assert a1 is a2 and len(calls) == 1


# ============ ainvoke（成功/空输出/异常包装） ============


class TestAinvoke:
    async def test_invoke_returns_md(self, monkeypatch):
        monkeypatch.setattr(agent_mod, "_agent", FakeAgent())
        md = await agent_mod.ainvoke_report_agent(
            TASK_LOG, PLAN_TEXT, CARD["headline"]
        )
        assert md == REPORT_MD

    async def test_invoke_empty_raises(self, monkeypatch):
        class EmptyAgent:
            async def ainvoke(self, messages, config):
                return {"messages": [AIMessage(content="")]}

        monkeypatch.setattr(agent_mod, "_agent", EmptyAgent())
        with pytest.raises(ReportAgentError):
            await agent_mod.ainvoke_report_agent(TASK_LOG, PLAN_TEXT, "标题")


# ============ render 序列化（report 注入源） ============


class TestPlanRender:
    def test_format_structured_plan_targets_only(self):
        text = format_structured_plan(STRUCTURED)
        # 头部 + 目标块 + 战术 + 策略 + 行动行（targets-only 契约内容）
        assert f"[处置指令·态势 {SID}]" in text and "1 目标" in text
        assert "目标 T-17 无AIS走私快艇" in text
        assert "战术：红外广域搜索确认+双艇协同包夹" in text
        assert "策略：采纳值班员指令保持 500 米距离" in text
        assert "行动 A1｜海警执法艇｜T+30s｜VHF 双语通告驱离" in text

    def test_format_structured_plan_empty(self):
        assert format_structured_plan(None) == ""


# ============ generate_and_dispatch（service 六态） ============


def _install_service_mocks(
    monkeypatch,
    *,
    record="unset",
    task_log="unset",
    invoke="ok",
    fail_publish=False,
):
    """mock service 命名空间（get_coa_record / fetch_task_log / c2 推送 /
    ainvoke_report_agent / update_report）。

    record："unset"→RECORD；None→查不到；Exception→DB 故障；
    无方案变体传 {"card_json": CARD, "coa_structured_json": None,
    "coa_override_json": None}。
    task_log："unset"→TASK_LOG；None→拉取失败。
    invoke："ok"→REPORT_MD；Exception→抛；callable→直挂原函数（捕获/门控型）。
    fail_publish：推送返 False。
    """
    published = []
    updates = []

    the_record = RECORD if record == "unset" else record
    the_log = TASK_LOG if task_log == "unset" else task_log

    async def fake_record(sid):
        if isinstance(the_record, Exception):
            raise the_record
        return the_record

    async def fake_fetch_log(sid):
        return the_log

    async def fake_push(envelope):
        if fail_publish:
            return False
        published.append(dict(envelope))
        return True

    if callable(invoke):
        fake_invoke = invoke  # 捕获型（received.append）与慢速型（Event 门控）直用
    elif invoke == "ok":
        async def fake_invoke(task_log, coa_plan_text, headline):
            return REPORT_MD
    else:
        async def fake_invoke(task_log, coa_plan_text, headline):
            raise ReportAgentError(f"invoke failed: {invoke}")

    async def fake_update(sid, md):
        updates.append((sid, md))
        return True

    monkeypatch.setattr(svc, "get_coa_record", fake_record)
    monkeypatch.setattr(c2_mod, "fetch_task_log", fake_fetch_log)
    monkeypatch.setattr(c2_mod, "push_report_result", fake_push)
    monkeypatch.setattr(svc, "ainvoke_report_agent", fake_invoke)
    monkeypatch.setattr(svc, "update_report", fake_update)
    return published, updates


class TestGenerateAndDispatch:
    async def test_not_found_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, record=None)
        await svc.generate_and_dispatch(SID)
        assert len(published) == 1
        frame = published[0]
        assert frame["type"] == "report_result" and frame["situation_id"] == SID
        assert frame.get("error") and "不存在" in frame["error"]
        assert "md" not in frame and "card" not in frame
        assert updates == []  # 未回填

    async def test_db_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(
            monkeypatch, record=RuntimeError("db down")
        )
        await svc.generate_and_dispatch(SID)  # 永不抛
        assert published[0].get("error") and "查询失败" in published[0]["error"]

    async def test_task_log_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, task_log=None)
        await svc.generate_and_dispatch(SID)
        assert len(published) == 1
        assert "日志" in published[0]["error"]

    async def test_no_coa_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(
            monkeypatch,
            record={"card_json": CARD, "coa_structured_json": None,
                    "coa_override_json": None},
        )
        await svc.generate_and_dispatch(SID)
        assert len(published) == 1
        assert "尚无处置方案" in published[0]["error"]

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(
            monkeypatch, invoke=TimeoutError("llm")
        )
        await svc.generate_and_dispatch(SID)
        assert "简报生成失败" in published[0]["error"]
        assert updates == []  # 未回填

    async def test_success_publishes_frame_with_card_summary(self, monkeypatch):
        received = []

        async def capture_invoke(task_log, coa_plan_text, headline):
            received.append((task_log, coa_plan_text, headline))
            return REPORT_MD

        published, updates = _install_service_mocks(
            monkeypatch, invoke=capture_invoke
        )
        await svc.generate_and_dispatch(SID)
        # 智能体入参：执行日志 + 结构化指令序列化文本 + 态势标题
        assert received == [(TASK_LOG, PLAN_TEXT, CARD["headline"])]
        assert "T-17" in received[0][1]  # 序列化含目标块
        # 回填（简报与态势关联）
        assert updates == [(SID, REPORT_MD)]
        # 帧：md + 关联态势卡摘要（四字段）+ source=generate
        frame = published[0]
        assert frame["type"] == "report_result" and frame["situation_id"] == SID
        assert frame["md"] == REPORT_MD
        assert frame["card"]["headline"] == CARD["headline"]
        assert frame["card"]["priority"] == "P1"
        assert {t["tid"] for t in frame["card"]["targets"]} == {"T-17", "T-21"}
        assert frame["source"] == "generate"  # 新生成帧 → 前端自动弹简报框

    async def test_override_takes_precedence_for_injection(self, monkeypatch):
        """指挥员修改版优先：override 存在时注入其序列化（实际下发的是它）。"""
        received = []

        async def capture_invoke(task_log, coa_plan_text, headline):
            received.append(coa_plan_text)
            return REPORT_MD

        record = dict(RECORD, coa_override_json=OVERRIDE)
        _install_service_mocks(monkeypatch, record=record, invoke=capture_invoke)
        await svc.generate_and_dispatch(SID)
        assert received == [OVERRIDE_TEXT]
        assert "光电定向取证" in received[0]

    async def test_push_failure_does_not_raise(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, fail_publish=True)
        await svc.generate_and_dispatch(SID)  # 永不抛（回填仍执行）
        assert published == []

    async def test_inflight_dedup(self, monkeypatch):
        """同 sid 生成中去重：第二次调用静默跳过（不产双帧）。"""
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow_invoke(task_log, coa_plan_text, headline):
            calls.append(1)
            started.set()
            await release.wait()
            return REPORT_MD

        published, _ = _install_service_mocks(monkeypatch, invoke=slow_invoke)
        t1 = asyncio.create_task(svc.generate_and_dispatch(SID))
        await started.wait()
        await svc.generate_and_dispatch(SID)  # in-flight：直接跳过
        release.set()
        await t1
        assert len(calls) == 1  # 智能体只跑一次
        assert len(published) == 1  # 帧只推一次
