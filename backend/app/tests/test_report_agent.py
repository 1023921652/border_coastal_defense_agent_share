"""文书与报告生成智能体（report_agent）单测：prompt 契约 / 单例缓存 /
ainvoke（成功/空输出/四段材料拼装）+ render 算子方案序列化 + 态势卡
序列化 _situation_card_md + generate_and_dispatch 九态（任务不存在 /
DB 故障 / 无定稿方案 / card_json 畸形降级 / 航迹拉取失败降级 / LLM 失败 /
成功帧+回填 / 推送失败 / in-flight 去重 / 双版方案并列与目标并集）。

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

# 任务定稿方案（卡行 coa_override_json 的方案部分：coa-post 落库，
# tasks 新契约；format_plan 只取 headline/targetPlans，taskId 审计键静默忽略）
PLAN = {
    "situationId": SID,
    "headline": "T-17,T-21的处置方案",
    "targetPlans": [
        {
            "targetUuids": ["T-17"], "taskType": "intercept",
            "taskTypeLabel": "拦截",
            "planText": "T-17 攻击突防，威胁严重，双艇梯次拦截，保持 500 米距离。",
            "equipments": [
                {"equipmentType": "舰载侦察无人机", "equipmentTypeCode": "UNIT-UAV",
                 "domain": "air", "quantity": 2},
                {"equipmentType": "无人拦截艇", "equipmentTypeCode": "UNIT-USV",
                 "domain": "surface", "quantity": 1},
            ],
        },
        {
            "targetUuids": ["T-21"], "taskType": "monitor",
            "taskTypeLabel": "监视",
            "planText": "T-21 正常过境，保持跟踪监视。",
            "equipments": [],
        },
    ],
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

# 卡整行（situation_cards，get_card_by_task_id 返回形状——agent_tasks 已退役，
# 任务链归一卡上）：双版方案并列注入（structured=系统初稿 /
# override=coa-post 指挥员定稿），态势卡 card_json 全卡序列化
TASK_CARD_ROW = {
    "task_id": TID,
    "situation_id": SID,
    "card_json": CARD,
    "coa_override_json": PLAN,
    "coa_structured_json": None,
    "report_md": None,
}

# 系统初稿变体（比定稿多 T-33、装备/文本不同——双版对比与目标并集用例）
PLAN_STRUCT = {
    "situationId": SID,
    "headline": "T-17,T-21,T-33的处置方案",
    "targetPlans": [
        {
            "targetUuids": ["T-17", "T-33"], "taskType": "intercept",
            "taskTypeLabel": "拦截",
            "planText": "初稿：T-17/T-33 三艇梯次拦截。",
            "equipments": [
                {"equipmentType": "无人拦截艇", "equipmentTypeCode": "UNIT-USV",
                 "domain": "surface", "quantity": 3},
            ],
        },
        {
            "targetUuids": ["T-21"], "taskType": "monitor",
            "taskTypeLabel": "监视",
            "planText": "初稿：保持跟踪监视。",
            "equipments": [],
        },
    ],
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
        # 角色（文书席）与四部分输入材料（态势卡 + 双版方案 + 目标航迹）
        assert "文书与报告生成智能体" in p
        assert "关联态势卡" in p and "目标历史航迹" in p
        assert "系统生成初稿" in p and "指挥员修改定稿" in p
        # 简报五节硬约束
        assert "任务概况" in p and "处置方案回顾" in p and "执行过程纪实" in p
        assert "处置成效评估" in p and "经验与改进建议" in p
        # 铁律：数字取自材料禁编造 / 航迹缺失如实说明 / 纯 md 输出
        assert "禁止编造" in p and "数据不可得" in p and "纯 markdown" in p
        # 铁律：处置安排逐目标原文复述（拦截梯次/软杀伤不得省略改写）
        assert "逐目标复述" in p and "不得省略、不得改写" in p
        # 复盘核心：两版并存须点出指挥员修改要点
        assert "修改要点" in p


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


class CapturingAgent:
    """捕获注入 messages 供拼装断言（FakeAgent 只验证返回值）。"""

    def __init__(self):
        self.captured = None

    async def ainvoke(self, messages, config):
        self.captured = messages
        return {"messages": [AIMessage(content=REPORT_MD)]}


class TestAinvoke:
    async def test_invoke_returns_md(self, monkeypatch):
        monkeypatch.setattr(agent_mod, "_agent", FakeAgent())
        md = await agent_mod.ainvoke_report_agent(
            svc._situation_card_md(CARD), format_plan(PLAN), None,
            svc._tracks_md({"T-17": HISTORY_T17}),
        )
        assert md == REPORT_MD

    async def test_invoke_composes_four_sections(self, monkeypatch):
        """四段材料拼装：段标题与 prompt「## 输入」声明严格一致。"""
        cap = CapturingAgent()
        monkeypatch.setattr(agent_mod, "_agent", cap)
        await agent_mod.ainvoke_report_agent(
            "态势卡材料", "系统初稿材料", "指挥员定稿材料", "航迹材料"
        )
        content = cap.captured["messages"][0].content
        assert "【关联态势卡】\n态势卡材料" in content
        assert "【处置方案（系统生成初稿）】\n系统初稿材料" in content
        assert "【处置方案（指挥员修改定稿）】\n指挥员定稿材料" in content
        assert "【目标历史航迹】\n航迹材料" in content

    async def test_invoke_none_plans_use_placeholders(self, monkeypatch):
        """单/双版缺失 → 占位文案（复盘仍可进行，材料缺失如实呈现）。"""
        cap = CapturingAgent()
        monkeypatch.setattr(agent_mod, "_agent", cap)
        await agent_mod.ainvoke_report_agent("态势卡材料", None, None, "航迹材料")
        content = cap.captured["messages"][0].content
        assert "（无系统方案记录）" in content
        assert "（方案未经指挥员修改，以系统生成版为定稿）" in content

    async def test_invoke_empty_raises(self, monkeypatch):
        class EmptyAgent:
            async def ainvoke(self, messages, config):
                return {"messages": [AIMessage(content="")]}

        monkeypatch.setattr(agent_mod, "_agent", EmptyAgent())
        with pytest.raises(ReportAgentError):
            await agent_mod.ainvoke_report_agent("材料", "初稿", "定稿", "航迹")

    async def test_invoke_failure_wrapped(self, monkeypatch):
        class BoomAgent:
            async def ainvoke(self, messages, config):
                raise TimeoutError("llm 挂了")

        monkeypatch.setattr(agent_mod, "_agent", BoomAgent())
        with pytest.raises(ReportAgentError):
            await agent_mod.ainvoke_report_agent("材料", "初稿", "定稿", "航迹")


