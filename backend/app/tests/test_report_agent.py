"""文书与报告生成智能体（report_agent）单测：prompt 契约 / 单例缓存 /
ainvoke（成功/空输出）+ render 算子方案序列化 + generate_and_dispatch
八态（任务不存在 / DB 故障 / 无定稿方案 / 航迹拉取失败降级 / LLM 失败 /
成功帧+回填 / 推送失败 / in-flight 去重）。

纯内存（service 命名空间 mock，不触 MySQL/Redis/LLM/HTTP）——范式镜像
test_coa_agent.py。
"""
from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage

from app.agent.subagent.coa_agent.render import format_plan
from app.agent.subagent.report_agent import agent as agent_mod
from app.agent.subagent.report_agent import service as svc
from app.agent.subagent.report_agent.agent import reset_report_agent
from app.agent.subagent.report_agent.exceptions import ReportAgentError
from app.agent.subagent.report_agent.prompts import REPORT_AGENT_SYSTEM_PROMPT
from app.c2 import client as c2_mod

pytestmark = pytest.mark.no_db_reset

TID = "101"
SID = "37"
REPORT_MD = (
    "# 任务简报：任务处置复盘（任务 101 T-17 越核心禁区）\n\n## 一、任务概况\n任务完成。\n\n"
    "## 二、处置方案回顾\nVHF 通告驱离+双艇梯次拦截。\n\n## 三、执行过程纪实\n"
    "雷达发现→研判定级→方案生成→拦截→查证→终结。\n\n"
    "## 四、处置成效评估\n响应 45s，拦截成功。\n\n## 五、经验与改进建议\n保持双艇协同。"
)

# 关联态势卡（card_json，V1.0 3.1.5 situation 载荷结构）
CARD = {
    "situationId": SID,
    "headline": "T-17 无AIS走私快艇逼近禁航区",
    "createTime": "2026-11-20 15:00:00",
    "synthesis": {"globalThreatLevel": "severe", "globalLevelLabel": "严重"},
    "targets": [
        {"uuid": "T-17", "type": "boat", "typeLabel": "船", "domain": "surface",
         "iff": "hostile", "intentLabel": "攻击突防", "threatIndex": 0.82,
         "threatLevel": "severe", "threatLevelLabel": "严重",
         "intentConfidence": 0.86, "status": "ok"},
        {"uuid": "T-21", "type": "boat", "typeLabel": "船", "domain": "surface",
         "iff": "unknown", "intentLabel": "正常过境", "threatIndex": 0.30,
         "threatLevel": "low", "threatLevelLabel": "低",
         "intentConfidence": 0.70, "status": "ok"},
    ],
    "degradedTargets": [],
}

# 任务定稿方案（agent_tasks.plan_json：算子 generate_defense_plan 7.3 原文六键）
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
                 "pkEffective": 0.78, "distance": 2600.0,
                 "launch": 30.0, "intercept": 120.0, "feasible": True},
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
    "planText": "T-17 攻击突防，威胁严重，双艇梯次拦截；T-21 正常过境保持监视。",
}

# 目标历史航迹（c2 target-history 响应 data 形状）
HISTORY_T17 = {
    "uuid": "T-17", "type": "boat", "iff": "hostile", "rcs": 0.8,
    "domain": "surface",
    "tracks": [
        {"longitude": 121.62, "latitude": 31.21, "altitude": 0.0, "speed": 15.2},
        {"longitude": 121.63, "latitude": 31.215, "altitude": 0.0, "speed": 17.8},
    ],
}

