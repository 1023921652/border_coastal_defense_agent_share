"""maritime 子图测试：StateGraph Send 并行 / barrier / 单目标降级 /
每轮必推 + AI 文案透传与降级路径 + 图 checkpointer。

纯内存单测（算子/publish/LLM 全 mock，不触 MySQL/Redis）——
pytestmark no_db_reset 跳过 conftest 每测试全表 TRUNCATE。
契约对齐接口文档 V1.0（camel 键 / situationId 1~9999 / priority
已全链退役——全局等级由 globalThreatLevel 确定性承载）。
"""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from app.agent.subagent.maritime.state import merge_dicts
from app.c2 import client as c2_mod
from app.agent.tool._shared.exceptions import OperatorError

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
def _isolate_maritime_round_state(monkeypatch):
    """隔离图实例缓存（模块级单例）：残留会复用旧 saver，
    checkpointer 用例 monkeypatch settings 后也须重建。
    同时隔离威胁跃变自动推方案：模块级状态归零 + no-op 打桩——
    auto-coa 的正向用例在 test_coa_agent.py，此处防 fire-and-forget
    触真 coa service（延迟 import 不在打桩面内）。"""
    from app.agent.subagent.maritime import graph as graph_mod

    graph_mod.reset_maritime_graph()
    graph_mod._last_global_level = None
    graph_mod._last_auto_coa_ts = 0.0

    async def _noop_auto_coa(matrix, synthesis):
        return None

    monkeypatch.setattr(graph_mod, "_maybe_auto_coa", _noop_auto_coa)
    yield
    graph_mod.reset_maritime_graph()
    graph_mod._last_global_level = None
    graph_mod._last_auto_coa_ts = 0.0


# ============ merge_dicts reducer ============


