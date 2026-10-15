"""四算子单元测试：D-S 意图 / C1-C4 威胁 / 态势综合 / 知识图谱防御筹划。

固定想定 + 3 目标剧本（T01 直线突防 hostile 快艇 / T02 徘徊 unknown 无人机 /
T03 平行巡航 friendly 巡逻艇），行为断言优先于脆弱数值断言。
"""
from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.operators.features import extract_features
from app.operators.intent import fuse_intent
from app.operators.plan import (
    RuleSyntaxError,
    eval_condition,
    generate_plan,
)
from app.operators.synthesis import _circular_mean, assess_situation, compass_text
from app.operators.threat import evaluate_threat_core
from app.schemas import (
    AssessSituationInput,
    DefenseKnowledge,
    PlanGenerationInput,
    Scenario,
    TargetSchema,
    Zone,
)

client = TestClient(app)

# ---- 固定想定：2 要地 + 圆/带双区 + 领海基线 ----

SCENARIO_DICT = {
    "center": [0.0, 0.0],
    "assets": [
        {"name": "指挥中心", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "港口", "x": 8.0, "y": -6.0, "importance": 0.6, "alert_radius": 8.0},
    ],
    "border": [[-10.0, -8.0], [0.0, -6.0], [10.0, -8.0]],
    "zones": [
        {"name": "核心禁区", "center": [0.0, 0.0], "radius": 10.0},
        {"name": "外围警戒带", "baseline": [[-12.0, 4.0], [12.0, 4.0]], "band_width": 5.0},
    ],
    "enemy_side": "east",
    "name": "测试想定",
}

SCENARIO = Scenario.model_validate(SCENARIO_DICT)


def _track(points: list[tuple[float, float, float, float, float]]) -> list[dict]:
    """(t, x, y, alt, speed) → TrackPoint dict 列表。"""
    return [
        {"t": t, "x": x, "y": y, "alt": alt, "speed": s}
        for t, x, y, alt, s in points
    ]


# T01：hostile 导弹快艇，从 (15,-15) 直线冲指挥中心（15 m/s，t 步长 100s）
T01 = TargetSchema.model_validate({
    "id": "T01", "name": "毒鲨级导弹快艇", "type": "missile_boat",
    "iff": "hostile", "rcs": 0.08,
    "track": _track([
        (i * 100, 15.0 - 1.5 * i, -15.0 + 1.5 * i, 0.0, 15.0)
        for i in range(10)
    ]),
})

# T02：unknown 无人机，绕 (14,8) 半径 0.3km 徘徊（5 m/s，飞行高度 120m）——
# 圆心选在警戒带内（距基线投影 4.5km）且核心禁区外（距指挥中心 16.1km），
# 意图 recon + 威胁 moderate → plan 走 monitor_only 分支
T02 = TargetSchema.model_validate({
    "id": "T02", "name": "不明旋翼无人机", "type": "uav",
    "iff": "unknown", "rcs": 0.3,
    "track": _track([
        (i * 30, 14.0 + 0.3 * math.cos(math.radians(i * 45)),
         8.0 + 0.3 * math.sin(math.radians(i * 45)), 120.0, 5.0)
        for i in range(9)
    ]),
})

# T03：friendly 巡逻艇，沿基线平行向东北巡航（8 m/s）
T03 = TargetSchema.model_validate({
    "id": "T03", "name": "我方巡逻艇", "type": "patrol",
    "iff": "friendly", "rcs": 5.5,
    "track": _track([
        (i * 60, -26.0 + 2.0 * i, -12.0 + 0.4 * i, 0.0, 8.0)
        for i in range(6)
    ]),
})

ALL_TARGETS = [T01, T02, T03]

# ---- 知识库：海巡艇（软杀伤）+ 红旗-9（硬拦截）----

KNOWLEDGE = DefenseKnowledge.model_validate({
    "units": [
        {"uid": "UNIT-CG-01", "name": "海巡0101执法艇", "kind": "执法艇",
         "asset": "港口", "magazine": 2},
        {"uid": "UNIT-HQ9", "name": "红旗-9防空连", "kind": "防空单元",
         "asset": "指挥中心", "magazine": 4},
    ],
    "capabilities": [
        {"unit_uid": "UNIT-CG-01", "capability_name": "VHF安全通告",
         "engages": ["missile_boat", "cargo", "fishing"], "pk": 0.6,
         "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-HQ9", "capability_name": "中程防空拦截",
         "engages": ["missile_boat", "uav", "fighter"], "pk": 0.9,
         "soft": False, "layer": "outer"},
    ],
    "feature_rules": [
        {"condition": "rcs < 0.1", "degrade_factor": 0.8,
         "affected_capability": "中程防空拦截"},
    ],
    "intent_policies": [
        {"intent_type": "benign", "policy_description": "保持跟踪监视",
         "allowed_max_force": "监视"},
        {"intent_type": "recon", "policy_description": "先软杀伤警告，视情升级",
         "allowed_max_force": "警告驱离"},
        {"intent_type": "feint", "policy_description": "保持戒备，预留拦截窗口",
         "allowed_max_force": "火力锁定"},
        {"intent_type": "attack", "policy_description": "全梯次拦截处置",
         "allowed_max_force": "硬杀伤"},
    ],
})