# 任务表整行（agent_tasks，get_task 返回形状）
TASK = {
    "task_id": TID,
    "situation_id": SID,
    "plan_json": PLAN,
    "create_time": "2026-11-20 15:10:00",
    "report_md": None,
    "report_at": None,
    "enterprise_id": 1,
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
        # 角色（文书席）与三部分输入材料（方案定稿 + 目标航迹 + 态势标题）
        assert "文书与报告生成智能体" in p
        assert "处置方案定稿" in p and "目标历史航迹" in p and "态势标题" in p
        # 简报五节硬约束
        assert "任务概况" in p and "处置方案回顾" in p and "执行过程纪实" in p
        assert "处置成效评估" in p and "经验与改进建议" in p
        # 铁律：数字取自材料禁编造 / 航迹缺失如实说明 / 纯 md 输出
        assert "禁止编造" in p and "数据不可得" in p and "纯 markdown" in p
        # 铁律：处置安排逐目标原文复述（拦截梯次/软杀伤不得省略改写）
        assert "逐目标复述" in p and "不得省略、不得改写" in p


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
            svc._tracks_md({"T-17": HISTORY_T17}), format_plan(PLAN),
            CARD["headline"],
        )
        assert md == REPORT_MD

    async def test_invoke_empty_raises(self, monkeypatch):
        class EmptyAgent:
            async def ainvoke(self, messages, config):
                return {"messages": [AIMessage(content="")]}

        monkeypatch.setattr(agent_mod, "_agent", EmptyAgent())
        with pytest.raises(ReportAgentError):
            await agent_mod.ainvoke_report_agent("材料", "方案", "标题")

    async def test_invoke_failure_wrapped(self, monkeypatch):
        class BoomAgent:
            async def ainvoke(self, messages, config):
                raise TimeoutError("llm 挂了")

        monkeypatch.setattr(agent_mod, "_agent", BoomAgent())
        with pytest.raises(ReportAgentError):
            await agent_mod.ainvoke_report_agent("材料", "方案", "标题")


# ============ render 算子方案序列化（report 注入源） ============


class TestPlanRender:
    def test_format_plan_operator_six_keys(self):
        text = format_plan(PLAN)
        # 全局概览行
        assert "[全局] 威胁等级 严重" in text and "目标 2 个：拦截 1 / 监视 1" in text
        # 逐目标块：威胁行 + 策略 + 软杀伤 + 拦截梯次 + 行动时序
        assert "目标 T-17（攻击突防·威胁 严重 0.8）" in text
        assert "策略：双艇梯次拦截，保持 500 米距离" in text
        assert "软杀伤： 光电干扰系统 光电干扰 [软杀伤] 距离1800.0m" in text
        assert "拦截： 海警执法艇 拦截管制 [中程] 距离2600.0m" in text
        assert "行动 T+30s｜海警执法艇｜VHF 双语通告驱离" in text
        # monitorOnly 目标
        assert "目标 T-21" in text and "处置方式：仅跟踪监视" in text
        # 时间线 / 资源消耗 / 方案全文三块
        assert "【时间线】" in text and "【资源消耗】" in text
        assert "【方案全文】" in text and "双艇梯次拦截" in text

    def test_format_plan_empty(self):
        assert format_plan(None) == ""
        assert format_plan({}) == ""

    def test_tracks_md_missing_history_marked(self):
        """航迹拉取失败（None）→ 材料如实标「数据不可得」（禁编造）。"""
        md = svc._tracks_md({"T-17": None, "T-21": HISTORY_T17})
        assert "T-17" in md and "数据不可得" in md
        assert "121.63" in md and "17.8" in md  # 在库目标逐点列出
        assert svc._tracks_md({}) == "（方案内无目标条目）"


# ============ generate_and_dispatch（service 八态） ============