def test_merge_dicts_parallel_writes():
    assert merge_dicts({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}
    assert merge_dicts(None, {"a": 1}) == {"a": 1}
    assert merge_dicts({"a": 1}, None) == {"a": 1}


# ============ research_targets_from_snap：友方与短窗过滤（研判入口单一真相源） ============

def test_research_targets_from_snap_filters_friendly_and_short():
    """友方（iff=friendly）与 <2 点目标跳过；latest 为最新点引用。"""
    from app.agent.tool._shared.operators import research_targets_from_snap

    def _p(t: int, iff: str = "unknown") -> dict:
        return {"t": t, "uuid": "x", "type": "boat", "iff": iff, "rcs": 1.0,
                "longitude": 121.6, "latitude": 31.2, "altitude": 0.0,
                "speed": 5.0, "domain": "surface"}

    hostile = [_p(1, "hostile"), _p(2, "hostile")]
    friendly = [_p(1, "friendly"), _p(2, "friendly")]
    snap = {"T-1": hostile, "T-2": friendly, "T-3": [_p(1)]}  # T-3 仅 1 点
    targets = research_targets_from_snap(snap)
    assert [t["uuid"] for t in targets] == ["T-1"]
    assert targets[0]["schema"]["iff"] == "hostile"
    assert targets[0]["latest"] is hostile[-1]


# ============ StateGraph：Send 并行 / barrier / 降级 / 每轮必推 ============


def _inc(tid: str, ts: int, lon: float = 121.63, iff: str = "unknown"):
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    return UpstreamTargetIncrement(
        uuid=tid, t=ts, type="boat", iff=iff, rcs=0.4,
        longitude=lon, latitude=31.21,
        altitude=0.0, speed=20.0,
        domain="surface",
    )


class TestMaritimeGraph:
    async def _seed_registry(self, n=3):
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        # ts 取当前时刻——写死历史时间跨天后会被 TTL 窗口清掉（踩过的坑）
        now = int(time.time())
        pts = []
        for i in range(n):
            iff = "hostile" if i == 0 else "unknown"
            # 每目标 2 点（<2 点会被 prepare 跳过），第二点经度微移便于快照断言
            pts += [
                _inc(f"T-{i}", now - 1, lon=121.63 + 0.01 * i, iff=iff),
                _inc(f"T-{i}", now, lon=121.631 + 0.01 * i, iff=iff),
            ]
        await track_registry.append_batch(pts)
        return track_registry

    def _install_operator_mocks(self, monkeypatch, fail_targets=(), delay=0.05,
                                agent_result=None):
        """mock 算子 + 海防智能体 + publish；返回观测记录。

        agent_result=None 模拟智能体降级（aiAssess=None，无 AI 文案）。
        fake_af_situation 返回 globalThreatLevel=severe（全局等级由算子
        确定性承载）；T-0（hostile）威胁指数 0.82，其余目标 0.40 常态。
        """
        from app.agent.subagent.maritime import assembly as asm_mod
        from app.agent.subagent.maritime import graph as graph_mod

        obs = {"concurrent": 0, "peak": 0, "threat_intents": [],
               "agent_calls": 0}

        # fake 响应体对齐接口文档 V1.0 契约（camel）：featuresSummary 带
        # primaryAsset 嵌套（cpa/tcpa m/s）+ maneuverLabel
        _FEAT = {
            "domain": "surface", "position": [121.63, 31.21],
            "altitude": 0.0, "speed": 20.0, "headingDeg": 300.0,
            "maneuver": "straight", "maneuverLabel": "直线突防",
            "primaryAsset": {"name": "指挥中心", "range": 5000.0,
                             "cpa": 2000.0, "tcpa": 600.0, "closing": True},
            "zone": "识别区", "borderParallel": False,
            "borderDistMean": 4000.0, "bearingFromCenter": 90.0,
        }
        _INTENT = {"primaryIntent": "confrontation", "primaryLabel": "对抗活动",
                   "confidence": 0.9, "ambiguous": False}

        async def fake_af_intent(schema, scenario):
            tid = schema["uuid"]
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            if tid in fail_targets:
                raise OperatorError(f"{tid} 算子不可达")
            return {
                "uuid": tid,
                "intent": dict(_INTENT),
                "featuresSummary": dict(_FEAT),
            }

        async def fake_af_threat(schema, scenario, intent_result=None):
            tid = schema["uuid"]
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            # barrier 断言：threat 恰好 N 次且拿到完整意图（join 收敛语义；
            # graph 回灌的是 intent 子 dict）
            obs["threat_intents"].append((tid, (intent_result or {}).get("primaryLabel")))
            if tid in fail_targets:
                raise OperatorError(f"{tid} 算子不可达")
            index = 0.82 if tid == "T-0" else 0.40
            level = "severe" if tid == "T-0" else "moderate"
            return {
                "uuid": tid,
                "threat": {"threatIndex": index, "threatLevel": level,
                           "levelLabel": "严重" if tid == "T-0" else "一般",
                           "primaryAsset": "指挥中心"},
                "intent": dict(_INTENT),
                "featuresSummary": dict(_FEAT),
            }

        async def fake_af_situation(schemas, scenario, intents=None, threats=None):
            # threats 映射值是 threat 子 dict（assemble_node 预提取）
            def _idx(s):
                r = (threats or {}).get(s["uuid"]) or {}
                return r.get("threatIndex", 0.0)

            order = sorted(schemas, key=lambda s: -_idx(s))
            return {
                "globalThreatLevel": "severe", "globalLevelLabel": "严重",
                "mainAttackText": "东侧不明快艇高速抵近", "mainAttackBearing": 90.0,
                "assetThreats": {"指挥中心": 0.82},
                "priorityOrder": [s["uuid"] for s in order],
                "alerts": ["【红】T-0 敌性目标抵近指挥中心"],
                "targetSummaries": [
                    {"uuid": s["uuid"], "type": "boat", "typeLabel": "船",
                     "iff": "hostile" if s["uuid"] == "T-0" else "unknown",
                     "featuresSummary": {"position": [121.63, 31.21], "speed": 20.0,
                                          "headingDeg": 300.0},
                     "alerts": [f"【红】{s['uuid']} 越入核心禁区"]}
                    for s in schemas
                ],
            }

        async def fake_ainvoke_situation_agent(matrix, synthesis):
            obs["agent_calls"] += 1
            return agent_result

        published = []
        saved_cards = []
        sid_counter = iter(str(i) for i in range(1, 10000))

        async def fake_push_situation(card):
            published.append(card)
            return True

        async def fake_save_card(card):
            saved_cards.append(dict(card))

        async def fake_new_sid():
            # 内存取号（真实实现查 MySQL，纯内存单测须隔离）
            return next(sid_counter)

        monkeypatch.setattr(graph_mod, "af_assess_intent", fake_af_intent)
        monkeypatch.setattr(graph_mod, "af_evaluate_threat", fake_af_threat)
        monkeypatch.setattr(graph_mod, "af_assess_situation", fake_af_situation)
        monkeypatch.setattr(graph_mod, "ainvoke_situation_agent", fake_ainvoke_situation_agent)
        monkeypatch.setattr(c2_mod, "push_situation", fake_push_situation)
        monkeypatch.setattr(asm_mod, "save_card", fake_save_card)
        monkeypatch.setattr(asm_mod, "new_situation_id", fake_new_sid)
        return obs, published, saved_cards

    async def test_send_parallel_and_barrier(self, monkeypatch):
        reg = await self._seed_registry(n=3)
        obs, published, saved = self._install_operator_mocks(monkeypatch)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        # Send 并行发生（3 目标 × 50ms 串行应 >300ms，并行 <300ms）
        assert obs["peak"] >= 2, "intent/threat 应并行执行"
        assert result["elapsed"] < 3.0
        # barrier：threat 恰好 N 次（N²=Send 条件出边按实例求值的回归守护）且拿到完整意图
        assert len(obs["threat_intents"]) == 3
        assert all(intent == "对抗活动" for _, intent in obs["threat_intents"])
        # 每轮必推：智能体降级（None）不影响推卡（全局等级 severe 由算子承载）
        assert result["card"] is not None
        assert published  # 每轮必推（c2.push_situation 被调）
        # 推卡携带态势 id（1~9999 纯数字）且 publish/落库同一张卡
        sid = result["card"]["situationId"]
        assert sid.isdigit() and 1 <= int(sid) <= 9999
        assert saved and saved[0]["situationId"] == sid
        await reg.clear()

    async def test_friendly_excluded_from_research_round(self, monkeypatch):
        """友方入窗参与态势显示（队列/海图尾迹）但不参与研判：混合窗跑一轮，
        算子调用/矩阵/推卡 targets 只含非友方目标。"""
        from app.agent.tracks.window import track_registry
        reg = track_registry
        await reg.clear()
        now = int(time.time())
        await reg.append_batch([
            _inc("T-0", now - 1, lon=121.63, iff="hostile"),
            _inc("T-0", now, lon=121.631, iff="hostile"),
            _inc("T-9", now - 1, lon=121.64, iff="friendly"),
            _inc("T-9", now, lon=121.641, iff="friendly"),
        ])
        obs, published, _saved = self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        # 窗口含友方（显示渠道照常出），研判目标只有 T-0
        assert set(await reg.target_ids()) == {"T-0", "T-9"}
        assert [tid for tid, _ in obs["threat_intents"]] == ["T-0"]
        assert set(result["matrix"]) == {"T-0"}
        assert [t["uuid"] for t in published[0]["targets"]] == ["T-0"]
        await reg.clear()

    async def test_tracks_window_span_snapshot(self, monkeypatch):
        """tracks_window span 携带全量窗口快照（L1 树「航迹窗口」节点数据源）。"""
        reg = await self._seed_registry(n=3)
        self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        from app.trace import recorder
        recorder.reset_for_test()
        try:
            await ainvoke_maritime()
            spans = [s for s in recorder._BUFFER if s["interface"] == "tracks_window"]
            assert spans, "tracks_window span 应已记录"
            snap = spans[0]["request"]["snapshot"]
            assert set(snap) == {"T-0", "T-1", "T-2"}
            # 全量点入档（每目标 2 点，经纬度点 camel 键逐点透传）
            assert len(snap["T-0"]) == 2
            assert {p["longitude"] for p in snap["T-0"]} == {121.63, 121.631}
            assert snap["T-0"][0]["t"] > 0 and snap["T-0"][0]["latitude"] == 31.21
        finally:
            recorder.reset_for_test()
        await reg.clear()

    async def test_dispatch_and_activate_span_params(self, monkeypatch):
        """调度/激活/想定叙事 span 参数入档（W1 三层任务层级与 L1 详情数据源）：
        supervisor_dispatch 带窗口目标清单；全 ok 轮 activate 的 assessed
        全量 / degraded 空；单目标失败轮 degraded 如实入档；scenario_context
        每轮恒打一条（缓存命中零 HTTP 也不缺数据）。"""
        reg = await self._seed_registry(n=3)
        self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        from app.trace import recorder

        def _pick(interface):
            spans = [s for s in recorder._BUFFER if s["interface"] == interface]
            assert spans, f"{interface} span 应已记录"
            return spans[-1]  # 最近一轮（两轮各打一次）

        def _count(interface):
            return len([s for s in recorder._BUFFER if s["interface"] == interface])

        recorder.reset_for_test()
        try:
            await ainvoke_maritime()
            dispatch = _pick("supervisor_dispatch")
            assert dispatch["name"] == "调度海防研判graph"
            assert dispatch["agent"] == "supervisor" and dispatch["stage_no"] == 1
            assert sorted(dispatch["request"]["window_targets"]) == ["T-0", "T-1", "T-2"]
            assert dispatch["request"]["trigger"] == "timer"
            activate = _pick("activate_situation_agent")
            assert activate["name"] == "激活态势分析智能体"
            assert activate["agent"] == "research" and activate["stage_no"] == 2
            assert activate["request"]["assessed_targets"] == ["T-0", "T-1", "T-2"]
            assert activate["request"]["degraded_targets"] == []
            scenario = _pick("scenario_context")
            assert scenario["name"] == "想定上下文拉取"
            assert scenario["agent"] == "research" and scenario["stage_no"] == 2
            # response = 完整想定原文，不再是防区/资产数量摘要
            assert scenario["ok"] and scenario["request"] is None
            resp = scenario["response"]
            assert resp.get("name") and "zones" in resp and "assets" in resp
            assert "border" in resp and "enemySide" in resp

            # 第二轮：T-1 算子降级 → degraded 如实入档；scenario 恒每轮一条
            self._install_operator_mocks(monkeypatch, fail_targets=("T-1",), delay=0.01)
            await ainvoke_maritime()
            activate2 = _pick("activate_situation_agent")
            assert activate2["request"]["assessed_targets"] == ["T-0", "T-2"]
            assert activate2["request"]["degraded_targets"] == ["T-1"]
            assert _count("scenario_context") == 2
        finally:
            recorder.reset_for_test()
        await reg.clear()

    async def test_trace_inherits_outer_context(self, monkeypatch):
        """trace 合一（定时链路）：外层已有 trace（activator 已 set）→
        本轮全部 span 落外层 trace（L1 单链路层级视图前提），且
        maritime_round/supervisor_dispatch 的 attributes.thread_id 仍为
        graph thread_id（checkpointer 互查锚点不丢）；无外层时行为不变
        由其余直调用例隐式覆盖（span 照打、trace_id=thread_id）。"""
        from app.agent.subagent.maritime.service import ainvoke_maritime
        from app.trace import context as trace_context
        from app.trace import recorder

        reg = await self._seed_registry(n=2)
        self._install_operator_mocks(monkeypatch, delay=0.01)
        recorder.reset_for_test()
        token = trace_context.set_trace("supervisor-activation-x")
        try:
            await ainvoke_maritime()
            spans = list(recorder._BUFFER)
            assert spans, "本轮 span 应已入档"
            assert all(s["trace_id"] == "supervisor-activation-x" for s in spans)
            round_span = next(
                s for s in spans if s["interface"] == "maritime_round")
            dispatch_span = next(
                s for s in spans if s["interface"] == "supervisor_dispatch")
            for s in (round_span, dispatch_span):
                assert s["attributes"]["thread_id"].startswith("maritime-graph-")
        finally:
            trace_context.reset_trace(token)
            recorder.reset_for_test()
        await reg.clear()

    async def test_single_target_degradation(self, monkeypatch):
        reg = await self._seed_registry(n=3)
        self._install_operator_mocks(monkeypatch, fail_targets=("T-1",))
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        assert result["matrix"]["T-1"]["status"] == "failed"
        assert result["matrix"]["T-0"]["status"] == "ok"
        assert "T-1" in (result["card"] or {}).get("degradedTargets", [])
        await reg.clear()

    async def test_every_round_pushes(self, monkeypatch):
        """每轮必推：相同数据连跑两轮各推一卡、各调一次智能体。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        r1 = await ainvoke_maritime()
        r2 = await ainvoke_maritime()
        assert r1["card"] is not None and r2["card"] is not None
        assert len(published) == 2
        assert obs["agent_calls"] == 2
        await reg.clear()

    async def test_no_data_raises(self, monkeypatch):
        from app.agent.subagent.maritime.exceptions import MaritimeNoDataError
        from app.agent.subagent.maritime.service import ainvoke_maritime
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        with pytest.raises(MaritimeNoDataError):
            await ainvoke_maritime()

    # ============ analyze_node 节点：AI 文案透传 / 降级无 AI 区块 ============

    async def test_agent_text_used(self, monkeypatch):
        """智能体成功 → headline 与 synthesis.aiAssess 均为 AI 产出；
        数据字段（等级/指数/时间）一律算子确定性结果。"""
        reg = await self._seed_registry(n=2)
        agent_out = {
            "headline": "T-0 快艇高速突防 威胁严重",
            "synthesis_text": "智能体综合文案",
            "analysis_md": "**T-0 快艇高速突防 威胁严重**\n\n矩阵摘要…",
        }
        obs, published, _ = self._install_operator_mocks(
            monkeypatch, agent_result=agent_out
        )
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        assert obs["agent_calls"] == 1
        card = result["card"]
        # priority/reason 已随 V1.0 契约全链退役（卡片/返回值均无此键）
        assert "priority" not in card and "priority" not in result
        assert "reason" not in card
        # headline 由智能体产出（AI 成功路径）
        assert card["headline"] == "T-0 快艇高速突防 威胁严重"
        # AI 研判文案透传 synthesis.aiAssess（前端「AI 研判」标签数据源）
        assert card["synthesis"]["aiAssess"] == "智能体综合文案"
        assert result["analysis_md"] == agent_out["analysis_md"]
        # 数据字段仍是算子确定性结果（LLM 不碰数字）
        assert card["synthesis"]["globalThreatLevel"] == "severe"
        assert card["synthesis"]["globalLevelLabel"] == "严重"
        assert card["synthesis"]["priorityOrder"] == ["T-0", "T-1"]
        assert card["targets"][0]["uuid"] == "T-0"
        assert card["targets"][0]["threatIndex"] == 0.82
        assert card["targets"][0]["threatLevel"] == "severe"
        assert card["targets"][0]["typeLabel"] == "船"
        # synthesis 全字段透传（mainAttackBearing / assetThreats / 全局 alerts）
        assert card["synthesis"]["mainAttackBearing"] == 90.0
        assert card["synthesis"]["assetThreats"] == {"指挥中心": 0.82}
        assert card["synthesis"]["alerts"] == ["【红】T-0 敌性目标抵近指挥中心"]
        # 卡片 targets 契约（3.1.5）：无 alerts 键；position 含 rcs
        assert "alerts" not in card["targets"][0]
        assert card["targets"][0]["position"]["rcs"] == 0.4
        # createTime 表格格式（北京时间）
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", card["createTime"])
        await reg.clear()

    async def test_agent_degrades_no_ai_assess(self, monkeypatch):
        """智能体降级（None）→ aiAssess=None + headline 模板降级；card 仍推。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, agent_result=None)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        card = result["card"]
        assert "priority" not in card and "reason" not in card
        # 模板 headline 降级：威胁指数最高目标（T-0 severe 0.82），
        # 契约已无 name——模板即「uuid 威胁label（指数 x.xx）」
        assert card["headline"] == "T-0 威胁严重（指数 0.82）"
        # 降级不冒充 AI：aiAssess 为 None（算子文案在 mainAttackText 等字段照常）
        assert card["synthesis"]["aiAssess"] is None
        assert published, "降级轮 card 必推"
        # 结论 md 经返回值透出：降级轮模板 analysis_md 同样返回（链路不断档）
        assert "T-0 威胁严重（指数 0.82）" in result["analysis_md"]
        await reg.clear()

    # ============ 图 checkpointer（每轮唯一 thread，state 可回看）============

    async def test_graph_checkpointer_state_replayable(self, monkeypatch):
        """图 checkpointer：每轮唯一 thread_id 快照，事后 aget_state 回看整轮
        state（matrix/card/analysis_md；含 targets 内 pydantic TargetSchema 的
        序列化往返）。Redis 不可达 → skip（无 saver 降级路径由其余用例覆盖）。"""
        from app.agent import checkpointer as cp_mod
        from app.agent.checkpointer import get_subagent_checkpointer
        from app.core.config import settings

        monkeypatch.setattr(settings, "subagent_checkpointer_enabled", True)
        cp_mod._saver_cache.pop("checkpoints:subagent:maritime-graph", None)

        reg = await self._seed_registry(n=2)
        self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        r1 = await ainvoke_maritime()
        r2 = await ainvoke_maritime()
        # 每轮唯一 thread（同 thread 会从 checkpoint 恢复叠加旧 state，
        # merge_dicts reducer 累积旧目标——绝对禁止）
        assert r1["thread_id"] != r2["thread_id"]
        assert r1["thread_id"].startswith("maritime-graph-")

        saver = await get_subagent_checkpointer("maritime-graph")
        if saver is None:
            pytest.skip("Redis 不可达：saver=None 降级路径（图无 checkpointer 照常跑）")
        # 调试回看姿势：图实例 aget_state（saver 本身只有 aget_tuple）
        from app.agent.subagent.maritime.graph import get_maritime_app
        app = await get_maritime_app()
        snap = await app.aget_state({"configurable": {"thread_id": r1["thread_id"]}})
        values = snap.values or {}
        assert "priority" not in values  # V1.0 契约：state 不再承载定级
        assert "T-0" in (values.get("matrix") or {})
        assert values.get("card") is not None
        assert values.get("analysis_md") is not None
        await reg.clear()