# ==============================================================================
# 一、schema 校验
# ==============================================================================


def test_zone_shape_two_choose_one():
    with pytest.raises(ValidationError):  # 都缺
        Zone(name="坏区")
    with pytest.raises(ValidationError):  # 都全
        Zone(name="坏区", center=[0, 0], radius=5.0,
             baseline=[[0, 0], [1, 1]], band_width=2.0)
    with pytest.raises(ValidationError):  # 半给（center 无 radius）
        Zone(name="坏区", center=[0, 0])


def test_extra_field_forbidden():
    with pytest.raises(ValidationError):
        TargetSchema.model_validate({
            "id": "X", "name": "x", "type": "cargo", "iff": "unknown",
            "rcs": 1.0, "track": _track([(0, 1, 1, 0, 5), (10, 2, 2, 0, 5)]),
            "hack": 1,
        })


def test_track_min_two_points():
    with pytest.raises(ValidationError):
        TargetSchema.model_validate({
            "id": "X", "name": "x", "type": "cargo", "iff": "unknown",
            "rcs": 1.0, "track": _track([(0, 1, 1, 0, 5)]),
        })


# ==============================================================================
# 二、意图算子（D-S）
# ==============================================================================


def test_intent_t01_attack():
    intent, feat = fuse_intent(T01, SCENARIO)
    assert intent.primary_intent == "attack"
    assert not intent.ambiguous
    assert intent.confidence > 0.5
    # Σbetp = 1 不变量
    assert sum(intent.betp.values()) == pytest.approx(1.0, abs=1e-3)
    # 冲突因子序列长度 = 证据体数 - 1
    assert len(intent.conflicts) == len(intent.evidence) - 1
    assert all(0.0 <= k < 1.0 for k in intent.conflicts)
    # 特征：直线突防 + 核心禁区
    assert feat["maneuver"] == "直线突防"
    assert feat["zone"] == "核心禁区"


def test_intent_t02_recon():
    intent, feat = fuse_intent(T02, SCENARIO)
    assert intent.primary_intent == "recon"
    assert feat["maneuver"] == "低速徘徊侦察"
    assert feat["zone"] == "外围警戒带"
    assert feat["domain"] == "air"


def test_intent_t03_benign():
    intent, feat = fuse_intent(T03, SCENARIO)
    assert intent.primary_intent == "benign"
    assert feat["is_parallel_border"] is True
    assert feat["maneuver"] == "平行基线巡航"


# ==============================================================================
# 三、威胁算子（C1-C4）
# ==============================================================================


def _assert_threat_invariants(t: TargetSchema):
    threat, intent, feat = evaluate_threat_core(t, SCENARIO)
    c = threat.criteria
    # 准则层全部 clamp 在 [0,1]
    for v in (c.target_capability, c.intent_threat, c.temporal_urgency, c.asset_value):
        assert 0.0 <= v <= 1.0
    # 指数 = 加权重算对账
    expect = 0.28 * c.target_capability + 0.32 * c.intent_threat \
        + 0.25 * c.temporal_urgency + 0.15 * c.asset_value
    assert threat.threat_index == pytest.approx(expect, abs=2e-4)
    return threat


def test_threat_levels_and_reconciliation():
    t1 = _assert_threat_invariants(T01)
    t2 = _assert_threat_invariants(T02)
    t3 = _assert_threat_invariants(T03)
    assert t1.threat_level == "severe"   # 直冲核心禁区
    assert t2.threat_level == "moderate"  # 外围徘徊
    assert t3.threat_level == "low"       # 我方远海
    assert t1.primary_asset == "指挥中心"


def test_threat_intent_precomputed_consistent():
    """回灌预计算 intent 与内部自算的威胁指数一致。"""
    intent, _ = fuse_intent(T01, SCENARIO)
    with_pre = evaluate_threat_core(T01, SCENARIO, intent)[0]
    without = evaluate_threat_core(T01, SCENARIO, None)[0]
    assert with_pre.threat_index == without.threat_index


