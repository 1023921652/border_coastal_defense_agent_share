"""maritime 子图测试：classify_priority 确定性定级（global_threat_level 映射）/
StateGraph Send 并行 / barrier / 单目标降级 / 每轮必推 + AI 文案透传与降级路径。

纯内存单测（算子/publish/LLM 全 mock，不触 MySQL/Redis）——
pytestmark no_db_reset 跳过 conftest 每测试全表 TRUNCATE。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.agent.subagent.maritime.classify import (
    TargetSnapshot,
    classify_priority,
)
from app.agent.subagent.maritime.state import merge_dicts
from app.c2 import client as c2_mod
from app.agent.tool._shared.exceptions import OperatorError

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
def _isolate_maritime_round_state():
    """隔离图实例缓存（模块级单例）：残留会复用旧 saver，
    checkpointer 用例 monkeypatch settings 后也须重建。"""
    from app.agent.subagent.maritime import graph as graph_mod

    graph_mod.reset_maritime_graph()
    yield
    graph_mod.reset_maritime_graph()


def _snap(
    tid="T-1", iff="unknown", intent_label="正常过境", confidence=0.9,
    index=0.3, level="low", zone="公海/无管制区", maneuver="常规巡航",
    tcpa=600.0, status="ok",
) -> dict:
    """matrix 元素（TargetSnapshot.vars 形状 dict，对齐 assembly.build_matrix 输出）。"""
    return vars(TargetSnapshot(
        target_id=tid, iff=iff, intent_label=intent_label, confidence=confidence,
        threat_index=index, threat_level=level,
        zone=zone, maneuver=maneuver, tcpa=tcpa, status=status,
    ))


# ============ merge_dicts reducer ============


def test_merge_dicts_parallel_writes():
    assert merge_dicts({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}
    assert merge_dicts(None, {"a": 1}) == {"a": 1}
    assert merge_dicts({"a": 1}, None) == {"a": 1}


# ============ classify_priority：global_threat_level 确定性定级 ============


class TestClassifyPriority:
    def test_severe_p0(self):
        assert classify_priority("severe") == "P0"

    def test_high_p1(self):
        assert classify_priority("high") == "P1"

    def test_moderate_p2(self):
        assert classify_priority("moderate") == "P2"

    def test_low_p2(self):
        assert classify_priority("low") == "P2"

    def test_unknown_value_p2(self):
        """未知值（含 v2 前旧枚举 important/normal）→ P2（宁可不升级）。"""
        assert classify_priority("critical") == "P2"
        assert classify_priority("important") == "P2"
        assert classify_priority("normal") == "P2"

    def test_missing_none_p2(self):
        """缺失（None/空串）→ P2。"""
        assert classify_priority(None) == "P2"
        assert classify_priority("") == "P2"

    def test_case_and_whitespace_normalized(self):
        """大小写/空白归一（operator 契约外漂移容错）。"""
        assert classify_priority(" Severe ") == "P0"
        assert classify_priority("HIGH") == "P1"


# ============ StateGraph：Send 并行 / barrier / 降级 / 每轮必推 ============


def _inc(tid: str, ts: int, x: float = 1.0, iff: str = "unknown"):
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    return UpstreamTargetIncrement(
        target_id=tid, timestamp=ts, name="不明导弹快艇", type="missile_boat",
        iff=iff, rcs=0.4,
        position={"x": x, "y": 2.0, "lon": 121.63, "lat": 31.21, "alt": 0.0},
        motion={"speed": 20.0, "heading": 300.0}, domain="vessel",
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
            # 每目标 2 点（<2 点会被 prepare 跳过）
            pts += [_inc(f"T-{i}", now - 1, x=1.0 + i, iff=iff), _inc(f"T-{i}", now, x=1.1 + i, iff=iff)]
        await track_registry.append_batch(pts)
        return track_registry

    def _install_operator_mocks(self, monkeypatch, fail_targets=(), delay=0.05,
                                agent_result=None):
        """mock 算子 + 海防智能体 + 回写 + publish；返回观测记录。

        agent_result=None 模拟智能体降级（ai_assess=None，无 AI 文案）。
        fake_af_situation 返回 global_threat_level=severe → 定级恒 P0
        （确定性映射，与智能体成败无关）；T-0（hostile）威胁指数 0.82，
        其余目标 0.40 常态。
        """
        from app.agent.subagent.maritime import assembly as asm_mod
        from app.agent.subagent.maritime import graph as graph_mod

        obs = {"concurrent": 0, "peak": 0, "threat_intents": [],
               "agent_calls": 0, "writebacks": []}

        # fake 响应体对齐 2026-11 规范 v2 契约：features_summary 带
        # primary_asset 嵌套（cpa_km/tcpa_s）+ maneuver_label；意图 8 类枚举
        _FEAT = {
            "position_km": [1.0, 2.0], "speed_kmh": 72.0, "heading_deg": 300.0,
            "zone": "识别区", "maneuver": "straight", "maneuver_label": "直线突防",
            "primary_asset": {"name": "指挥中心", "range_km": 5.0,
                              "cpa_km": 2.0, "tcpa_s": 600.0, "closing": True},
            "domain": "surface",
        }
        _INTENT = {"primary_intent": "confrontation", "primary_label": "对抗活动",
                   "confidence": 0.9, "ambiguous": False}

        async def fake_af_intent(schema, scenario):
            tid = schema["id"]
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            if tid in fail_targets:
                raise OperatorError(f"{tid} 算子不可达")
            return {
                "tid": tid,
                "intent": dict(_INTENT),
                "features_summary": dict(_FEAT),
            }

        async def fake_af_threat(schema, scenario, intent_result=None):
            tid = schema["id"]
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            # barrier 断言：threat 恰好 N 次且拿到完整意图（join 收敛语义）
            obs["threat_intents"].append((tid, (intent_result or {}).get("primary_label")))
            if tid in fail_targets:
                raise OperatorError(f"{tid} 算子不可达")
            index = 0.82 if tid == "T-0" else 0.40
            level = "severe" if tid == "T-0" else "moderate"
            return {
                "tid": tid,
                "name": "不明导弹快艇",
                "threat": {"threat_index": index, "threat_level": level,
                           "level_label": "严重" if tid == "T-0" else "一般",
                           "primary_asset": "指挥中心"},
                "intent": dict(_INTENT),
                "features_summary": dict(_FEAT),
            }

        async def fake_af_situation(schemas, scenario, intents=None, threats=None):
            order = sorted(
                schemas, key=lambda s: -((threats or {}).get(s["id"], {}).get("threat_index", 0.0)
                                         if isinstance((threats or {}).get(s["id"]), dict) else 0.0)
            )
            # threats 映射值是 ThreatResult 整包（含 threat 子 dict）
            def _idx(s):
                r = (threats or {}).get(s["id"]) or {}
                return (r.get("threat") or {}).get("threat_index", 0.0)

            order = sorted(schemas, key=lambda s: -_idx(s))
            return {
                "global_threat_level": "severe", "global_level_label": "严重",
                "main_attack_text": "东侧不明快艇高速抵近", "main_attack_bearing": 90.0,
                "asset_threats": {"指挥中心": 0.82},
                "priority_order": [s["id"] for s in order],
                "alerts": ["【红】T-0 敌性目标抵近指挥中心"],
                "target_summaries": [
                    {"tid": s["id"], "name": "不明导弹快艇", "type": "missile_boat",
                     "type_label": "导弹艇", "iff": "hostile" if s["id"] == "T-0" else "unknown",
                     "features_summary": {"position_km": [1.0, 2.0], "speed_kmh": 72.0,
                                          "heading_deg": 300.0},
                     "alerts": [f"【红】{s['id']} 越入核心禁区"]}
                    for s in schemas
                ],
            }

        async def fake_ainvoke_maritime_agent(matrix, synthesis):
            obs["agent_calls"] += 1
            return agent_result

        async def fake_writeback(card, analysis_md):
            obs["writebacks"].append((card.get("headline"), analysis_md))
            return True

        published = []
        saved_cards = []
        sid_counter = iter(str(i) for i in range(1, 1000))

        async def fake_push_card(card):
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
        monkeypatch.setattr(graph_mod, "ainvoke_maritime_agent", fake_ainvoke_maritime_agent)
        monkeypatch.setattr(graph_mod, "writeback_to_supervisor", fake_writeback)
        monkeypatch.setattr(c2_mod, "push_situation_card", fake_push_card)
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
        # 每轮必推：智能体降级（None）不影响定级（global severe 映射 → P0）
        assert result["priority"] == "P0"
        assert result["card"] is not None
        assert published  # 每轮必推（c2.push_situation_card 被调）
        # 推卡携带态势 id（1~999 纯数字）且 publish/落库同一张卡
        sid = result["card"]["situation_id"]
        assert sid.isdigit() and 1 <= int(sid) <= 999
        assert saved and saved[0]["situation_id"] == sid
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
            # 全量点入档（每目标 2 点，含 timestamp/position/motion 逐点）
            assert len(snap["T-0"]) == 2
            assert {p["position"]["x"] for p in snap["T-0"]} == {1.0, 1.1}
            assert "timestamp" in snap["T-0"][0] and "motion" in snap["T-0"][0]
        finally:
            recorder.reset_for_test()
        await reg.clear()

    async def test_single_target_degradation(self, monkeypatch):
        reg = await self._seed_registry(n=3)
        self._install_operator_mocks(monkeypatch, fail_targets=("T-1",))
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        assert result["matrix"]["T-1"]["status"] == "failed"
        assert result["matrix"]["T-0"]["status"] == "ok"
        assert "T-1" in (result["card"] or {}).get("degraded_targets", [])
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
        """智能体成功 → headline 与 synthesis.ai_assess 均为 AI 产出；定级恒确定性（与智能体无关）。"""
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
        # 定级来自映射（fake_af_situation global severe → P0），非智能体输出
        assert result["priority"] == "P0"
        card = result["card"]
        assert card["priority"] == "P0"
        # reason 字段已永久删除（卡片契约不含）
        assert "reason" not in card
        # headline 由智能体产出（AI 成功路径）
        assert card["headline"] == "T-0 快艇高速突防 威胁严重"
        # AI 研判文案透传 synthesis.ai_assess（前端「AI 研判」标签数据源）
        assert card["synthesis"]["ai_assess"] == "智能体综合文案"
        assert result["analysis_md"] == agent_out["analysis_md"]
        # 数据字段仍是算子确定性结果（LLM 不碰数字）
        assert card["synthesis"]["global_level_label"] == "严重"
        assert card["synthesis"]["priority_order"] == ["T-0", "T-1"]
        assert card["targets"][0]["tid"] == "T-0"
        assert card["targets"][0]["threat_index"] == 0.82
        assert card["targets"][0]["threat_level"] == "severe"
        # synthesis 全字段透传（main_attack_bearing / asset_threats / 全局 alerts）
        assert card["synthesis"]["main_attack_bearing"] == 90.0
        assert card["synthesis"]["asset_threats"] == {"指挥中心": 0.82}
        assert card["synthesis"]["alerts"] == ["【红】T-0 敌性目标抵近指挥中心"]
        # 每目标 alerts 字段透传（build_card_targets 新增）
        assert isinstance(card["targets"][0]["alerts"], list)
        assert card["targets"][0]["alerts"][0].startswith("【红】T-0")
        # 回写主控已启用（graph.py analyze 后 writeback_to_supervisor）：
        # 智能体 analysis_md 以 [海防研判] 问答对入主控记忆
        assert len(obs["writebacks"]) == 1
        wb_headline, wb_md = obs["writebacks"][0]
        assert wb_headline == "T-0 快艇高速突防 威胁严重"
        assert wb_md == agent_out["analysis_md"]
        await reg.clear()

    async def test_agent_degrades_no_ai_assess(self, monkeypatch):
        """智能体降级（None）→ ai_assess=None + headline 模板降级；定级不变，card 仍推。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, agent_result=None)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        card = result["card"]
        assert result["priority"] == "P0"
        assert "reason" not in card
        # 模板 headline 降级：威胁指数最高目标（T-0 severe 0.82）
        assert card["headline"] == "T-0 不明导弹快艇 威胁严重（指数 0.82）"
        # 降级不冒充 AI：ai_assess 为 None（算子文案在 main_attack_text 等字段照常）
        assert card["synthesis"]["ai_assess"] is None
        assert published, "降级轮 card 必推"
        # 回写主控已启用：降级轮模板 analysis_md 同样入主控记忆
        assert len(obs["writebacks"]) == 1
        wb_headline, _wb_md = obs["writebacks"][0]
        assert wb_headline == "T-0 不明导弹快艇 威胁严重（指数 0.82）"
        await reg.clear()

    # ============ 图 checkpointer（每轮唯一 thread，state 可回看）============

    async def test_graph_checkpointer_state_replayable(self, monkeypatch):
        """图 checkpointer：每轮唯一 thread_id 快照，事后 aget_state 回看整轮
        state（matrix/priority/card；含 targets 内 pydantic TargetSchema 的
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
        assert values.get("priority") == "P0"
        assert "T-0" in (values.get("matrix") or {})
        assert values.get("card") is not None
        assert values.get("analysis_md") is not None
        await reg.clear()
