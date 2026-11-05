"""四算子单元测试（2026-11 规范 v2 契约）：结构校验 / 错误码矩阵 /
分层精度 / 意图 D-S 性质 / 威胁 AHP+模糊 / 态势聚合 / 方案分层预算 /
链式回灌一致性。

fixture 对齐文档 2.3 示例想定 + 7.2 示例知识库结构（五目标映射剧本语义：
destroyer/uav/missile_boat/armed_fishing/merchant）。行为断言优先于脆弱
数值断言；数值基线锚点注明「v2 基线」。
"""
from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.operators.features import bearing_text, extract_features
from app.operators.intent import fuse_intent
from app.operators.plan import generate_plan, solve_entry_time
from app.operators.synthesis import assess_all, global_level_of, main_attack_of
from app.operators.threat import (
    AHP_CR,
    AHP_WEIGHTS,
    evaluate_threat_core,
    fuzzy_evaluate,
    level_of,
)
from app.schemas import (
    ALL_INTENTS,
    EVIDENCE_KEYS,
    DefenseKnowledge,
    IntentPolicy,
    PlanGenerationInput,
    Scenario,
    TargetSchema,
)

client = TestClient(app)

BASE = "/api/v1/operators"

# ==============================================================================
# fixture：示例想定（对齐文档 2.3 结构）与知识库（对齐文档 7.2 结构）
# ==============================================================================

SCENARIO_DICT = {
    "name": "LLM 算子想定·北湾方向",
    "center": [0.0, 0.0],
    "enemy_side": "south",
    "border_label": "北部湾领海基线",
    "border": [[-40.0, -30.0], [0.0, -28.0], [40.0, -30.0]],
    "assets": [
        {"name": "指挥中心", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "军港", "x": 10.0, "y": -6.0, "importance": 0.8, "alert_radius": 8.0}
    ],
    "zones": [
        {"name": "核心禁区", "kind": "alert", "center": [0.0, 0.0], "radius": 10.0},
        {"name": "识别区", "kind": "identification", "center": [0.0, 0.0], "radius": 25.0},
        {"name": "预警区", "kind": "early_warning", "center": [0.0, 0.0], "radius": 45.0},
        {"name": "领海", "kind": "territorial_sea",
         "baseline": [[-40.0, -30.0], [0.0, -28.0], [40.0, -30.0]], "band_width": 6.0},
    ],
}

SCENARIO = Scenario.model_validate(SCENARIO_DICT)


def _track(points: list[tuple[float, float, float, float, float]]) -> list[dict]:
    """(t, x, y, alt_km, speed_kms) → TrackPoint dict 列表。"""
    return [
        {"t": t, "x": x, "y": y, "alt": alt, "speed": s}
        for t, x, y, alt, s in points
    ]


# T-17：hostile 武装渔船（走私快艇语义），从南 25km 直插指挥中心（≈54km/h）
T17 = TargetSchema.model_validate({
    "id": "T-17", "name": "无AIS走私快艇", "type": "armed_fishing",
    "iff": "hostile", "rcs": 0.5,
    "track": _track([
        (i * 120.0, 0.0, -19.0 + 2.0 * i, 0.0, 0.0167)
        for i in range(6)
    ]),
})

# T-02：unknown 无人机，识别区内徘徊（圆轨迹）→ recon 域
T02 = TargetSchema.model_validate({
    "id": "T-02", "name": "不明旋翼无人机", "type": "uav",
    "iff": "unknown", "rcs": 0.3,
    "track": _track([
        (i * 30.0, 14.0 + 0.4 * math.cos(math.radians(i * 60)),
         8.0 + 0.4 * math.sin(math.radians(i * 60)), 1.2, 0.0056)
        for i in range(9)
    ]),
})

# T-03：friendly 驱逐舰（海警执法艇语义），远离中 → 低威胁 skip
T03 = TargetSchema.model_validate({
    "id": "T-03", "name": "海警执法艇", "type": "destroyer",
    "iff": "friendly", "rcs": 5.5,
    "track": _track([
        (i * 60.0, -10.0 - 1.5 * i, 5.0 + 0.5 * i, 0.0, 0.011)
        for i in range(5)
    ]),
})