# ============ render 算子方案序列化（report 注入源） ============


class TestPlanRender:
    def test_format_plan_three_key_tasks(self):
        text = format_plan(PLAN)
        # 方案标题 + 逐任务块（taskTypeLabel·装备聚合·任务级 planText 原文）
        assert "【方案标题】T-17,T-21的处置方案" in text
        assert "任务 T-17（拦截）" in text
        assert "装备：舰载侦察无人机×2、无人拦截艇×1" in text
        assert "双艇梯次拦截，保持 500 米距离" in text
        # monitor 任务（equipments 空则无装备行）
        assert "任务 T-21（监视）" in text and "保持跟踪监视" in text
        t21_block = text.split("任务 T-21（监视）", 1)[1]
        assert "装备：" not in t21_block

    def test_format_plan_empty(self):
        assert format_plan(None) == ""
        assert format_plan({}) == ""

    def test_tracks_md_missing_history_marked(self):
        """航迹拉取失败（None）→ 材料如实标「数据不可得」（禁编造）。"""
        md = svc._tracks_md({"T-17": None, "T-21": HISTORY_T17})
        assert "T-17" in md and "数据不可得" in md
        assert "121.63" in md and "17.8" in md  # 在库目标逐点列出
        assert svc._tracks_md({}) == "（方案内无目标条目）"


# ============ 态势卡序列化（_situation_card_md） ============