def _install_service_mocks(
    monkeypatch,
    *,
    task="unset",
    card="unset",
    history=None,
    invoke="ok",
    fail_publish=False,
):
    """mock service 命名空间（get_task / get_card_by_uuid / c2 航迹与推送 /
    ainvoke_report_agent / update_task_report）。

    task："unset"→TASK；None→查不到；Exception→DB 故障；dict→无方案等变体。
    card："unset"→CARD；None→关联卡缺席（降级空标题）。
    history：aget_target_history 返回值（None=拉取失败降级）。
    invoke："ok"→REPORT_MD；Exception→抛；callable→直挂原函数（捕获/门控型）。
    fail_publish：推送返 False。
    """
    published = []
    updates = []

    the_task = TASK if task == "unset" else task
    the_card = CARD if card == "unset" else card

    async def fake_task(tid):
        if isinstance(the_task, Exception):
            raise the_task
        return the_task

    async def fake_card(sid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_history(uuid, last_minutes=5):
        return history

    async def fake_push(envelope):
        if fail_publish:
            return False
        published.append(dict(envelope))
        return True

    if callable(invoke):
        fake_invoke = invoke  # 捕获型（received.append）与慢速型（Event 门控）直用
    elif invoke == "ok":
        async def fake_invoke(tracks_md, plan_text, headline):
            return REPORT_MD
    else:
        async def fake_invoke(tracks_md, plan_text, headline):
            raise ReportAgentError(f"invoke failed: {invoke}")

    async def fake_update(tid, md):
        updates.append((tid, md))
        return True

    monkeypatch.setattr(svc, "get_task", fake_task)
    monkeypatch.setattr(svc, "get_card_by_uuid", fake_card)
    monkeypatch.setattr(c2_mod, "aget_target_history", fake_history)
    monkeypatch.setattr(c2_mod, "push_report_result", fake_push)
    monkeypatch.setattr(svc, "ainvoke_report_agent", fake_invoke)
    monkeypatch.setattr(svc, "update_task_report", fake_update)
    return published, updates


class TestGenerateAndDispatch:
    async def test_task_not_found_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, task=None)
        await svc.generate_and_dispatch(TID)
        assert len(published) == 1
        frame = published[0]
        assert frame["taskId"] == TID
        assert frame.get("error") and "不存在" in frame["error"]
        # md/error 恰一；error 帧仍带 source（3.2.4 必填，服务端补 generate）
        assert "md" not in frame and frame["source"] == "generate"
        assert updates == []  # 未回填

    async def test_task_db_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(
            monkeypatch, task=RuntimeError("db down")
        )
        await svc.generate_and_dispatch(TID)  # 永不抛
        assert published[0].get("error") and "任务查询失败" in published[0]["error"]

    async def test_no_plan_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(
            monkeypatch, task=dict(TASK, plan_json=None),
        )
        await svc.generate_and_dispatch(TID)
        assert len(published) == 1
        assert "无定稿方案" in published[0]["error"]

    async def test_card_failure_degrades_empty_headline(self, monkeypatch):
        """关联卡查询失败不阻断简报（降级空标题）。"""
        received = []

        async def capture_invoke(tracks_md, plan_text, headline):
            received.append(headline)
            return REPORT_MD

        _install_service_mocks(
            monkeypatch, card=RuntimeError("db down"), invoke=capture_invoke
        )
        await svc.generate_and_dispatch(TID)  # 不抛、不走 error 帧
        assert received == [""]

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(
            monkeypatch, invoke=TimeoutError("llm")
        )
        await svc.generate_and_dispatch(TID)
        assert "任务简报生成失败" in published[0]["error"]
        assert updates == []  # 未回填

    async def test_success_publishes_frame(self, monkeypatch):
        received = []

        async def capture_invoke(tracks_md, plan_text, headline):
            received.append((tracks_md, plan_text, headline))
            return REPORT_MD

        published, updates = _install_service_mocks(
            monkeypatch, history=HISTORY_T17, invoke=capture_invoke
        )
        await svc.generate_and_dispatch(TID)
        # 智能体入参：航迹材料 md + 算子方案序列化文本 + 关联卡标题
        tracks_md, plan_text, headline = received[0]
        assert "T-17" in tracks_md and "121.63" in tracks_md
        assert "目标 T-17（攻击突防·威胁 严重 0.8）" in plan_text
        assert headline == CARD["headline"]
        # 回填（简报与任务关联）
        assert updates == [(TID, REPORT_MD)]
        # 帧：taskId + md + source=generate（无 card 键——卡关联经 situationId 自查）
        frame = published[0]
        assert frame == {"taskId": TID, "md": REPORT_MD, "source": "generate"}

    async def test_missing_history_degrades_not_blocks(self, monkeypatch):
        """航迹拉取失败（None）→ 材料标「数据不可得」，简报照常生成。"""
        received = []

        async def capture_invoke(tracks_md, plan_text, headline):
            received.append(tracks_md)
            return REPORT_MD

        published, _ = _install_service_mocks(
            monkeypatch, history=None, invoke=capture_invoke
        )
        await svc.generate_and_dispatch(TID)
        assert "数据不可得" in received[0]
        assert published[0]["md"] == REPORT_MD

    async def test_push_failure_does_not_raise(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, fail_publish=True)
        await svc.generate_and_dispatch(TID)  # 永不抛（回填仍执行）
        assert published == []
        assert updates == [(TID, REPORT_MD)]

    async def test_inflight_dedup(self, monkeypatch):
        """同 taskId 生成中去重：第二次调用静默跳过（不产双帧）。"""
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow_invoke(tracks_md, plan_text, headline):
            calls.append(1)
            started.set()
            await release.wait()
            return REPORT_MD

        published, _ = _install_service_mocks(monkeypatch, invoke=slow_invoke)
        t1 = asyncio.create_task(svc.generate_and_dispatch(TID))
        await started.wait()
        await svc.generate_and_dispatch(TID)  # in-flight：直接跳过
        release.set()
        await t1
        assert len(calls) == 1  # 智能体只跑一次
        assert len(published) == 1  # 帧只推一次