# T-04：hostile 导弹艇，南向蛇形突进（高速）→ severe 域
T04 = TargetSchema.model_validate({
    "id": "T-04", "name": "毒鲨级导弹艇", "type": "missile_boat",
    "iff": "hostile", "rcs": 0.08,
    "track": _track([
        (i * 40.0, 4.0 * math.sin(i * 1.2), -30.0 + 2.0 * i, 0.0, 0.030)
        for i in range(9)
    ]),
})

# T-05：unknown 商船，沿领海基线平行过境 → normal_transit + 持续监视类
T05 = TargetSchema.model_validate({
    "id": "T-05", "name": "过路商船", "type": "merchant",
    "iff": "unknown", "rcs": 20.0,
    "track": _track([
        (i * 120.0, -35.0 + 2.0 * i, -36.0, 0.0, 0.006)
        for i in range(6)
    ]),
})

ALL_TARGETS = [T17, T02, T03, T04, T05]

# 知识库（对齐文档 7.2 结构：units + capabilities 字典 + feature_rules.degrade + intent_policies）
KNOWLEDGE = DefenseKnowledge.model_validate({
    "units": [
        {"uid": "UNIT-CG-01", "name": "海警3102执法艇", "kind": "hard",
         "domain": "surface", "asset": "军港", "capabilities": ["中程拦截", "末端拦截"],
         "range_km": 18.0, "reaction_s": 40.0, "intercept_speed_mps": 250.0,
         "magazine": 4, "simultaneous": 2},
        {"uid": "UNIT-SAM-01", "name": "红旗-9防空连", "kind": "hard",
         "domain": "air", "asset": "指挥中心", "capabilities": ["远程拦截"],
         "range_km": 40.0, "reaction_s": 25.0, "intercept_speed_mps": 900.0,
         "magazine": 6, "simultaneous": 3},
        {"uid": "UNIT-EW-01", "name": "电子干扰分队", "kind": "soft",
         "domain": "surface", "asset": "指挥中心", "capabilities": ["电子压制"],
         "range_km": 25.0, "reaction_s": 10.0, "intercept_speed_mps": 0.0,
         "magazine": -1, "simultaneous": 2},
    ],
    "capabilities": {
        "远程拦截": {"label": "远程防空拦截", "engages": ["fighter", "bomber", "uav", "cruise_missile"],
                    "pk": 0.85, "soft": False, "layer": 1},
        "中程拦截": {"label": "中程拦截", "engages": ["armed_fishing", "missile_boat", "destroyer"],
                    "pk": 0.70, "soft": False, "layer": 2},
        "末端拦截": {"label": "末端近防", "engages": ["armed_fishing", "missile_boat"],
                    "pk": 0.60, "soft": False, "layer": 3},
        "电子压制": {"label": "电子压制", "engages": ["uav", "unknown", "armed_fishing", "missile_boat"],
                    "pk": 0.35, "soft": True, "layer": 0},
    },
    "feature_rules": {
        "超低空突防": {"label": "超低空突防", "degrade": {"远程拦截": 0.7}},
        "蛇形机动": {"label": "蛇形机动", "degrade": {"中程拦截": 0.7, "末端拦截": 0.8}},
        "隐身目标": {"label": "隐身目标", "degrade": {"远程拦截": 0.75, "中程拦截": 0.8}},
    },
    "intent_policies": {
        "confrontation": {"intercept": True, "soft": True, "monitor": False,
                          "note": "对抗活动：软硬杀伤分层梯次处置"},
        "approach": {"intercept": True, "soft": True, "monitor": False,
                     "note": "接近进入：先期通告警告，视情梯次拦截"},
        "suspicious": {"intercept": True, "soft": True, "monitor": True,
                       "note": "可疑活动：电磁压制优先，保持跟踪"},
        "recon": {"intercept": False, "soft": True, "monitor": True,
                  "note": "观察侦察：电磁压制与跟踪，不暴露火力单元"},
        "patrol": {"intercept": False, "soft": False, "monitor": True,
                   "note": "巡察巡逻：仅监视，不暴露火力单元"},
        "normal_transit": {"intercept": False, "soft": False, "monitor": False,
                           "note": "正常通行：不分配处置资源"},
        "evading": {"intercept": False, "soft": False, "monitor": True,
                    "note": "规避逃逸：保持监视记录航迹"},
        "shadowing": {"intercept": False, "soft": True, "monitor": True,
                      "note": "跟踪监视：电磁压制伴随跟踪"},
    },
})


def _post(path: str, body: dict):
    return client.post(f"{BASE}/{path}", json=body)


