"""方案生成智能体（coa_agent）单测：prompt 契约 / 单例缓存 / generate_coa
@tool（成功/坏输入/算子不可达）/ generate_and_dispatch 五态（查不到 /
成功帧+回填 / LLM 失败 / publish 失败 / DB 故障）+ 并发去重 / route_to_coa。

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

SID = "A3F5B7C9D0E1F2A3"
EID = 11
COA_MD = "## 全局行动\n- 启动应急预案\n\n## 分目标处置\n### T-17\n- [T-17] 前出查证\n\n## 处置约束\n- 严格执行交战规则（ROE）"

CARD = {
    "situation_id": SID,
    "priority": "P0",
    "reason": "威胁升级并越线",
    "headline": "T-17 越核心禁区，威胁升至高危",
    "generated_at": "2026-10-13T15:00:00+08:00",
    "targets": [
        {
            "target_id": "T-17", "flag": "black", "intent": "抵近敏感目标",
            "intent_confidence": 0.86, "threat_score": 82, "threat_level": "high",
            "anomaly_tags": ["geo_violation"], "position": None, "status": "ok",
        },
    ],
    "synthesis": {"global_index": 60, "text": "全域指数抬升", "focus_order": ["T-17"]},
    "degraded_targets": ["T-21"],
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
        # 工具使用（必调 + 原样传递 + 禁编造）
        assert "generate_coa" in p and "原样传递" in p and "禁止编造" in p
        # 三段结构 + 篇幅
        assert "## 全局行动" in p and "## 分目标处置" in p and "## 处置约束" in p
        assert "300 字" in p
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


def _mock_af_coa_card(monkeypatch, result=None, exc=None):
    calls = []

    async def fake_af(card_brief):
        calls.append(card_brief)
        if exc:
            raise exc
        return result or {
            "overall": ["态势概要", "启动应急预案"],
            "per_target": [{"target_id": "T-17", "actions": ["[T-17] 前出查证"],
                            "constraints": ["保持安全距离"]}],
            "constraints": ["严格执行交战规则（ROE）"],
        }

    monkeypatch.setattr(tools_mod, "af_coa_card", fake_af)
    return calls


class TestGenerateCoaTool:
    async def test_success_renders_three_sections(self, monkeypatch):
        _mock_af_coa_card(monkeypatch)
        brief = json.dumps({
            "situation_id": SID, "priority": "P0", "headline": "h",
            "global_index": 60,
            "targets": [{"target_id": "T-17", "flag": "black", "intent": "x",
                         "threat_score": 82, "threat_level": "high"}],
        })
        out = await tools_mod.generate_coa.ainvoke({"card_brief": brief})
        assert "## 全局行动" in out and "## 分目标处置" in out and "## 处置约束" in out
        assert "[T-17] 前出查证" in out and "ROE" in out

    async def test_bad_json_returns_warning(self, monkeypatch):
        _mock_af_coa_card(monkeypatch)
        out = await tools_mod.generate_coa.ainvoke({"card_brief": "不是json"})
        assert out.startswith("⚠️")

    async def test_missing_keys_returns_warning(self, monkeypatch):
        _mock_af_coa_card(monkeypatch)
        out = await tools_mod.generate_coa.ainvoke({"card_brief": '{"situation_id":"X"}'})
        assert out.startswith("⚠️")

    async def test_operator_down_returns_warning(self, monkeypatch):
        from app.agent.tool._shared.exceptions import OperatorTimeoutError
        _mock_af_coa_card(monkeypatch, exc=OperatorTimeoutError("重试耗尽"))
        brief = json.dumps({
            "situation_id": SID, "priority": "P0", "headline": "",
            "global_index": 0, "targets": [],
        })
        out = await tools_mod.generate_coa.ainvoke({"card_brief": brief})
        assert out.startswith("⚠️") and "算子" in out


# ============ 帧组装（纯函数） ============


class TestEnvelopeBuilders:
    def test_card_summary_target_keys_exact(self):
        s = svc._card_summary(CARD)
        assert s["priority"] == "P0" and s["headline"] == CARD["headline"]
        assert set(s["targets"][0]) == {
            "target_id", "flag", "intent", "threat_score", "threat_level",
        }

    def test_situation_md_embeds_brief_json(self):
        md = svc._situation_md(CARD)
        brief = svc._card_brief(CARD)
        # 算子输入 JSON 原样内嵌（LLM 复制传递，编造面最小）
        assert json.dumps(brief, ensure_ascii=False) in md
        assert SID in md and "研判降级" in md  # degraded 提示


# ============ generate_and_dispatch：五态 + 并发去重 ============


def _install_service_mocks(monkeypatch, *, card="unset", invoke="ok", fail_publish=False):
    """mock service 命名空间（get_card_by_uuid / update_coa / publish / invoke）。

    card："unset"→CARD；None→查不到；Exception→DB 故障。
    invoke："ok"→COA_MD；Exception→抛；callable→自定义 async。
    """
    published = []
    updates = []

    the_card = CARD if card == "unset" else card

    async def fake_get(sid, eid):
        if isinstance(the_card, Exception):
            raise the_card
        return the_card

    async def fake_update(sid, eid, md):
        updates.append((sid, eid, md))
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
        r = await svc.generate_and_dispatch(SID, EID)
        assert r.startswith("⚠️") and "不存在" in r
        assert len(published) == 1
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame.get("error") and "md" not in frame and "card" not in frame
        assert updates == []  # 未回填

    async def test_success_publishes_frame_with_card_summary(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch)
        r = await svc.generate_and_dispatch(SID, EID)
        assert r == COA_MD
        # 回填（方案与态势关联）
        assert updates == [(SID, EID, COA_MD)]
        # 帧：md + 关联态势卡摘要（后端组装）
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame["situation_id"] == SID
        assert frame["md"] == COA_MD
        assert frame["card"]["headline"] == CARD["headline"]
        assert set(frame["card"]["targets"][0]) == {
            "target_id", "flag", "intent", "threat_score", "threat_level",
        }

    async def test_llm_failure_publishes_error_frame(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, invoke=RuntimeError("LLM 超时"))
        r = await svc.generate_and_dispatch(SID, EID)
        assert r.startswith("⚠️") and "方案生成失败" in r
        frame = published[0][1]
        assert frame["type"] == "coa_result" and frame.get("error")

    async def test_publish_failure_returns_md_anyway(self, monkeypatch):
        published, updates = _install_service_mocks(monkeypatch, fail_publish=True)
        r = await svc.generate_and_dispatch(SID, EID)  # 不抛
        assert r == COA_MD
        assert updates == [(SID, EID, COA_MD)]  # 回填先于 publish，不受影响

    async def test_db_failure_degrades(self, monkeypatch):
        published, _ = _install_service_mocks(monkeypatch, card=RuntimeError("mysql down"))
        r = await svc.generate_and_dispatch(SID, EID)
        assert r.startswith("⚠️") and published[0][1].get("error")

    async def test_concurrent_second_request_returns_inflight(self, monkeypatch):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_invoke(md):
            started.set()
            await release.wait()
            return COA_MD

        published, _ = _install_service_mocks(monkeypatch, invoke=slow_invoke)
        t1 = asyncio.create_task(svc.generate_and_dispatch(SID, EID))
        await asyncio.wait_for(started.wait(), timeout=2)
        # 生成中重复请求 → 直返「生成中」，不重复调算子/LLM
        r2 = await svc.generate_and_dispatch(SID, EID)
        assert "生成中" in r2 and r2.startswith("⚠️") is False
        release.set()
        r1 = await asyncio.wait_for(t1, timeout=2)
        assert r1 == COA_MD
        assert len(published) == 1  # 只有一帧结果


# ============ route_to_coa（主控侧 @tool） ============


class TestRouteToCoa:
    async def test_success_wraps_result(self, monkeypatch):
        async def fake_dispatch(sid, eid):
            assert sid == SID
            return COA_MD

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith(f"[处置方案已生成 · 态势 {SID}]") and COA_MD in out

    async def test_warning_passthrough(self, monkeypatch):
        async def fake_dispatch(sid, eid):
            return f"⚠️ 态势 {sid} 不存在或已过期"

        monkeypatch.setattr(svc, "generate_and_dispatch", fake_dispatch)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️") and "[处置方案已生成" not in out

    async def test_service_crash_returns_warning(self, monkeypatch):
        async def boom(sid, eid):
            raise RuntimeError("意外崩溃")

        monkeypatch.setattr(svc, "generate_and_dispatch", boom)
        out = await tools_mod.route_to_coa.ainvoke({"situation_id": SID})
        assert out.startswith("⚠️")