# ==============================================================================
# 四、态势算子
# ==============================================================================


def test_circular_mean_wraparound():
    assert _circular_mean([0.0, 350.0]) == pytest.approx(355.0, abs=0.1)
    assert _circular_mean([10.0, 350.0]) == pytest.approx(0.0, abs=0.1)
    assert _circular_mean([90.0, 270.0]) == 0.0  # 向量和为零 → 兜底 0
    assert _circular_mean([]) == 0.0


def test_compass_text():
    assert compass_text(0.0) == "正北"
    assert compass_text(90.0) == "正东"
    assert compass_text(359.0) == "正北"


@pytest.mark.asyncio
async def test_assess_situation():
    out = await assess_situation(AssessSituationInput(
        targets=ALL_TARGETS, scenario=SCENARIO
    ))
    assert out.global_threat_level == "severe"
    assert out.global_level_label == "严重"
    # 处置优先级：T01 威胁最大居首
    assert out.priority_order[0] == "T01"
    assert set(out.priority_order) == {"T01", "T02", "T03"}
    # 逐目标摘要齐全，T01 双红警（越入禁区 + 严重威胁）
    assert len(out.target_summaries) == 3
    t01_alerts = next(s for s in out.target_summaries if s.tid == "T01").alerts
    assert any("已越入核心禁区" in a for a in t01_alerts)
    assert any(a.startswith("【红】") for a in t01_alerts)
    # 要地威胁映射含指挥中心
    assert "指挥中心" in out.asset_threats
    assert out.main_attack_text  # 主攻方向文字非空


# ==============================================================================
# 五、防御筹划算子
# ==============================================================================


def test_plan_generation_full_flow():
    out = generate_plan(ALL_TARGETS, SCENARIO, KNOWLEDGE)
    s = out.summary
    assert s.n_targets == 3
    assert s.n_skipped == 1        # T03 friendly
    assert s.n_monitored == 1      # T02 recon+moderate
    assert s.n_intercepted == 1    # T01
    assert s.n_constrained == 0

    by_tid = {p.tid: p for p in out.target_plans}
    # T03：友方跳过
    t03 = by_tid["T03"]
    assert not t03.assigned and not t03.monitor_only
    assert t03.skip_reason == "我方目标，不列入处置"
    # T02：仅监视
    t02 = by_tid["T02"]
    assert t02.monitor_only and not t02.assigned
    # T01：软杀伤 + 梯次拦截
    t01 = by_tid["T01"]
    assert t01.assigned
    assert t01.soft_kill is not None
    assert t01.soft_kill.capability == "VHF安全通告"
    assert len(t01.intercept_layers) == 1
    layer = t01.intercept_layers[0]
    assert layer.layer == "outer"
    assert layer.unit == "红旗-9防空连"
    # 首层发射在软杀伤预留窗口之后
    assert layer.launch_time_offset >= 60
    assert layer.intercept_time_offset > layer.launch_time_offset
    # feature_rules 生效：rcs 0.08 < 0.1 → pk 0.9 × 0.8
    assert layer.effective_pk == pytest.approx(0.72, abs=1e-3)
    # 累计抗击概率 = 1 - Π(1 - pk_i)
    cum = 1.0 - math.prod(1 - ly.effective_pk for ly in t01.intercept_layers)
    assert t01.cumulative_pk == pytest.approx(cum, abs=1e-3)

    # 时间轴升序 + 软杀伤先于发射
    times = [e.t_offset_s for e in out.timeline]
    assert times == sorted(times)
    # 资源审计：红旗-9 消耗 1 发
    hq9 = next(r for r in out.resource_usage if r.uid == "UNIT-HQ9")
    assert hq9.used == 1 and hq9.magazine == 3
    # 中文方案报告
    assert "防御处置方案" in out.plan_text
    assert "T01" in out.plan_text


def test_plan_ammo_exhausted():
    """弹药耗尽：两个 hostile 快艇抢 1 发库存，后者仅剩软杀伤。"""
    t04 = T01.model_copy(update={"id": "T04", "name": "同级2号艇"})
    kb = KNOWLEDGE.model_copy(deep=True)
    hq9 = next(u for u in kb.units if u.uid == "UNIT-HQ9")
    hq9.magazine = 1
    out = generate_plan([T01, t04], SCENARIO, kb)
    by_tid = {p.tid: p for p in out.target_plans}
    # 威胁同分时 TCPA 同分——两艇必有其一拿到拦截、另一弹药耗尽
    with_layers = [p for p in out.target_plans if p.intercept_layers]
    without = [p for p in out.target_plans if not p.intercept_layers]
    assert len(with_layers) == 1
    assert len(without) == 1
    loser = without[0]
    assert loser.assigned and loser.soft_kill is not None  # 软杀伤兜底仍算已处置
    assert loser.intercept_layers == []