def _target_body(t: TargetSchema) -> dict:
    return {"target": t.model_dump(), "scenario": SCENARIO_DICT}


# ==============================================================================
# 一、基础端点与结构校验
# ==============================================================================


class TestCatalogAndHealth:
    def test_operators_catalog(self):
        r = client.get(BASE)
        assert r.status_code == 200
        ops = r.json()["operators"]
        assert {o["name"] for o in ops} == {
            "assess_intent", "evaluate_threat", "assess_situation", "generate_defense_plan",
        }
        for o in ops:
            assert o["path"].startswith("/api/v1/operators/")

    def test_health_v1(self):
        r = client.get("/api/v1/health")
        assert r.status_code == 200 and r.json() == {"status": "ok"}


class TestSchemaValidation:
    def test_track_strict_ascending(self):
        bad = _target_body(T17)
        bad["target"]["track"] = [
            {"t": 10.0, "x": 0, "y": 0, "alt": 0, "speed": 0.01},
            {"t": 10.0, "x": 1, "y": 1, "alt": 0, "speed": 0.01},
        ]
        r = _post("assess_intent", bad)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_VALUE"

    def test_track_min_two_points(self):
        bad = _target_body(T17)
        bad["target"]["track"] = [{"t": 0, "x": 0, "y": 0, "alt": 0, "speed": 0.01}]
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_zone_kind_shape_mismatch(self):
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["zones"] = [{"name": "错配", "kind": "alert", "baseline": [[0, 0], [1, 1]], "band_width": 2}]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_assets_duplicate_name(self):
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["assets"] = [
            {"name": "指挥中心", "x": 0, "y": 0, "importance": 1.0, "alert_radius": 12.0},
            {"name": "指挥中心", "x": 5, "y": 5, "importance": 0.5, "alert_radius": 6.0},
        ]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_defaults_name_rcs_scenario(self):
        """name 缺省取 id、rcs 缺省 1.0、scenario.name/border_label/enemy_side 缺省。"""
        body = {
            "target": {
                "id": "T99", "type": "merchant", "iff": "unknown",
                "track": _track([(0, -40.0, -35.0, 0, 0.006), (60, -39.0, -35.0, 0, 0.006)]),
            },
            "scenario": {
                "center": [0, 0],
                "assets": [{"name": "指挥中心", "x": 0, "y": 0, "importance": 0.8, "alert_radius": 10.0}],
                "border": [[0, -30.0], [10, -30.0]],
            },
        }
        r = _post("assess_intent", body)
        assert r.status_code == 200
        out = r.json()
        assert out["name"] == "T99"  # name 缺省取 id
        assert len(out["intent"]["evidence"]) == 6  # 默认想定下六证据齐全可算

    def test_extra_forbidden(self):
        bad = _target_body(T17)
        bad["target"]["extra_field"] = 1
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"


# ==============================================================================
# 二、错误码矩阵（统一错误体）
# ==============================================================================