class TestSituationCardMd:
    def test_full_card_renders(self):
        md = svc._situation_card_md(CARD)
        assert CARD["headline"] in md
        assert CARD["createTime"] in md
        # 目标明细表：uuid/意图/威胁指数
        assert "| T-17 |" in md and "攻击突防" in md and "0.82" in md
        assert "全局威胁等级：严重" in md

    def test_synthesis_ai_alerts_and_degraded(self):
        card = dict(
            CARD,
            synthesis={
                "mainAttackText": "主攻方向东南", "globalLevelLabel": "高",
                "aiAssess": "目标加速逼近，建议升级处置",
                "priorityOrder": ["T-17", "T-21"], "alerts": ["【黄】测试告警"],
            },
            degradedTargets=["T-21"],
        )
        md = svc._situation_card_md(card)
        assert "算子综合：主攻方向东南" in md
        assert "AI 研判：目标加速逼近，建议升级处置" in md
        assert "处置顺序：T-17 > T-21" in md
        assert "【黄】测试告警" in md
        assert "研判降级目标：T-21" in md

    def test_malformed_dict_fields_skipped(self):
        """逐字段防御：畸形 targets/synthesis/degradedTargets 跳过不炸。"""
        card = dict(
            CARD,
            targets=[{"uuid": "T-17"}, "junk", None],
            synthesis={"mainAttackText": 123},
            degradedTargets="junk",
        )
        md = svc._situation_card_md(card)
        assert "态势标题" in md and "| T-17 |" in md
        assert "算子综合：123" in md  # truthy 值原样入材料（LLM 自行甄别）

    def test_non_dict_degrades(self):
        """非 dict / 空卡整体降级（缺失信息本身是材料，禁编造）。"""
        assert svc._situation_card_md(None) == "（态势卡数据不可得）"
        assert svc._situation_card_md("broken") == "（态势卡数据不可得）"
        assert svc._situation_card_md({}) == "（态势卡数据不可得）"


# ============ generate_and_dispatch（service 八态） ============


def _install_service_mocks(
    monkeypatch,
    *,
    card_row="unset",
    history=None,
    invoke="ok",
    fail_publish=False,
):
    """mock service 命名空间（get_card_by_task_id / c2 航迹与推送 /
    ainvoke_report_agent / update_card_report）。

    card_row："unset"→TASK_CARD_ROW；None→任务不存在；Exception→DB 故障；
    dict→无方案 / card_json 畸形等变体。
    history：aget_target_history 返回值（None=拉取失败降级）。
    invoke："ok"→REPORT_MD；Exception→抛；callable→直挂原函数（捕获/门控型）。
    fail_publish：推送返 False。
    """
    published = []
    updates = []

    the_row = TASK_CARD_ROW if card_row == "unset" else card_row

    async def fake_card_row(tid):
        if isinstance(the_row, Exception):
            raise the_row
        return the_row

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
        async def fake_invoke(situation_md, structured_md, override_md, tracks_md):
            return REPORT_MD
    else:
        async def fake_invoke(situation_md, structured_md, override_md, tracks_md):
            raise ReportAgentError(f"invoke failed: {invoke}")

    async def fake_update(tid, md):
        updates.append((tid, md))
        return True

    monkeypatch.setattr(svc, "get_card_by_task_id", fake_card_row)
    monkeypatch.setattr(c2_mod, "aget_target_history", fake_history)
    monkeypatch.setattr(c2_mod, "push_report_result", fake_push)
    monkeypatch.setattr(svc, "ainvoke_report_agent", fake_invoke)
    monkeypatch.setattr(svc, "update_card_report", fake_update)
    return published, updates


