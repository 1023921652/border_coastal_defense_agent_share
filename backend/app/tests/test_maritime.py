"""maritime 子图测试：classify_priority 规则兜底分级 / StateGraph Send 并行 /
barrier / 单目标降级 / 每轮必推 + 智能体分级路径与模板降级路径。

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


# ============ classify_priority：规则兜底分级 ============


class TestClassifyPriority:
    def test_core_zone_p0(self):
        prio, reason = classify_priority({"T-1": _snap(zone="核心禁区")})
        assert prio == "P0" and "核心禁区" in reason

    def test_hostile_high_index_p0(self):
        prio, reason = classify_priority(
            {"T-1": _snap(iff="hostile", index=0.82, level="severe")}
        )
        assert prio == "P0" and "0.82" in reason and "敌" in reason

    def test_hostile_below_p0_line_not_p0(self):
        """hostile 但指数未达 0.75 → 不 P0（0.66 落 P1 档）。"""
        prio, _ = classify_priority(
            {"T-1": _snap(iff="hostile", index=0.66, level="high")}
        )
        assert prio == "P1"

    def test_high_index_p1(self):
        prio, reason = classify_priority({"T-1": _snap(index=0.66, level="high")})
        assert prio == "P1" and "0.66" in reason

    def test_maneuver_warn_p1(self):
        prio, reason = classify_priority({"T-1": _snap(maneuver="直线突防")})
        assert prio == "P1" and "突防" in reason

    def test_tcpa_urgent_p1(self):
        prio, reason = classify_priority({"T-1": _snap(tcpa=120.0)})
        assert prio == "P1" and "120" in reason

    def test_all_quiet_p2(self):
        prio, _ = classify_priority({"T-1": _snap(index=0.3, tcpa=600.0)})
        assert prio == "P2"

    def test_p0_wins_over_p1_targets(self):
        """多目标任一 P0 条件命中 → 整轮 P0。"""
        matrix = {
            "T-1": _snap("T-1", index=0.66),                        # 单看 P1
            "T-2": _snap("T-2", iff="hostile", index=0.82),         # P0
        }
        prio, _ = classify_priority(matrix)
        assert prio == "P0"

    def test_failed_status_ignored(self):
        """算子降级目标不参与判定（宁可不升级）。"""
        matrix = {
            "T-1": _snap("T-1", index=0.3),
            "T-BAD": _snap("T-BAD", iff="hostile", index=0.9, zone="核心禁区", status="failed"),
        }
        prio, _ = classify_priority(matrix)
        assert prio == "P2"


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

        agent_result=None 模拟智能体降级（模板文案 + 规则兜底分级）。
        T-0（hostile）威胁指数 0.82 → 兜底 P0；其余目标 0.40 常态。
        """
        from app.agent.subagent.maritime import assembly as asm_mod
        from app.agent.subagent.maritime import graph as graph_mod

        obs = {"concurrent": 0, "peak": 0, "threat_intents": [],
               "agent_calls": 0, "writebacks": []}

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
                "intent": {"primary_intent": "attack", "primary_label": "攻击突防",
                           "confidence": 0.9, "ambiguous": False},
                "features_summary": {
                    "position": [1.0, 2.0], "speed": 20.0, "heading": 300.0,
                    "zone": "公海/无管制区", "maneuver": "直线突防",
                    "cpa": 2.0, "tcpa": 600.0, "domain": "surface",
                },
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
            level = "severe" if tid == "T-0" else "low"
            return {
                "tid": tid,
                "name": "不明导弹快艇",
                "threat": {"threat_index": index, "threat_level": level,
                           "level_label": "严重" if tid == "T-0" else "低",
                           "primary_asset": "指挥中心"},
                "intent": {"primary_intent": "attack", "primary_label": "攻击突防",
                           "confidence": 0.9, "ambiguous": False},
                "features_summary": {
                    "position": [1.0, 2.0], "speed": 20.0, "heading": 300.0,
                    "zone": "公海/无管制区", "maneuver": "直线突防",
                    "cpa": 2.0, "tcpa": 600.0, "domain": "surface",
                },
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
                     "type_label": "导弹快艇", "iff": "hostile" if s["id"] == "T-0" else "unknown",
                     "features_summary": {"position": [1.0, 2.0], "speed": 20.0, "heading": 300.0},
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
        assert all(intent == "攻击突防" for _, intent in obs["threat_intents"])
        # 每轮必推：智能体降级（None）→ 规则兜底分级（T-0 hostile+0.82 → P0）
        assert result["priority"] == "P0"
        assert result["card"] is not None
        assert published  # 每轮必推（c2.push_situation_card 被调）
        # 推卡携带态势 id（1~999 纯数字）且 publish/落库同一张卡
        sid = result["card"]["situation_id"]
        assert sid.isdigit() and 1 <= int(sid) <= 999
        assert saved and saved[0]["situation_id"] == sid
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

    # ============ analyze_node 节点：智能体分级 / 模板降级 ============

    async def test_agent_priority_used(self, monkeypatch):
        """智能体成功 → 分级与文案层来自智能体输出（headline/synthesis/reason/priority）。"""
        reg = await self._seed_registry(n=2)
        agent_out = {
            "headline": "智能体标题：T-0 威胁抬升",
            "synthesis_text": "智能体综合文案",
            "priority": "P1",
            "reason": "智能体分级依据",
            "analysis_md": "**智能体标题：T-0 威胁抬升**\n\n矩阵摘要…",
        }
        obs, published, _ = self._install_operator_mocks(
            monkeypatch, agent_result=agent_out
        )
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        assert obs["agent_calls"] == 1
        # 智能体分级覆盖规则兜底（矩阵含 T-0 hostile+0.82，兜底会给 P0，智能体判 P1 为准）
        assert result["priority"] == "P1"
        card = result["card"]
        assert card["priority"] == "P1"
        assert card["headline"] == "智能体标题：T-0 威胁抬升"
        assert card["synthesis"]["text"] == "智能体综合文案"
        assert card["reason"] == "智能体分级依据"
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
        assert wb_headline == "智能体标题：T-0 威胁抬升"
        assert wb_md == agent_out["analysis_md"]
        await reg.clear()

    async def test_agent_degrades_to_template_and_rule_priority(self, monkeypatch):
        """智能体降级（None）→ 模板文案 + 规则兜底分级（T-0 hostile+0.82 → P0），card 仍推。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, agent_result=None)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        card = result["card"]
        assert result["priority"] == "P0"
        assert "敌" in result["reason"] or "0.82" in result["reason"]
        # 模板 headline：威胁指数最高目标（T-0 severe 0.82）
        assert card["headline"] == "T-0 不明导弹快艇 威胁严重（指数 0.82）"
        assert published, "降级轮 card 必推"
        # 回写主控已启用：降级轮模板 analysis_md 同样入主控记忆
        assert len(obs["writebacks"]) == 1
        wb_headline, _wb_md = obs["writebacks"][0]
        assert wb_headline == "T-0 不明导弹快艇 威胁严重（指数 0.82）"
        await reg.clear()