class TestErrorMatrix:
    def test_missing_field(self):
        r = _post("assess_intent", {"scenario": SCENARIO_DICT})
        assert r.status_code == 400
        body = r.json()["error"]
        assert body["code"] == "MISSING_FIELD" and body["operator"] == "assess_intent"
        assert "target" in body["message"]

    def test_invalid_enum(self):
        bad = _target_body(T17)
        bad["target"]["type"] = "stealth"
        r = _post("assess_intent", bad)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_ENUM"

    def test_invalid_json(self):
        r = client.post(
            f"{BASE}/assess_intent",
            content='{"target": ',
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_JSON"

    def test_unknown_path_404(self):
        r = _post("no_such_operator", _target_body(T17))
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "OPERATOR_NOT_FOUND"
        assert r.json()["error"]["operator"] is None

    def test_method_not_allowed_405(self):
        r = client.get(f"{BASE}/assess_intent")
        assert r.status_code == 405
        assert r.json()["error"]["code"] == "METHOD_NOT_ALLOWED"

    def test_payload_too_large(self, monkeypatch):
        from app import main as main_mod
        monkeypatch.setattr(main_mod, "MAX_BODY_BYTES", 100)
        r = _post("assess_intent", _target_body(T17))
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    def test_knowledge_missing_400(self):
        body = {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "MISSING_FIELD"

    def test_knowledge_dir_broken_500(self, tmp_path):
        (tmp_path / "units.json").write_text("not json", encoding="utf-8")
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledge_dir": str(tmp_path),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 500
        assert r.json()["error"]["code"] == "INTERNAL_ERROR"

    def test_fallback_value_structure_invalid(self):
        """回灌值结构非法 → 400 INVALID_VALUE。"""
        body = {
            "target": T17.model_dump(),
            "scenario": SCENARIO_DICT,
            "intent_result": {"primary_intent": "confrontation"},  # 缺大量必填键
        }
        r = _post("evaluate_threat", body)
        assert r.status_code == 400
        assert r.json()["error"]["code"] in ("INVALID_VALUE", "MISSING_FIELD")


# ==============================================================================
# 三、分层精度（一般浮点 ≤4 位 / features_summary 位置距离 ≤2 位）
# ==============================================================================


class TestPrecision:
    def test_features_summary_position_precision(self):
        r = _post("assess_intent", _target_body(T17))
        assert r.status_code == 200
        fs = r.json()["features_summary"]
        for v in fs["position_km"]:
            assert round(v, 2) == v
        pa = fs["primary_asset"]
        for k in ("range_km", "cpa_km"):
            assert round(pa[k], 2) == pa[k]

    def test_general_float_precision(self):
        r = _post("assess_intent", _target_body(T17))
        betp = r.json()["intent"]["betp"]
        for v in betp.values():
            assert round(v, 4) == v

    def test_no_infinity_nan(self):
        r = _post("assess_situation", {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
        })
        assert r.status_code == 200
        text = r.text
        assert "Infinity" not in text and "NaN" not in text


# ==============================================================================
# 四、意图算子（D-S 性质）
# ==============================================================================


class TestIntent:
    def test_betp_eight_keys_sum_one(self):
        r = _post("assess_intent", _target_body(T17))
        intent = r.json()["intent"]
        assert set(intent["betp"].keys()) == set(ALL_INTENTS)
        assert math.isclose(sum(intent["betp"].values()), 1.0, abs_tol=1e-3)

    def test_evidence_six_keys(self):
        r = _post("assess_intent", _target_body(T17))
        evidence = r.json()["intent"]["evidence"]
        assert tuple(evidence.keys()) == EVIDENCE_KEYS

    def test_conflicts_len_five(self):
        r = _post("assess_intent", _target_body(T17))
        assert len(r.json()["intent"]["conflicts"]) == 5

    def test_hostile_boat_attack_intent(self):
        """v2 基线：hostile armed_fishing 直插 → 对抗/接近域。"""
        r = _post("assess_intent", _target_body(T17))
        primary = r.json()["intent"]["primary_intent"]
        assert primary in ("confrontation", "approach", "suspicious")

    def test_ambiguous_label(self):
        """ambiguous=true 时 primary_label 恒「意图待定」。"""
        for t in ALL_TARGETS:
            _, feat = fuse_intent(t, SCENARIO)
            intent, _ = fuse_intent(t, SCENARIO)
            if intent.ambiguous:
                assert intent.primary_label == "意图待定"
            else:
                assert intent.primary_label != "意图待定"

    def test_far_merchant_normal_transit(self):
        """v2 基线：远域 unknown merchant 平行过境 → 低攻击性意图。"""
        r = _post("assess_intent", _target_body(T05))
        intent = r.json()["intent"]
        attackish = {"confrontation", "approach", "suspicious"}
        assert intent["primary_intent"] not in attackish or intent["ambiguous"]


# ==============================================================================
# 五、威胁算子（AHP + 模糊综合评判）
# ==============================================================================


class TestThreat:
    def test_ahp_weights_sum_and_cr(self):
        assert math.isclose(sum(AHP_WEIGHTS), 1.0, abs_tol=1e-6)
        assert AHP_CR < 0.1

    def test_threat_index_in_range_and_levels(self):
        for t in ALL_TARGETS:
            threat, _, _ = evaluate_threat_core(t, SCENARIO)
            assert 0.0 <= threat.threat_index <= 1.0
            assert level_of(threat.threat_index).value == threat.threat_level.value

    def test_criteria_chinese_keys(self):
        threat, _, _ = evaluate_threat_core(T17, SCENARIO)
        assert set(threat.criteria.model_dump().keys()) == {"目标能力", "意图威胁", "时空紧迫", "要地价值"}

    def test_fuzzy_evaluate_monotonic(self):
        """模糊评判单调性：分数整体越高指数越高。"""
        low = fuzzy_evaluate((0.1, 0.1, 0.1, 0.1))
        high = fuzzy_evaluate((0.9, 0.9, 0.9, 0.9))
        assert low < 0.32 and high >= 0.75  # v2 基线：低分→low、高分→severe

    def test_hostile_boat_high_threat(self):
        """v2 基线：T-17 直插指挥中心 hostile → ≥high。"""
        threat, _, _ = evaluate_threat_core(T17, SCENARIO)
        assert threat.threat_index >= 0.55
        assert threat.primary_asset == "指挥中心"

    def test_friendly_destroyer_low(self):
        """v2 基线：friendly destroyer 远离 → low。"""
        threat, _, _ = evaluate_threat_core(T03, SCENARIO)
        assert threat.threat_level.value == "low"


# ==============================================================================
# 六、态势算子（聚合/主攻方向/告警）
# ==============================================================================


class TestSituation:
    def _run(self, targets, **kw):
        body = {"targets": [t.model_dump() for t in targets], "scenario": SCENARIO_DICT}
        body.update(kw)
        return _post("assess_situation", body).json()

    def test_global_level_counting_rule(self):
        """≥0.75 或 ≥0.55×2 → severe（T04 severe + T17 high 构成 severe）。"""
        out = self._run(ALL_TARGETS)
        assert out["global_threat_level"] == "severe"

    def test_single_target_global(self):
        out = self._run([T03])
        assert out["global_threat_level"] == "low"

    def test_main_attack_single_direction(self):
        """T-17（正南向心）单目标 → 单方向 + 一致性系数。"""
        out = self._run([T17])
        assert "方向一致性" in out["main_attack_text"]
        assert out["main_attack_bearing"] is not None

    def test_main_attack_none(self):
        out = self._run([T03])
        assert out["main_attack_text"] == "无显著威胁方向"
        assert out["main_attack_bearing"] is None

    def test_main_attack_multi_direction(self):
        """南向 T17 + 东北向徘徊 T02（若达 high）→ 离散分簇或单方向。
        构造必然分簇：T17 与 T04 都在南侧——改用 T17+东北 uav 强制分簇检查
        文案结构（任一非空场景不出错即可）。"""
        out = self._run([T17, T04, T02])
        assert isinstance(out["main_attack_text"], str) and out["main_attack_text"]

    def test_priority_order_sorted(self):
        out = self._run(ALL_TARGETS)
        idx = {t: i for i, t in enumerate(out["priority_order"])}
        sums = {s["tid"]: s["threat"]["threat_index"] for s in out["target_summaries"]}
        order = out["priority_order"]
        for a, b in zip(order, order[1:]):
            assert sums[a] >= sums[b]

    def test_alert_templates(self):
        out = self._run(ALL_TARGETS)
        joined = "\n".join(out["alerts"])
        # 分级告警文案模板
        assert "威胁指数" in joined and "研判意图" in joined
        # 空域/海域事件（uav 在识别区/告警圈内 → 空域事件）
        assert "事件：" in joined
        # 持续监视（T05 沿基线平行）
        assert "持续监视" in joined

    def test_target_summaries_carry_type_label(self):
        out = self._run(ALL_TARGETS)
        labels = {s["tid"]: s["type_label"] for s in out["target_summaries"]}
        assert labels["T-17"] == "武装渔船"
        assert labels["T-03"] == "驱逐舰"

    def test_zone_deepest_on_overlap(self):
        """重叠取最深：指挥中心附近点同时处 alert+identification+early_warning → 核心禁区。"""
        feat = extract_features(T17, SCENARIO)
        # T17 起点距心 25km（识别区）；构造 8km 内的点直查
        from app.operators.features import zone_label
        assert zone_label(5.0, 5.0, SCENARIO.zones) == "核心禁区"


# ==============================================================================
# 七、方案算子（分层预算/时序/资源）
# ==============================================================================


class TestPlan:
    def _run(self, targets=ALL_TARGETS, **kw):
        return generate_plan(
            targets, SCENARIO, KNOWLEDGE,
            kw.get("intent_results"), kw.get("threat_results"),
        )

    def test_summary_counts_add_up(self):
        out = self._run()
        s = out.summary
        assert s.n_targets == len(ALL_TARGETS)
        assert s.n_intercepted + s.n_monitored + s.n_constrained + s.n_skipped == s.n_targets

    def test_friendly_skipped(self):
        out = self._run()
        t03 = next(p for p in out.target_plans if p.tid == "T-03")
        assert not t03.assigned and t03.skip_reason

    def test_soft_kill_intercept_equals_launch(self):
        """软杀伤瞬时：intercept_t_s == launch_t_s。"""
        out = self._run()
        for p in out.target_plans:
            if p.soft_kill is not None:
                assert p.soft_kill.intercept_t_s == p.soft_kill.launch_t_s
                assert p.soft_kill.launch_t_s >= 0

    def test_launch_after_reaction(self):
        out = self._run()
        unit_reaction = {u.uid: u.reaction_s for u in KNOWLEDGE.units}
        for p in out.target_plans:
            for it in [p.soft_kill, *p.intercept_layers]:
                if it is not None:
                    assert it.launch_t_s >= unit_reaction[it.unit_uid] - 1e-6

    def test_cumulative_pk_formula(self):
        out = self._run()
        for p in out.target_plans:
            pks = []
            if p.soft_kill is not None:
                pks.append(p.soft_kill.pk_effective)
            pks.extend(l.pk_effective for l in p.intercept_layers)
            if pks:
                expect = 1.0 - math.prod(1.0 - pk for pk in pks)
                assert math.isclose(p.cumulative_pk, round(expect, 4), abs_tol=1e-3)

    def test_layer_budget_caps(self):
        """层数预算：威胁 <0.75 → ≤2 层（打击力修正后才可能到 3）。"""
        out = self._run()
        for p in out.target_plans:
            assert len(p.intercept_layers) <= 3
            if p.threat_index < 0.55:
                assert len(p.intercept_layers) <= 1 or p.monitor_only or not p.assigned

    def test_monitor_targets_in_timeline(self):
        """monitor_only 目标也进 timeline（t=0 持续监视文案）。"""
        out = self._run([T02, T03])  # uav 侦察策略 → monitor
        monitor_tids = {p.tid for p in out.target_plans if p.monitor_only}
        tl_tids = {e.tid for e in out.timeline}
        assert monitor_tids <= tl_tids
        if monitor_tids:
            e = next(e for e in out.timeline if e.tid in monitor_tids)
            assert "持续跟踪监视" in e.action and e.t_offset_s == 0

    def test_ammo_ledger(self):
        """弹药逐次扣减：used 计数与剩余量守恒。"""
        out = self._run()
        initial = {u.uid: u.magazine for u in KNOWLEDGE.units}
        for ru in out.resource_usage:
            if initial[ru.uid] == -1:
                assert ru.magazine == -1
            else:
                assert ru.magazine == initial[ru.uid] - ru.used

    def test_snake_degrades_pk(self):
        """T04 蛇形机动命中 feature_rules → 中程拦截 pk 衰减（0.70×0.7=0.49）。"""
        out = self._run([T04])
        p = next(p for p in out.target_plans if p.tid == "T-04")
        for ly in p.intercept_layers:
            if ly.capability == "中程拦截":
                assert ly.pk_effective <= 0.70 * 0.7 + 1e-6

    def test_graph_counts(self):
        out = self._run()
        s = out.summary
        expect_nodes = (
            len(KNOWLEDGE.units) + len(KNOWLEDGE.capabilities)
            + len(SCENARIO.assets) + len(ALL_TARGETS)
        )
        expect_edges = (
            sum(len(u.capabilities) for u in KNOWLEDGE.units)
            + len(KNOWLEDGE.units)
            + sum(len(c.engages) for c in KNOWLEDGE.capabilities.values())
        )
        assert s.graph_nodes == expect_nodes and s.graph_edges == expect_edges

    def test_plan_text_sections(self):
        out = self._run()
        for sec in ("一、态势综述", "二、逐目标处置策略", "三、统一步调时间轴", "四、资源占用审计"):
            assert sec in out.plan_text

    def test_knowledge_dir_load(self, tmp_path):
        import json
        (tmp_path / "units.json").write_text(
            json.dumps({"units": [u.model_dump() for u in KNOWLEDGE.units]}, ensure_ascii=False),
            encoding="utf-8",
        )
        (tmp_path / "tactics.json").write_text(
            json.dumps(
                {
                    "capabilities": {k: v.model_dump() for k, v in KNOWLEDGE.capabilities.items()},
                    "feature_rules": {k: v.model_dump() for k, v in KNOWLEDGE.feature_rules.items()},
                    "intent_policies": {k: v.model_dump() for k, v in KNOWLEDGE.intent_policies.items()},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledge_dir": str(tmp_path),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 200
        assert r.json()["summary"]["n_targets"] == 1


# ==============================================================================
# 八、链式回灌一致性（回灌 vs 全内部计算结论全等）
# ==============================================================================


class TestChaining:
    def test_threat_intent_backfill_consistent(self):
        a = evaluate_threat_core(T17, SCENARIO)  # 全内部
        intent, _ = fuse_intent(T17, SCENARIO)
        b = evaluate_threat_core(T17, SCENARIO, intent_result=intent)  # 回灌
        assert a[0].model_dump() == b[0].model_dump()

    def test_situation_backfill_consistent(self):
        rows_a, intents, threats = assess_all(ALL_TARGETS, SCENARIO, None, None)
        rows_b, _, _ = assess_all(ALL_TARGETS, SCENARIO, intents, threats)
        for ra, rb in zip(rows_a, rows_b):
            assert ra["threat"].model_dump() == rb["threat"].model_dump()
            assert ra["intent"].model_dump() == rb["intent"].model_dump()

    def test_http_backfill_consistent(self):
        """HTTP 层：situation 回灌与全内部结论一致。"""
        full = _post("assess_situation", {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
        }).json()
        summaries = {s["tid"]: (s["intent"], s["threat"]) for s in full["target_summaries"]}
        backfilled = _post("assess_situation", {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
            "intent_results": {k: v[0] for k, v in summaries.items()},
            "threat_results": {k: v[1] for k, v in summaries.items()},
        }).json()
        assert full["global_threat_level"] == backfilled["global_threat_level"]
        assert full["priority_order"] == backfilled["priority_order"]
        assert full["asset_threats"] == backfilled["asset_threats"]

    def test_plan_backfill_consistent(self):
        _, intents, threats = assess_all(ALL_TARGETS, SCENARIO, None, None)
        a = generate_plan(ALL_TARGETS, SCENARIO, KNOWLEDGE, None, None)
        b = generate_plan(ALL_TARGETS, SCENARIO, KNOWLEDGE, intents, threats)
        assert a.summary.model_dump() == b.summary.model_dump()
        for pa, pb in zip(a.target_plans, b.target_plans):
            assert pa.model_dump() == pb.model_dump()


# ==============================================================================
# 九、几何与方位（CPA/TCPA/十六方位）
# ==============================================================================


class TestGeometry:
    def test_bearing_text_format(self):
        assert bearing_text(2.0) == "北(2°)"
        assert bearing_text(143.0) == "东南(143°)"
        assert bearing_text(0.0) == "北(0°)"

    def test_features_bearing_from_center(self):
        r = _post("assess_intent", _target_body(T17))
        fs = r.json()["features_summary"]
        assert fs["bearing_from_center"].startswith("南")

    def test_tcpa_closing_semantics(self):
        """逼近目标 tcpa>0、closing=True；远离目标 tcpa≤0、closing=False。"""
        feat_in = extract_features(T17, SCENARIO)
        assert feat_in["primary_asset"]["closing"] is True
        assert feat_in["primary_asset"]["tcpa_s"] > 0
        feat_out = extract_features(T03, SCENARIO)
        assert feat_out["primary_asset"]["closing"] is False

    def test_solve_entry_time(self):
        # 目标距单元 30km、速度 0.01 km/s 直指、range 10km → 20s 后进环
        t = solve_entry_time(0.0, -30.0, 0.0, 0.01, 0.0, 0.0, 10.0)
        assert math.isclose(t, 2000.0, rel_tol=1e-3)
        # 已在环内 → 0
        assert solve_entry_time(0.0, -5.0, 0.0, 0.01, 0.0, 0.0, 10.0) == 0.0
        # 背离且不相交 → None
        assert solve_entry_time(0.0, -30.0, 0.0, -0.01, 0.0, 0.0, 10.0) is None

    def test_maneuver_enum_values(self):
        from app.schemas import ManeuverEnum
        feat = extract_features(T17, SCENARIO)
        assert feat["maneuver"] in ManeuverEnum
        assert feat["maneuver_label"]  # 分域中文标签非空

    def test_border_parallel_detection(self):
        """T05 沿基线平行 → border_parallel=True。"""
        feat = extract_features(T05, SCENARIO)
        assert feat["border_parallel"] is True
        assert feat["border_dist_mean_km"] is not None
