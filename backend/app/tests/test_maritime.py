"""maritime 子图测试：Gate 五条件 / 迟滞 / 持久性 / 置信度门 / 三通道决策
+ StateGraph Send 并行 / barrier / 单目标降级 / skip 路径。

纯内存单测（算子/publish/LLM 全 mock，不触 MySQL/Redis）——
pytestmark no_db_reset 跳过 conftest 每测试全表 TRUNCATE。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.agent.subagent.maritime import gate as gate_mod
from app.agent.subagent.maritime.gate import (
    CONFIDENCE_GATE,
    GateDecision,
    TargetSnapshot,
    evaluate,
    reset_gate_state,
)
from app.agent.subagent.maritime.state import merge_dicts
from app.agent.tool._shared.exceptions import OperatorError

pytestmark = pytest.mark.no_db_reset


def _snap(
    tid="T-1", flag="unknown", intent="正常过境", confidence=0.9,
    score=30, level="low", tags=None, status="ok",
) -> TargetSnapshot:
    return TargetSnapshot(
        target_id=tid, flag=flag, intent=intent, confidence=confidence,
        threat_score=score, threat_level=level,
        anomaly_tags=tags or [], status=status,
    )


@pytest.fixture(autouse=True)
def _fresh_gate():
    reset_gate_state()
    yield
    reset_gate_state()


# ============ merge_dicts reducer ============


def test_merge_dicts_parallel_writes():
    assert merge_dicts({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}
    assert merge_dicts(None, {"a": 1}) == {"a": 1}
    assert merge_dicts({"a": 1}, None) == {"a": 1}


# ============ Gate：首轮与三通道 ============


class TestGateChannels:
    def test_first_round_forced_p2(self):
        # 首轮即使高危也强制 P2（防重启警报风暴）
        d = evaluate({"T-1": _snap(score=90, level="critical", intent="逃逸对抗")})
        assert d.passed and d.priority == "P2"

    def test_p0_escalation_immediate(self):
        evaluate({"T-1": _snap(score=40, level="medium")})  # 首轮 P2，建基线
        d = evaluate({"T-1": _snap(score=85, level="critical")})
        assert d.passed and d.priority == "P0"
        assert "威胁升级" in d.reason

    def test_p1_rate_limited_then_heartbeat(self, monkeypatch):
        t = 1_000_000.0
        monkeypatch.setattr(gate_mod.time, "time", lambda: t)
        evaluate({"T-1": _snap(score=40, level="medium")})  # 首轮 P2，last_push=t
        # P1 事件（运动突变）但距上次推送 0s → skip
        d = evaluate({"T-1": _snap(score=40, level="medium", tags=["speed_surge"])})
        assert not d.passed
        # 推进 6s（> P1 限频 5s）→ P1 放行
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 6)
        d = evaluate({"T-1": _snap(score=40, level="medium", tags=["speed_surge"])})
        assert d.passed and d.priority == "P1"
        # 推进 10s（无事件、< 30s 心跳）→ skip；推进 31s → P2 心跳
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 16)
        d = evaluate({"T-1": _snap(score=40, level="medium")})
        assert not d.passed
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 47)
        d = evaluate({"T-1": _snap(score=40, level="medium")})
        assert d.passed and d.priority == "P2" and "心跳" in d.reason


# ============ Gate：五条件 ============


class TestGateConditions:
    def _baseline(self, **kw):
        evaluate({"T-1": _snap(**kw)})

    def test_escalation_hysteresis_midband_no_event(self):
        # 中间带（60~74）：rank 变化但 score 未达 75 → 无升级事件（首轮后推 P2 建基线）
        self._baseline(score=40, level="medium")
        d = evaluate({"T-1": _snap(score=70, level="high")})
        # score 70 < 75：不触发 P0；也无其他条件 → 可能 skip 或心跳
        assert not (d.passed and d.priority == "P0")

    def test_downgrade_needs_stability(self, monkeypatch):
        t = 1_000_000.0
        monkeypatch.setattr(gate_mod.time, "time", lambda: t)
        self._baseline(score=85, level="critical")
        # 降级但未稳定 5s → 不触发
        d = evaluate({"T-1": _snap(score=30, level="low")})
        assert not (d.passed and "威胁降级" in d.reason)
        # 稳定 5s 后 → P1（基线仍 critical：skip 轮不更新基线）
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 6)
        d = evaluate({"T-1": _snap(score=30, level="low")})
        assert d.passed and d.priority == "P1" and "威胁降级" in d.reason
        # 推送后基线更新为 low：同状态再评估不再触发
        d2 = evaluate({"T-1": _snap(score=30, level="low")})
        assert not (d2.passed and "威胁降级" in d2.reason)

    def test_intent_change_needs_persistence(self, monkeypatch):
        t = 1_000_000.0
        monkeypatch.setattr(gate_mod.time, "time", lambda: t)
        self._baseline(intent="正常过境")
        # 新意图第 1、2 帧：持久窗 3/5 未达标 → 不触发
        d1 = evaluate({"T-1": _snap(intent="侦察嫌疑")})   # 1 次
        d2 = evaluate({"T-1": _snap(intent="侦察嫌疑")})   # 2 次
        assert not d1.passed and not d2.passed
        # 第 3 帧达标 → P1（侦察嫌疑非高危）；推进 6s 越过 P1 限频
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 6)
        d3 = evaluate({"T-1": _snap(intent="侦察嫌疑")})   # 3 次 → 触发
        assert d3.passed and d3.priority == "P1" and "意图突变" in d3.reason

    def test_intent_high_risk_is_p0(self):
        self._baseline(intent="正常过境")
        for _ in range(2):
            evaluate({"T-1": _snap(intent="抵近敏感目标")})
        d = evaluate({"T-1": _snap(intent="抵近敏感目标")})
        assert d.passed and d.priority == "P0" and "意图突变" in d.reason

    def test_low_confidence_intent_gated(self):
        self._baseline(intent="正常过境")
        for _ in range(3):
            d = evaluate({"T-1": _snap(
                intent="抵近敏感目标", confidence=CONFIDENCE_GATE - 0.05
            )})
        # 置信度 < 0.7 → 意图事件不触发（持久性达标也不放行）
        assert not (d.passed and "意图突变" in (d.reason or ""))

    def test_geo_violation_rising_edge_p0(self):
        # 建基线（无红线，等级不变以隔离条件③）
        evaluate({"T-NEW": _snap("T-NEW", score=40, level="medium")})   # 首轮 P2
        d = evaluate({"T-NEW": _snap("T-NEW", tags=["geo_violation"], score=40, level="medium")})
        assert d.passed and d.priority == "P0" and "geo_violation" in d.reason
        # 推送后基线已含红线标签：持续越界不重复报（skip，未到心跳）
        d2 = evaluate({"T-NEW": _snap("T-NEW", tags=["geo_violation"], score=40, level="medium")})
        assert not d2.passed

    def test_geo_violation_first_seen_new_target(self):
        # 进程首轮之后新目标带红线首见 → 无基线也直接 P0（例外路径）
        evaluate({"T-1": _snap()})   # 首轮 P2
        d = evaluate({"T-NEW": _snap("T-NEW", tags=["geo_violation"], score=80, level="high")})
        assert d.passed and d.priority == "P0" and "geo_violation" in d.reason

    def test_motion_surge_p1(self, monkeypatch):
        t = 1_000_000.0
        monkeypatch.setattr(gate_mod.time, "time", lambda: t)
        self._baseline(score=40, level="medium")
        # 推进 6s 越过 P1 限频；speed_surge 上升沿 → P1
        monkeypatch.setattr(gate_mod.time, "time", lambda: t + 6)
        d = evaluate({"T-1": _snap(score=40, level="medium", tags=["speed_surge"])})
        assert d.passed and d.priority == "P1" and "运动突变" in d.reason

    def test_flag_change_to_black_p0(self):
        self._baseline(flag="unknown", score=40, level="medium")
        d = evaluate({"T-1": _snap(flag="black", score=40, level="medium")})
        assert d.passed and "black" in d.reason

    def test_failed_status_no_events(self):
        self._baseline(score=40, level="medium")
        # 算子降级目标不触发任何事件（但也不炸）
        d = evaluate({"T-1": _snap(score=90, level="critical", status="failed")})
        assert not (d.passed and d.priority == "P0")


# ============ StateGraph：Send 并行 / barrier / 降级 / skip ============


class TestMaritimeGraph:
    async def _seed_registry(self, n=3):
        from datetime import datetime, timedelta, timezone
        from app.agent.tracks.schemas import TrackPoint
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        # ts 取当前时刻——写死历史日期跨天后会被 TTL 窗口清掉（踩过的坑）
        now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        pts = [
            TrackPoint(
                target_id=f"T-{i}", lon=121.5 + i * 0.01, lat=31.2,
                sog=5.0 + i, cog=90.0, ts=now_iso,
                flag="black" if i == 0 else "unknown", anomaly_tags=[],
            )
            for i in range(n)
        ]
        await track_registry.append_batch(pts)
        return track_registry

    def _install_operator_mocks(self, monkeypatch, fail_targets=(), delay=0.05,
                                agent_result=None):
        """mock 算子 + 海防智能体 + 回写 + publish；返回观测记录。

        agent_result=None 模拟智能体降级（走模板文案）。
        """
        from app.agent.subagent.maritime import assembly as asm_mod
        from app.agent.subagent.maritime import graph as graph_mod

        obs = {"concurrent": 0, "peak": 0, "threat_intents": [],
               "agent_calls": 0, "writebacks": []}

        async def fake_af_intent(target_id, track_window, context_hint=""):
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            if target_id in fail_targets:
                raise OperatorError(f"{target_id} 算子不可达")
            return {"intent": "正常过境", "confidence": 0.9, "triggers": [], "reason": "测试"}

        async def fake_af_threat(target_id, track_window, intent_result, zone_relation=""):
            obs["concurrent"] += 1
            obs["peak"] = max(obs["peak"], obs["concurrent"])
            await asyncio.sleep(delay)
            obs["concurrent"] -= 1
            obs["threat_intents"].append((target_id, intent_result.get("intent")))
            if target_id in fail_targets:
                raise OperatorError(f"{target_id} 算子不可达")
            return {"threat_score": 40, "threat_level": "medium", "factors": [], "reason": "测试"}

        async def fake_af_synthesis(targets):
            return {"global_index": 30, "summary": "测试简报", "focus_order": [t["target_id"] for t in targets]}

        async def fake_ainvoke_maritime_agent(matrix, synthesis, priority, reason):
            obs["agent_calls"] += 1
            return agent_result

        async def fake_writeback(card, analysis_md):
            obs["writebacks"].append((card.get("headline"), analysis_md))
            return True

        published = []
        saved_cards = []
        sid_counter = iter(str(i) for i in range(1, 1000))

        async def fake_publish(channel, payload):
            published.append((channel, payload))

        async def fake_save_card(card):
            saved_cards.append(dict(card))

        async def fake_new_sid():
            # 内存取号（真实实现查 MySQL，纯内存单测须隔离）
            return next(sid_counter)

        monkeypatch.setattr(graph_mod, "af_intent", fake_af_intent)
        monkeypatch.setattr(graph_mod, "af_threat", fake_af_threat)
        monkeypatch.setattr(graph_mod, "af_synthesis", fake_af_synthesis)
        monkeypatch.setattr(graph_mod, "ainvoke_maritime_agent", fake_ainvoke_maritime_agent)
        monkeypatch.setattr(graph_mod, "writeback_to_supervisor", fake_writeback)
        monkeypatch.setattr(asm_mod, "str_redis_client", type("F", (), {"publish": staticmethod(fake_publish)}))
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
        assert all(intent == "正常过境" for _, intent in obs["threat_intents"])
        # 首轮 P2 推送（gate 放行）
        assert result["gate_passed"] and result["priority"] == "P2"
        assert result["card"] is not None
        assert published and published[0][0]  # situation_channel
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

    async def test_skip_after_first_round(self, monkeypatch):
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        r1 = await ainvoke_maritime()   # 首轮 P2
        assert r1["gate_passed"]
        r2 = await ainvoke_maritime()   # 相同数据无变化 → skip
        assert not r2["gate_passed"] and r2["card"] is None
        assert len(published) == 1      # 第二轮未推卡
        await reg.clear()

    async def test_no_data_raises(self, monkeypatch):
        from app.agent.subagent.maritime.exceptions import MaritimeNoDataError
        from app.agent.subagent.maritime.service import ainvoke_maritime
        from app.agent.tracks.window import track_registry
        await track_registry.clear()
        with pytest.raises(MaritimeNoDataError):
            await ainvoke_maritime()

    # ============ analyze_node 节点：海防智能体三态 ============

    async def test_agent_success_polishes_card(self, monkeypatch):
        """智能体成功 → card 文案层（headline/synthesis/reason）来自智能体输出。"""
        reg = await self._seed_registry(n=2)
        agent_out = {
            "headline": "智能体标题：T-0 威胁抬升",
            "synthesis_text": "智能体综合文案",
            "reason_polish": "智能体润色原因",
            "analysis_md": "**智能体标题：T-0 威胁抬升**\n\n矩阵摘要…",
        }
        obs, published, _ = self._install_operator_mocks(
            monkeypatch, agent_result=agent_out
        )
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        assert obs["agent_calls"] == 1
        card = result["card"]
        assert card["headline"] == "智能体标题：T-0 威胁抬升"
        assert card["synthesis"]["text"] == "智能体综合文案"
        assert card["reason"] == "智能体润色原因"
        assert result["analysis_md"] == agent_out["analysis_md"]
        # 数据字段仍是算子确定性结果（LLM 不碰数字）
        assert card["synthesis"]["global_index"] == 30
        assert card["targets"][0]["threat_score"] == 40
        # 回写主控当前禁用（graph.py writeback 调用注释中），断言其未发生
        assert obs["writebacks"] == []
        await reg.clear()

    async def test_agent_degrades_to_template(self, monkeypatch):
        """智能体降级（None）→ 模板 headline + 模板 analysis_md，card 仍推仍回写。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, agent_result=None)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        result = await ainvoke_maritime()
        card = result["card"]
        # 模板 headline：威胁分最高的目标（mock 全 40 分 → dict 序首个 T-0）
        assert card["headline"] == "T-0 威胁 40 分（medium）"
        assert published, "降级轮 card 必推"
        # 回写主控当前禁用，模板 analysis_md 不再入主控记忆
        assert obs["writebacks"] == []
        await reg.clear()

    async def test_skip_round_skips_agent_and_writeback(self, monkeypatch):
        """gate skip → analyze_node 节点不执行：不付海防智能体 LLM 成本；回写保持禁用。"""
        reg = await self._seed_registry(n=2)
        obs, published, _ = self._install_operator_mocks(monkeypatch, delay=0.01)
        from app.agent.subagent.maritime.service import ainvoke_maritime
        r1 = await ainvoke_maritime()   # 首轮 P2 → 海防智能体 1 次
        assert r1["gate_passed"] and obs["agent_calls"] == 1
        assert obs["writebacks"] == []
        r2 = await ainvoke_maritime()   # 相同数据 → skip
        assert not r2["gate_passed"]
        assert obs["agent_calls"] == 1, "skip 轮不应再调海防智能体"
        assert obs["writebacks"] == []
        assert len(published) == 1
        await reg.clear()
