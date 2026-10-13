"""算子服务单元测试（确定性规则版）：features 特征层 / intent 决策表 7 路径 /
threat 五因子锚点与不变量 / synthesis 权重与排序 / coa 模板 / schema 严格性。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.operators.coa import _COA_TABLE, build_coa
from app.operators.features import RECENT_K, extract_features
from app.operators.intent import assess_intent
from app.operators.synthesis import synthesize_situation
from app.operators.threat import _level, assess_threat
from app.schemas import (
    CoaRequest,
    IntentRequest,
    IntentResponse,
    SynthesisRequest,
    TargetAssessment,
    ThreatRequest,
    TrackPoint,
)


def _point(**kw) -> TrackPoint:
    base = dict(target_id="T-1", lon=121.5, lat=31.2, sog=5.0, cog=90.0,
                ts="2026-10-08T15:00:00+08:00")
    base.update(kw)
    return TrackPoint(**base)


def _win(n=30, flag="unknown", tags=(), cog=90.0, sog=5.0, pattern="line") -> list[TrackPoint]:
    """构造窗口：line=直线（loiter≈0）；shuttle=往返（loiter≈1）。"""
    pts = []
    for i in range(n):
        lon = 121.5 + (0.001 * i if pattern == "line" else (0.001 if i % 2 else -0.001))
        pts.append(_point(
            lon=round(lon, 4), lat=31.2, sog=sog, cog=cog,
            flag=flag, anomaly_tags=list(tags),
        ))
    return pts


def _assess(win, target_id="T-1", **kw):
    return assess_intent(IntentRequest(target_id=target_id, track_window=win, **kw))


def _threat(win, intent="正常过境", conf=0.9):
    from app.schemas import IntentBrief
    return assess_threat(ThreatRequest(
        target_id="T-1", track_window=win,
        intent_result=IntentBrief(intent=intent, confidence=conf),
    ))


# ============ features 特征层 ============


def test_features_tag_ratio_and_recent():
    win = _win(n=30, tags=["geo_violation"])
    f = extract_features(win)
    assert f.n == 30 and f.ratio("geo_violation") == pytest.approx(1.0)
    assert f.in_recent("geo_violation")

    # 前 20 点带标签、后 10 点不带 → 曾有但最近不在
    win2 = [_point(anomaly_tags=(["geo_violation"] if i < 20 else []))
            for i in range(30)]
    f2 = extract_features(win2)
    assert f2.has("geo_violation")
    assert f2.ratio("geo_violation") == pytest.approx(20 / 30)
    assert not f2.in_recent("geo_violation")


def test_features_turn_wraparound():
    # 350° → 10°：环绕归一后是 20° 而非 340°
    win = [_point(cog=350.0), _point(cog=10.0)]
    f = extract_features(win)
    assert f.max_turn_deg == pytest.approx(20.0)
    assert f.sharp_turn_cnt == 0  # 20 < 25 阈值


def test_features_loiter_line_vs_shuttle():
    line = extract_features(_win(n=30, pattern="line"))
    shuttle = extract_features(_win(n=30, pattern="shuttle", sog=3.0))
    assert line.loiter_index < 0.2
    assert shuttle.loiter_index > 0.9


def test_features_recent_k_cap():
    win = _win(n=50, tags=["ais_off"])
    f = extract_features(win)
    # tags_recent 只看最后 RECENT_K 个点
    assert f.n == 50
    win2 = [p.model_copy(update={"anomaly_tags": ["ais_off"] if i >= 50 - RECENT_K else []})
            for i, p in enumerate(_win(n=50))]
    assert extract_features(win2).in_recent("ais_off")


# ============ intent：决策表 7 路径 ============


class TestIntentDecisionTable:
    async def test_rule1_ais_off(self):
        r = await _assess(_win(tags=["ais_off"]))
        assert r.intent == "关AIS静默"
        assert r.confidence == pytest.approx(0.95)  # 全窗覆盖：0.80+0.15
        assert any("ais_off" in t for t in r.triggers)

    async def test_rule1_ais_off_brief(self):
        # 短暂中断（1/30 点）：基础档置信度，不叠加持续加成
        win = [_point(anomaly_tags=(["ais_off"] if i == 0 else []))
               for i in range(30)]
        r = await _assess(win)
        assert r.intent == "关AIS静默"
        assert 0.80 <= r.confidence < 0.95

    async def test_rule2_geo_violation(self):
        r = await _assess(_win(tags=["geo_violation"]))
        assert r.intent == "抵近敏感目标"
        assert r.confidence >= 0.90  # 全窗覆盖 0.82+0.13
        assert "当前仍在越界" in r.reason

    async def test_rule2_geo_history(self):
        win = [_point(anomaly_tags=(["geo_violation"] if i < 20 else []))
               for i in range(30)]
        r = await _assess(win)
        assert r.intent == "抵近敏感目标"
        assert "已离开红线" in r.reason

    async def test_rule3_cpa_alarm(self):
        r = await _assess(_win(tags=["cpa_alarm"]))
        assert r.intent == "抵近敏感目标"
        assert r.confidence == pytest.approx(0.78)

    async def test_rule4_flee_black(self):
        # black + 双标签短暂出现：black 分支不看占比
        win = [_point(flag="black", anomaly_tags=(["speed_surge", "sharp_turn"] if i == 0 else []))
               for i in range(30)]
        r = await _assess(win)
        assert r.intent == "逃逸对抗"
        assert 0.65 <= r.confidence <= 0.85  # 基础 0.65 + black 修正 0.05

    async def test_rule4_flee_unknown_needs_ratio(self):
        # unknown + 短暂双标签（占比 <0.3）→ 不判逃逸（防误报），落默认过境
        win = [_point(anomaly_tags=(["speed_surge", "sharp_turn"] if i == 0 else []))
               for i in range(30)]
        r = await _assess(win)
        assert r.intent == "正常过境"

    async def test_rule4_flee_unknown_sustained(self):
        r = await _assess(_win(tags=["speed_surge", "sharp_turn"]))
        assert r.intent == "逃逸对抗"
        assert 0.65 <= r.confidence <= 0.78  # 无 flag 修正

    async def test_rule5_recon_loiter(self):
        r = await _assess(_win(n=30, pattern="shuttle", sog=3.0))
        assert r.intent == "侦察嫌疑"
        assert 0.55 <= r.confidence <= 0.68  # 运动学推断压低（gate 0.7 门只记账）

    async def test_rule5_recon_repeated_turns(self):
        # 反复急转（cog 90/150 交替，单步 60°≥25°）独立触发侦察
        win = [_point(cog=(90.0 if i % 2 == 0 else 150.0), flag="white")
               for i in range(10)]
        r = await _assess(win)
        assert r.intent == "侦察嫌疑"

    async def test_rule6_patrol_white(self):
        r = await _assess(_win(flag="white"))
        assert r.intent == "常规巡逻"
        assert r.confidence == pytest.approx(0.80)  # 0.85 - white 0.05

    async def test_rule7_transit_default(self):
        r = await _assess(_win())
        assert r.intent == "正常过境"
        assert r.confidence == pytest.approx(0.78)

    async def test_rule7_transit_black_no_tags(self):
        r = await _assess(_win(flag="black"))
        assert r.intent == "正常过境"
        assert r.confidence == pytest.approx(0.65)  # 0.60 + black 0.05

    async def test_gate_coupling_direct_evidence_ge_075(self):
        """直接证据路径（规则 1-3）置信度 ≥0.75——gate 意图突变事件可触发。"""
        for tags in (["ais_off"], ["geo_violation"], ["cpa_alarm"]):
            r = await _assess(_win(tags=tags))
            assert r.confidence >= 0.75, f"{tags} 直接证据置信度不足"

    async def test_determinism(self):
        win = _win(tags=["geo_violation"], flag="black")
        r1 = await _assess(win)
        r2 = await _assess(win)
        assert r1.model_dump_json() == r2.model_dump_json()


# ============ threat：锚点 / 因子 / 不变量 ============


class TestThreatScoring:
    @pytest.mark.parametrize("score,level", [
        (0, "low"), (39, "low"), (40, "medium"), (69, "medium"),
        (70, "high"), (84, "high"), (85, "critical"), (100, "critical"),
    ])
    def test_level_anchors(self, score, level):
        assert _level(score) == level

    async def test_anchor_black_geo_critical_91(self):
        """锚点场景：black+抵近(高conf)+当前越界+持续 = 38+30+15+8 = 91 critical
        （与 LLM 时代实测 92 对齐；gate 升级线 75 可触发）。"""
        win = _win(flag="black", tags=["geo_violation"])
        r = await _threat(win, intent="抵近敏感目标", conf=0.85)
        assert r.threat_score == 91 and r.threat_level == "critical"

    async def test_anchor_white_normal_low(self):
        r = await _threat(_win(flag="white"), intent="正常过境", conf=0.9)
        assert r.threat_score == 5 and r.threat_level == "low"

    async def test_geo_active_vs_history_delta(self):
        active = await _threat(_win(flag="black", tags=["geo_violation"]),
                               intent="抵近敏感目标", conf=0.85)
        hist_win = [_point(flag="black", anomaly_tags=(["geo_violation"] if i < 20 else []))
                    for i in range(30)]
        history = await _threat(hist_win, intent="抵近敏感目标", conf=0.85)
        assert active.threat_score - history.threat_score == 10  # 30 vs 20
        assert "当前仍在越界" in active.reason or any("当前仍在越界" in f.detail for f in active.factors)

    async def test_low_confidence_intent_halved(self):
        win = _win(flag="black", tags=["geo_violation"])
        r = await _threat(win, intent="抵近敏感目标", conf=0.5)  # <0.6 → 19
        assert r.threat_score == 19 + 30 + 15 + 8
        assert r.threat_level == "high"

    async def test_factors_sum_invariant(self):
        """不变量：factors 加权和 == threat_score（含溢出截断场景）。"""
        scenarios = [
            (_win(flag="black", tags=["geo_violation"]), "抵近敏感目标", 0.85),
            (_win(flag="black", tags=["ais_off"]), "关AIS静默", 0.9),
            # 溢出：38+30+15+15+8=106 → 截断到 100
            (_win(flag="black", tags=["ais_off", "geo_violation", "speed_surge",
                                      "sharp_turn", "track_resumed"]), "关AIS静默", 0.9),
            (_win(flag="white"), "常规巡逻", 0.85),
            (_win(pattern="shuttle", sog=3.0), "侦察嫌疑", 0.6),
        ]
        for win, intent, conf in scenarios:
            r = await _threat(win, intent=intent, conf=conf)
            assert r.threat_score == sum(f.weight for f in r.factors)
            assert 0 <= r.threat_score <= 100

    async def test_overflow_caps_at_100(self):
        win = _win(flag="black", tags=["ais_off", "geo_violation", "speed_surge",
                                       "sharp_turn", "track_resumed"])
        r = await _threat(win, intent="关AIS静默", conf=0.9)
        assert r.threat_score == 100 and r.threat_level == "critical"

    async def test_white_list_factor_zero(self):
        """white 名单因子 = 0（weight 非负约束，不给负分）。"""
        r = await _threat(_win(flag="white"), intent="正常过境", conf=0.9)
        assert all(f.factor != "名单" for f in r.factors)  # 0 分因子不输出


# ============ synthesis：权重 / 排序 / 文案 ============


def _ta(tid, level="low", score=10, flag="unknown", tags=(), status="ok", intent="正常过境"):
    return TargetAssessment(
        target_id=tid, flag=flag, intent=intent, threat_score=score,
        threat_level=level, anomaly_tags=list(tags), status=status,
    )


class TestSynthesis:
    async def test_weight_composition(self):
        """三路加权：0.5×top + 0.3×min(20×高危数,60) + 0.2×异常密度。"""
        targets = [
            _ta("T-A", "critical", 90, "black", ["geo_violation"]),  # per=3
            _ta("T-B", "low", 20, "white"),
            _ta("T-C", "medium", 50),
        ]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        # 0.5×90 + 0.3×20 + 0.2×((3+0+0)/3×25) = 45+6+5 = 56
        assert r.global_index == 56
        assert r.focus_order == ["T-A", "T-C", "T-B"]

    async def test_high_count_capped(self):
        # 4 个高危 → min(20×4, 60) = 60（cap 生效）
        targets = [
            _ta(f"T-{i}", "critical", 85, tags=["geo_violation"]) for i in range(4)
        ] + [_ta("T-9", "low", 10)]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        # anomaly per = (3×4+0)/5 = 2.4 → 60；0.5×85+0.3×60+0.2×60 = 42.5+18+12 = 72.5 → round 72
        assert r.global_index == 72

    async def test_focus_order_black_first_same_level(self):
        targets = [
            _ta("T-Y", "high", 80, "unknown"),
            _ta("T-X", "high", 75, "black"),  # 同级 black 在前，分数低也排前
        ]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert r.focus_order == ["T-X", "T-Y"]

    async def test_focus_order_stable_by_id(self):
        targets = [_ta("T-2", "low", 30), _ta("T-1", "low", 30)]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert r.focus_order == ["T-1", "T-2"]

    async def test_degraded_excluded(self):
        targets = [
            _ta("T-1", "medium", 50),
            _ta("T-F", "critical", 99, status="failed"),
        ]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert "T-F" not in r.focus_order
        assert "研判降级" in r.summary

    async def test_all_degraded(self):
        targets = [_ta("T-1", status="failed"), _ta("T-2", status="failed")]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert r.global_index == 0 and r.focus_order == []
        assert "降级" in r.summary

    async def test_calm_summary(self):
        targets = [_ta("T-1", "low", 20), _ta("T-2", "low", 10)]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert r.summary.startswith("态势平稳")
        assert r.global_index == 10  # 0.5×20

    async def test_high_risk_summary(self):
        targets = [_ta("T-A", "critical", 90, "black", ["geo_violation"], intent="抵近敏感目标"),
                   _ta("T-B", "high", 75, intent="侦察嫌疑")]
        r = await synthesize_situation(SynthesisRequest(targets=targets))
        assert r.summary.startswith("T-A")
        assert "高危目标 2 个" in r.summary
        assert "黑名单" in r.summary

    async def test_determinism(self):
        targets = [_ta("T-A", "critical", 90, "black", ["geo_violation"]),
                   _ta("T-B", "low", 20)]
        req = SynthesisRequest(targets=targets)
        r1 = await synthesize_situation(req)
        r2 = await synthesize_situation(req)
        assert r1.model_dump_json() == r2.model_dump_json()


# ============ coa 规则模板（保留） ============


@pytest.mark.parametrize("level", ["low", "medium", "high", "critical"])
def test_coa_all_levels(level):
    resp = build_coa(CoaRequest(target_id="T-17", threat_level=level, zone="测试区"))
    assert resp.actions, f"{level} 应有处置行动"
    assert resp.constraints, f"{level} 应有约束条件"
    assert all("T-17" in a for a in resp.actions[1:]), "行动应带目标 ID"
    assert resp.actions[0] == "处置区域：测试区"
    # 表模板不被污染（浅拷贝生效）
    assert _COA_TABLE[level].actions[0] != resp.actions[1] or "[T-17]" in resp.actions[1]


def test_coa_no_zone():
    resp = build_coa(CoaRequest(target_id="T-1", threat_level="low"))
    assert not any(a.startswith("处置区域") for a in resp.actions)


# ============ coa-card：态势级方案 ============


def _card_req(**kw) -> "CoaCardRequest":
    from app.schemas import CoaCardRequest, CoaCardTarget
    base = dict(
        situation_id="A3F5B7C9D0E1F2A3",
        priority="P0",
        headline="T-17 越核心禁区，威胁升至高危",
        global_index=78,
        targets=[
            CoaCardTarget(target_id="T-17", flag="black", intent="抵近敏感目标",
                          threat_score=82, threat_level="high"),
            CoaCardTarget(target_id="T-09", flag="white", intent="常规巡逻",
                          threat_score=20, threat_level="low"),
        ],
    )
    base.update(kw)
    return CoaCardRequest(**base)


class TestCoaCard:
    def test_p0_multi_target(self):
        from app.operators.coa import build_coa_card
        r = build_coa_card(_card_req())
        # 全局首条拼态势概要（id + headline + 指数 + 档位）
        assert r.overall[0].startswith("态势 A3F5B7C9D0E1F2A3：T-17")
        assert "全域指数 78/100" in r.overall[0] and "P0" in r.overall[0]
        # P0 → critical 档全局行动（含应急预案条目）
        assert any("应急预案" in a for a in r.overall[1:])
        assert any("ROE" in c for c in r.constraints)
        # 分目标：每目标独立条目（black high 升 critical）
        by_id = {p.target_id: p for p in r.per_target}
        assert set(by_id) == {"T-17", "T-09"}
        assert any("[T-17]" in a for a in by_id["T-17"].actions)
        assert any("围控" in a for a in by_id["T-17"].actions)  # 升档后含 critical 行动
        assert any("[T-09]" in a for a in by_id["T-09"].actions)
        assert any("例行监视" in a for a in by_id["T-09"].actions)  # low 档
        # 意图前置
        assert by_id["T-17"].actions[0] == "意图研判：抵近敏感目标"

    @pytest.mark.parametrize("priority,word", [
        ("P0", "应急预案"), ("P1", "前出查证"), ("P2", "持续跟踪"),
    ])
    def test_priority_level_mapping(self, priority, word):
        from app.operators.coa import build_coa_card
        r = build_coa_card(_card_req(priority=priority))
        assert any(word in a for a in r.overall[1:]), f"{priority} 应映射到对应档位"

    def test_black_escalation_capped(self):
        from app.operators.coa import build_coa_card
        from app.schemas import CoaCardTarget
        r = build_coa_card(_card_req(targets=[
            CoaCardTarget(target_id="T-99", flag="black", threat_level="critical"),
        ]))
        assert any("围控" in a for a in r.per_target[0].actions)  # critical 封顶不越界

    def test_no_intent_no_prefix(self):
        from app.operators.coa import build_coa_card
        from app.schemas import CoaCardTarget
        r = build_coa_card(_card_req(targets=[
            CoaCardTarget(target_id="T-01", threat_level="low"),
        ]))
        assert not r.per_target[0].actions[0].startswith("意图研判")

    def test_strict_schema_rejects_unknown_field(self):
        from pydantic import ValidationError
        from app.schemas import CoaCardRequest
        with pytest.raises(ValidationError):
            CoaCardRequest(situation_id="X", priority="P0", targets=[
                {"target_id": "T-1", "threat_level": "low", "oops": 1},
            ])
        with pytest.raises(ValidationError):
            CoaCardRequest(situation_id="X", priority="P9", targets=[
                {"target_id": "T-1", "threat_level": "low"},
            ])
        with pytest.raises(ValidationError):
            CoaCardRequest(situation_id="X", priority="P0", targets=[])

    def test_endpoint_roundtrip(self):
        """HTTP 端点契约：路由注册 + response_model 序列化。"""
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as client:
            resp = client.post("/v1/operators/coa-card", json=_card_req().model_dump())
            assert resp.status_code == 200
            body = resp.json()
            assert set(body) == {"overall", "per_target", "constraints"}
            assert len(body["per_target"]) == 2
            # 拼错字段 422
            bad = _card_req().model_dump()
            bad["prio"] = bad.pop("priority")
            assert client.post("/v1/operators/coa-card", json=bad).status_code == 422


# ============ schema 严格性（保留） ============


def test_track_point_extra_forbid():
    with pytest.raises(ValidationError):
        _point(unknown_field=1)


def test_track_point_bounds():
    with pytest.raises(ValidationError):
        _point(lon=200)
    with pytest.raises(ValidationError):
        _point(lat=95)


def test_intent_response_enum_guard():
    IntentResponse(intent="正常过境", confidence=0.9)
    with pytest.raises(ValidationError):
        IntentResponse(intent="编造意图", confidence=0.9)
    with pytest.raises(ValidationError):
        IntentResponse(intent="正常过境", confidence=1.5)


def test_threat_request_requires_intent():
    with pytest.raises(ValidationError):
        ThreatRequest(target_id="T-1", track_window=[_point()], intent_result=None)


def test_synthesis_request_min_targets():
    with pytest.raises(ValidationError):
        SynthesisRequest(targets=[])