def test_plan_no_capability_constrained():
    """知识库不覆盖的类型（潜艇）→ 受限不处置。"""
    sub = T01.model_copy(update={"id": "T05", "name": "不明潜艇", "type": "submarine"})
    out = generate_plan([sub], SCENARIO, KNOWLEDGE)
    p = out.target_plans[0]
    assert not p.assigned and not p.monitor_only
    assert "无适配" in p.skip_reason
    assert out.summary.n_constrained == 1


def test_eval_condition_whitelist():
    assert eval_condition("rcs < 0.1", {"rcs": 0.08}) is True
    assert eval_condition("rcs < 0.1", {"rcs": 0.5}) is False
    assert eval_condition("rcs >= 0.05 and speed > 10", {"rcs": 0.08, "speed": 15.0}) is True
    # 白名单内字段但上下文未提供 → 规则不触发
    assert eval_condition("wave_height > 1.5", {"rcs": 0.5}) is False
    # 恶意表达式 / 白名单外字段 / 非法节点 → RuleSyntaxError
    with pytest.raises(RuleSyntaxError):
        eval_condition("__import__('os').system('ls') == 1", {"rcs": 0.5})
    with pytest.raises(RuleSyntaxError):
        eval_condition("foo < 1", {"rcs": 0.5})
    with pytest.raises(RuleSyntaxError):
        eval_condition("rcs.name < 1", {"rcs": 0.5})
    with pytest.raises(RuleSyntaxError):
        eval_condition("rcs <", {"rcs": 0.5})


# ==============================================================================
# 六、HTTP 端点
# ==============================================================================


def _post(path: str, payload: dict):
    return client.post(path, json=payload)


def test_endpoint_assess_intent():
    resp = _post("/v1/operators/assess-intent",
                 {"target": T01.model_dump(), "scenario": SCENARIO_DICT})
    assert resp.status_code == 200
    body = resp.json()
    assert body["tid"] == "T01"
    assert body["intent"]["primary_intent"] == "attack"
    assert body["features_summary"]["maneuver"] == "直线突防"


def test_endpoint_evaluate_threat():
    resp = _post("/v1/operators/evaluate-threat",
                 {"target": T01.model_dump(), "scenario": SCENARIO_DICT})
    assert resp.status_code == 200
    assert resp.json()["threat"]["threat_level"] == "severe"


def test_endpoint_assess_situation():
    resp = _post("/v1/operators/assess-situation",
                 {"targets": [t.model_dump() for t in ALL_TARGETS],
                  "scenario": SCENARIO_DICT})
    assert resp.status_code == 200
    assert resp.json()["global_threat_level"] == "severe"


def test_endpoint_plan_generation():
    payload = PlanGenerationInput(
        targets=ALL_TARGETS, scenario=SCENARIO, knowledge=KNOWLEDGE
    ).model_dump()
    resp = _post("/v1/operators/plan-generation", payload)
    assert resp.status_code == 200
    assert resp.json()["summary"]["n_intercepted"] == 1


def test_endpoint_plan_no_knowledge_422():
    resp = _post("/v1/operators/plan-generation",
                 {"targets": [T01.model_dump()], "scenario": SCENARIO_DICT})
    assert resp.status_code == 422


def test_endpoint_plan_evil_rule_422():
    kb = KNOWLEDGE.model_copy(deep=True)
    kb.feature_rules[0].condition = "__import__('os').system('ls') == 1"
    payload = PlanGenerationInput(
        targets=[T01.model_dump()], scenario=SCENARIO_DICT, knowledge=kb
    ).model_dump()
    resp = _post("/v1/operators/plan-generation", payload)
    assert resp.status_code == 422


def test_endpoint_extra_field_422():
    resp = _post("/v1/operators/assess-intent",
                 {"target": T01.model_dump(), "scenario": SCENARIO_DICT, "x": 1})
    assert resp.status_code == 422


# ==============================================================================
# 七、特征底座回归
# ==============================================================================


def test_extract_features_cpa_tcpa():
    feat = extract_features(T01, SCENARIO)
    # 直线冲原点：CPA 极小、TCPA 为正
    assert feat["cpa"] < 1.0
    assert feat["tcpa"] > 0
    assert feat["domain"] == "surface"
    assert feat["heading"] == pytest.approx(315.0, abs=0.5)