class TestGenerateAndDispatch:
    async def test_task_not_found_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, card_row=None)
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
            monkeypatch, card_row=RuntimeError("db down")
        )
        await svc.generate_and_dispatch(TID)  # 永不抛
        assert published[0].get("error") and "任务查询失败" in published[0]["error"]

    async def test_no_plan_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(
            monkeypatch,
            card_row=dict(TASK_CARD_ROW, coa_override_json=None,
                          coa_structured_json=None),
        )
        await svc.generate_and_dispatch(TID)
        assert len(published) == 1
        assert "无定稿方案" in published[0]["error"]

    async def test_malformed_card_json_degrades(self, monkeypatch):
        """card_json 畸形（NULL/非 dict）→ 态势卡材料整体降级文案，简报不阻断。"""
        received = []

        async def capture_invoke(situation_md, structured_md, override_md, tracks_md):
            received.append(situation_md)
            return REPORT_MD

        for junk in (None, "broken"):
            _install_service_mocks(
                monkeypatch,
                card_row=dict(TASK_CARD_ROW, card_json=junk),
                invoke=capture_invoke,
            )
            await svc.generate_and_dispatch(TID)  # 不抛、不走 error 帧
        assert received == ["（态势卡数据不可得）", "（态势卡数据不可得）"]

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, updates = _install_service_mocks(
            monkeypatch, invoke=TimeoutError("llm")
        )
        await svc.generate_and_dispatch(TID)
        assert "任务简报生成失败" in published[0]["error"]
        assert updates == []  # 未回填

    async def test_success_publishes_frame(self, monkeypatch):
        received = []

        async def capture_invoke(situation_md, structured_md, override_md, tracks_md):
            received.append((situation_md, structured_md, override_md, tracks_md))
            return REPORT_MD

        published, updates = _install_service_mocks(
            monkeypatch, history=HISTORY_T17, invoke=capture_invoke
        )
        await svc.generate_and_dispatch(TID)
        situation_md, structured_md, override_md, tracks_md = received[0]
        # 智能体入参：态势卡全卡序列化（标题/目标明细/综合研判）
        assert CARD["headline"] in situation_md
        assert "| T-17 |" in situation_md and "威胁指数" in situation_md
        assert "全局威胁等级" in situation_md
        # 双版方案：本行 structured 缺失 → None（agent 层转占位文案）；
        # override（定稿）序列化文本
        assert structured_md is None
        assert "任务 T-17（拦截）" in override_md
        # 航迹材料 md
        assert "T-17" in tracks_md and "121.63" in tracks_md
        # 回填（简报与任务关联）
        assert updates == [(TID, REPORT_MD)]
        # 帧：taskId + md + source=generate（无 card 键——卡关联经 situationId 自查）
        frame = published[0]
        assert frame == {"taskId": TID, "md": REPORT_MD, "source": "generate"}

    async def test_both_plans_injected_union_targets(self, monkeypatch):
        """双版方案并列：各自序列化注入；航迹目标集 = 两版 targetPlans 并集
        （初稿含定稿已剔除目标，其执行期航迹仍是复盘材料）。"""
        received = []
        history_calls = []

        async def capture_invoke(situation_md, structured_md, override_md, tracks_md):
            received.append((structured_md, override_md))
            return REPORT_MD

        async def recording_history(uuid, last_minutes=5):
            history_calls.append(uuid)
            return HISTORY_T17

        _install_service_mocks(
            monkeypatch,
            card_row=dict(TASK_CARD_ROW, coa_structured_json=PLAN_STRUCT),
            history=HISTORY_T17,
            invoke=capture_invoke,
        )
        monkeypatch.setattr(c2_mod, "aget_target_history", recording_history)
        await svc.generate_and_dispatch(TID)
        # 两版方案各自序列化（内容有差异，供 LLM 对比修改要点）
        structured_md, override_md = received[0]
        assert "初稿：T-17/T-33 三艇梯次拦截" in structured_md
        assert "双艇梯次拦截，保持 500 米距离" in override_md
        # 并集去重：T-33 只在初稿，仍取航迹；T-17 两版共享只取一次
        assert sorted(set(history_calls)) == ["T-17", "T-21", "T-33"]

    async def test_missing_history_degrades_not_blocks(self, monkeypatch):
        """航迹拉取失败（None）→ 材料标「数据不可得」，简报照常生成。"""
        received = []

        async def capture_invoke(situation_md, structured_md, override_md, tracks_md):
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

        async def slow_invoke(situation_md, structured_md, override_md, tracks_md):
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
