"""四算子单元测试（算子接口规范 V1.0 契约）：结构校验 / 错误码矩阵 /
分层精度 / 意图 D-S 性质 / 威胁 AHP+模糊 / 态势聚合 / 方案分层预算 /
链式回灌一致性 / 经纬度投影与多边形几何。

fixture 经纬度化（接口规范 V1.0）：想定原点 = 指挥中心多边形质心
(lon 0, lat 0)，kx=111.32 / ky=110.574；目标航迹以内部 km 意图反演
经纬度点（type 两值：uav/boat）。行为断言优先于脆弱数值断言；
数值基线锚点注明「V1.0 基线」（type 收窄后与 v2 基线必然漂移）。
"""
from __future__ import annotations

import math
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import app
from app.operators.features import (
    bearing_text,
    build_scene,
    extract_features,
    point_in_poly,
    project_track,
    to_lonlat,
    zone_label,
)
from app.operators.intent import fuse_intent
from app.operators.plan import (
    _Engage,
    _SKIP_FRIENDLY,
    _aggregate_equipments,
    _layer_budget,
    _render_task_text,
    generate_plan,
    solve_entry_time,
)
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
    TASK_TYPES,
    TASK_TYPE_LABELS,
    THREAT_THRESHOLDS,
    DefenseKnowledge,
    PlanTask,
    Scenario,
    TargetSchema,
)

client = TestClient(app)

BASE = "/api/v1/operators"

# ==============================================================================
# fixture：经纬度想定（对齐文档 1.1 坐标约定）与知识库（对齐文档 7.2 结构）
# ==============================================================================

# 投影系数（原点 lat0=0：kx=111.32·cos(0°)；与 features.py 常数一致）
KX = 111.320
KY = 110.574

SCENARIO_DICT = {
    "name": "LLM 算子想定·北湾方向",
    "enemySide": "south",
    "borderLabel": "北部湾领海基线",
    # 内部 km 意图：[[-40,-30],[0,-28],[40,-30]]
    "border": [
        [-40.0 / KX, -30.0 / KY],
        [0.0, -28.0 / KY],
        [40.0 / KX, -30.0 / KY],
    ],
    "assets": [
        # 方形 ±0.09°（≈±10km）→ 质心 (0,0)、等效警戒半径 ≈14.1km
        {"name": "指挥中心", "importance": 1.0,
         "assetsCoordinates": [[-0.09, -0.09], [0.09, -0.09], [0.09, 0.09], [-0.09, 0.09]]},
    ],
    "zones": [
        {"name": "核心禁区", "kind": "alert",
         "zonesCoordinates": [[-0.09, -0.09], [0.09, -0.09], [0.09, 0.09], [-0.09, 0.09]]},
        {"name": "识别区", "kind": "identification",
         "zonesCoordinates": [[-0.225, -0.225], [0.225, -0.225], [0.225, 0.225], [-0.225, -0.225]]},
        {"name": "预警区", "kind": "early_warning",
         "zonesCoordinates": [[-0.405, -0.405], [0.405, -0.405], [0.405, 0.405], [-0.405, 0.405]]},
        # 领海带（内部 km：y ∈ [-30,-24]、x ∈ [-40,40]）
        {"name": "领海", "kind": "territorial_sea",
         "zonesCoordinates": [
             [-40.0 / KX, -30.0 / KY], [40.0 / KX, -30.0 / KY],
             [40.0 / KX, -24.0 / KY], [-40.0 / KX, -24.0 / KY],
         ]},
    ],
}

SCENARIO = Scenario.model_validate(SCENARIO_DICT)
SCENE = build_scene(SCENARIO)


def _track(points: list[tuple[float, float, float, float, float]]) -> list[dict]:
    """(t, x_km, y_km, alt_m, speed_ms) → 经纬度 TrackPoint dict 列表。"""
    return [
        {
            "t": t,
            "longitude": round(x / KX, 6),
            "latitude": round(y / KY, 6),
            "altitude": alt,
            "speed": spd,
        }
        for t, x, y, alt, spd in points
    ]


# T-17：hostile boat（走私快艇语义），从南 19km 直插指挥中心（16.7m/s ≈ 54km/h）
T17 = TargetSchema.model_validate({
    "uuid": "T-17", "type": "boat", "iff": "hostile", "rcs": 0.5,
    "track": _track([
        (i * 120.0, 0.0, -19.0 + 2.0 * i, 0.0, 16.7)
        for i in range(6)
    ]),
})

# T-02：unknown uav，识别区内徘徊（圆轨迹）→ recon 域
T02 = TargetSchema.model_validate({
    "uuid": "T-02", "type": "uav", "iff": "unknown", "rcs": 0.3,
    "track": _track([
        (i * 30.0, 14.0 + 0.4 * math.cos(math.radians(i * 60)),
         8.0 + 0.4 * math.sin(math.radians(i * 60)), 1200.0, 5.6)
        for i in range(9)
    ]),
})

# T-03：friendly boat（海警执法艇语义），远离中 → 低威胁 skip
T03 = TargetSchema.model_validate({
    "uuid": "T-03", "type": "boat", "iff": "friendly", "rcs": 5.5,
    "track": _track([
        (i * 60.0, -10.0 - 1.5 * i, 5.0 + 0.5 * i, 0.0, 11.0)
        for i in range(5)
    ]),
})

# T-04：hostile boat（导弹快艇语义），远处蛇形向心突进（30m/s、rcs 0.08 隐身档；
# 末点 ≈21km 在装备 18km 包线外 → 硬拦截有发射窗口）
T04 = TargetSchema.model_validate({
    "uuid": "T-04", "type": "boat", "iff": "hostile", "rcs": 0.08,
    "track": _track([
        (i * 40.0, 4.0 * math.sin(i * 1.2), -45.0 + 3.0 * i, 0.0, 30.0)
        for i in range(9)
    ]),
})

# T-05：unknown boat（过路商船语义），沿领海基线平行过境 → 持续监视类
T05 = TargetSchema.model_validate({
    "uuid": "T-05", "type": "boat", "iff": "unknown", "rcs": 20.0,
    "track": _track([
        (i * 120.0, -35.0 + 2.0 * i, -36.0, 0.0, 6.0)
        for i in range(6)
    ]),
})

ALL_TARGETS = [T17, T02, T03, T04, T05]

# T-06：hostile boat 远处直线逼近（专项：末点 31km 在全部装备包线外，
# 供方案算子硬拦截可行路径断言）
T06 = TargetSchema.model_validate({
    "uuid": "T-06", "type": "boat", "iff": "hostile", "rcs": 1.0,
    "track": _track([
        (i * 60.0, 0.0, -40.0 + 1.5 * i, 0.0, 30.0)
        for i in range(7)
    ]),
})

# 知识库（文档 7.2 结构：units camel + range m + domain air|surface；
# capabilities engages 两值 uav/boat）
KNOWLEDGE = DefenseKnowledge.model_validate({
    "units": [
        {"uid": "UNIT-CG-01", "name": "海警3102执法艇", "kind": "hard",
         "domain": "surface", "asset": "指挥中心",
         "capabilities": ["VHF通告", "航线封堵拦截", "登临检查"],
         "range": 18000.0, "reaction": 40.0, "interceptSpeed": 250.0,
         "magazine": 4, "simultaneous": 2},
        {"uid": "UNIT-SAM-01", "name": "无人机反制系统", "kind": "hard",
         "domain": "air", "asset": "指挥中心", "capabilities": ["远程拦截"],
         "range": 40000.0, "reaction": 25.0, "interceptSpeed": 900.0,
         "magazine": 6, "simultaneous": 3},
        {"uid": "UNIT-EW-01", "name": "电子干扰分队", "kind": "soft",
         "domain": "surface", "asset": "指挥中心", "capabilities": ["电子压制"],
         "range": 25000.0, "reaction": 10.0, "interceptSpeed": 0.0,
         "magazine": -1, "simultaneous": 2},
    ],
    "capabilities": {
        "远程拦截": {"label": "远程防空拦截", "engages": ["uav"], "pk": 0.85, "soft": False, "layer": 1},
        "航线封堵拦截": {"label": "航线封堵拦截", "engages": ["boat"], "pk": 0.70, "soft": False, "layer": 2},
        "登临检查": {"label": "登临检查", "engages": ["boat"], "pk": 0.90, "soft": False, "layer": 3},
        "VHF通告": {"label": "VHF通告", "engages": ["boat", "uav"], "pk": 0.30, "soft": True, "layer": 0},
        "电子压制": {"label": "电子压制", "engages": ["uav", "boat"], "pk": 0.35, "soft": True, "layer": 0},
    },
    "featureRules": {
        "超低空突防": {"label": "超低空突防", "degrade": {"远程拦截": 0.7}},
        "蛇形机动": {"label": "蛇形机动", "degrade": {"航线封堵拦截": 0.7}},
        "隐身目标": {"label": "隐身目标", "degrade": {"远程拦截": 0.75, "航线封堵拦截": 0.8}},
    },
    "intentPolicies": {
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
            {"t": 10.0, "longitude": 0.0, "latitude": 0.0, "altitude": 0.0, "speed": 10.0},
            {"t": 10.0, "longitude": 0.001, "latitude": 0.001, "altitude": 0.0, "speed": 10.0},
        ]
        r = _post("assess_intent", bad)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_VALUE"

    def test_track_min_two_points(self):
        bad = _target_body(T17)
        bad["target"]["track"] = [
            {"t": 0.0, "longitude": 0.0, "latitude": 0.0, "altitude": 0.0, "speed": 10.0}
        ]
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_invalid_type_enum(self):
        bad = _target_body(T17)
        bad["target"]["type"] = "destroyer"  # V1.0 两值外 → 400
        r = _post("assess_intent", bad)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_ENUM"

    def test_longitude_out_of_range(self):
        bad = _target_body(T17)
        bad["target"]["track"][0]["longitude"] = 200.0
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_zone_polygon_min_three_points(self):
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["zones"] = [{"name": "退化", "kind": "alert",
                       "zonesCoordinates": [[0, 0], [0.1, 0]]}]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_asset_polygon_min_three_points(self):
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["assets"] = [{"name": "指挥中心", "importance": 1.0,
                        "assetsCoordinates": [[0, 0], [0.1, 0]]}]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_assets_duplicate_name(self):
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["assets"] = [
            {"name": "指挥中心", "importance": 1.0,
             "assetsCoordinates": [[-0.05, -0.05], [0.05, -0.05], [0.05, 0.05]]},
            {"name": "指挥中心", "importance": 0.5,
             "assetsCoordinates": [[0.1, 0.1], [0.2, 0.1], [0.15, 0.2]]},
        ]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_VALUE"

    def test_border_empty_accepted(self):
        """border=[] 放行（「指控端未提供基线」语义）：无基线距离/平行判定
        自然降级（borderDistMean=None、borderParallel=False），E6 恒全 Θ
        不误触发穿越证据（T-17 直插要地 closing=True，恰是误触发高危场景）。"""
        body = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["border"] = []
        body["scenario"] = s
        r = _post("assess_intent", body)
        assert r.status_code == 200
        out = r.json()
        assert out["uuid"] == "T-17"
        fs = out["featuresSummary"]
        assert fs["borderDistMean"] is None
        assert fs["borderParallel"] is False
        assert out["intent"]["evidence"]["E6边境平行"] == [
            {"mass": 1.0, "propositions": []}
        ]

    def test_border_single_point_rejected(self):
        """border 单点仍拒绝——1 点无法构成折线（非空折线 ≥2 点语义保留）。"""
        bad = _target_body(T17)
        s = dict(SCENARIO_DICT)
        s["border"] = [[0.0, -30.0 / KY]]
        bad["scenario"] = s
        r = _post("assess_intent", bad)
        assert r.status_code == 400
        body = r.json()
        assert body["error"]["code"] == "INVALID_VALUE"
        assert "至少 2 个点" in body["error"]["message"]

    def test_defaults_rcs_and_scenario(self):
        """rcs 缺省 1.0、scenario.name/enemySide/borderLabel 缺省；响应主键 uuid（name 已删）。"""
        body = {
            "target": {
                "uuid": "T99", "type": "boat", "iff": "unknown",
                "track": _track([(0, -40.0, -35.0, 0, 6.0), (60, -39.0, -35.0, 0, 6.0)]),
            },
            "scenario": {
                "border": [[-0.3, -0.3], [0.3, -0.3]],
                "assets": [{"name": "哨所", "importance": 0.8,
                            "assetsCoordinates": [[-0.05, 0.0], [0.05, 0.0], [0.0, 0.05]]}],
            },
        }
        r = _post("assess_intent", body)
        assert r.status_code == 200
        out = r.json()
        assert out["uuid"] == "T99"
        assert "name" not in out  # name 已删（V1.0）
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

    def test_knowledge_dir_broken_500(self, tmp_path):
        (tmp_path / "units.json").write_text("not json", encoding="utf-8")
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledgeDir": str(tmp_path),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 500
        assert r.json()["error"]["code"] == "INTERNAL_ERROR"

    def test_knowledge_dir_missing_500(self, tmp_path):
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledgeDir": str(tmp_path / "no_such_dir"),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 500
        assert r.json()["error"]["code"] == "INTERNAL_ERROR"

    def test_fallback_value_structure_invalid(self):
        """回灌值结构非法 → 400。"""
        body = {
            "target": T17.model_dump(),
            "scenario": SCENARIO_DICT,
            "intentResult": {"primaryIntent": "confrontation"},  # 缺大量必填键
        }
        r = _post("evaluate_threat", body)
        assert r.status_code == 400
        assert r.json()["error"]["code"] in ("INVALID_VALUE", "MISSING_FIELD")


# ==============================================================================
# 三、分层精度（一般浮点 ≤4 位 / position 3 位 / 距离类 1 位）
# ==============================================================================


class TestPrecision:
    def test_features_summary_precision(self):
        r = _post("assess_intent", _target_body(T17))
        assert r.status_code == 200
        fs = r.json()["featuresSummary"]
        for v in fs["position"]:
            assert round(v, 3) == v  # 经纬度 3 位
        pa = fs["primaryAsset"]
        for k in ("range", "cpa"):
            assert round(pa[k], 1) == pa[k]  # 距离 m 1 位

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
        """V1.0 基线：hostile boat 直插 → 对抗/接近/可疑域（E1 两值表）。"""
        r = _post("assess_intent", _target_body(T17))
        primary = r.json()["intent"]["primaryIntent"]
        assert primary in ("confrontation", "approach", "suspicious")

    def test_ambiguous_label(self):
        """ambiguous=true 时 primaryLabel 恒「意图待定」。"""
        for t in ALL_TARGETS:
            intent, _ = fuse_intent(t, SCENE)
            if intent.ambiguous:
                assert intent.primaryLabel == "意图待定"
            else:
                assert intent.primaryLabel != "意图待定"

    def test_far_boat_low_aggression(self):
        """V1.0 基线：远域 unknown boat 平行过境 → 低攻击性意图或待定。"""
        r = _post("assess_intent", _target_body(T05))
        intent = r.json()["intent"]
        attackish = {"confrontation", "approach", "suspicious"}
        assert intent["primaryIntent"] not in attackish or intent["ambiguous"]

    def test_e1_two_value_table(self):
        """E1 两值表（type × iff）：friendly boat → normal_transit 主导。"""
        friendly_boat = TargetSchema.model_validate({
            "uuid": "FB-1", "type": "boat", "iff": "friendly",
            "track": _track([(0, -5.0, 0.0, 0, 5.0), (60, -4.0, 0.0, 0, 5.0)]),
        })
        intent, _ = fuse_intent(friendly_boat, SCENE)
        top2 = sorted(intent.betp.items(), key=lambda kv: kv[1], reverse=True)[:2]
        assert "normal_transit" in {k for k, _ in top2}


# ==============================================================================
# 五、威胁算子（AHP + 模糊综合评判）
# ==============================================================================


class TestThreat:
    def test_ahp_weights_sum_and_cr(self):
        assert math.isclose(sum(AHP_WEIGHTS), 1.0, abs_tol=1e-6)
        assert AHP_CR < 0.1

    def test_threat_index_in_range_and_levels(self):
        for t in ALL_TARGETS:
            threat, _, _ = evaluate_threat_core(t, SCENE)
            assert 0.0 <= threat.threatIndex <= 1.0
            assert level_of(threat.threatIndex).value == threat.threatLevel.value

    def test_criteria_chinese_keys(self):
        threat, _, _ = evaluate_threat_core(T17, SCENE)
        assert set(threat.criteria.model_dump().keys()) == {"目标能力", "意图威胁", "时空紧迫", "要地价值"}

    def test_c1_two_value_prior(self):
        """C1 两值基线：uav 0.60 / boat 0.50（rcs 无修正档）。"""
        from app.operators.threat import _c1_capability
        base_boat = _c1_capability(T17, {"rcs": 0.5})
        uav_like = TargetSchema.model_validate({
            "uuid": "U1", "type": "uav", "iff": "unknown",
            "track": _track([(0, 0.0, 5.0, 500, 10.0), (30, 0.0, 4.0, 500, 10.0)]),
        })
        assert math.isclose(base_boat, 0.50, abs_tol=1e-6)
        assert math.isclose(_c1_capability(uav_like, {"rcs": 1.0}), 0.60, abs_tol=1e-6)

    def test_fuzzy_evaluate_monotonic(self):
        """模糊评判单调性：分数整体越高指数越高。"""
        low = fuzzy_evaluate((0.1, 0.1, 0.1, 0.1))
        high = fuzzy_evaluate((0.9, 0.9, 0.9, 0.9))
        assert low < 0.32 and high >= 0.75

    def test_hostile_boat_high_threat(self):
        """V1.0 基线：T-17 直插指挥中心 hostile → severe（0.8696），首要要地=指挥中心。"""
        threat, _, _ = evaluate_threat_core(T17, SCENE)
        assert threat.threatIndex >= 0.75
        assert threat.primaryAsset == "指挥中心"

    def test_friendly_boat_low(self):
        """V1.0 基线：friendly boat 远离 → low。"""
        threat, _, _ = evaluate_threat_core(T03, SCENE)
        assert threat.threatLevel.value == "low"

    def test_stealth_rcs_boost(self):
        """rcs<0.1 强隐身 → C1 加成（0.50 → 0.65）。"""
        from app.operators.threat import _c1_capability
        stealth = _c1_capability(T04, {"rcs": 0.08})
        assert math.isclose(stealth, 0.65, abs_tol=1e-6)


# ==============================================================================
# 六、态势算子（聚合/主攻方向/告警）
# ==============================================================================


def _row(index: float) -> dict:
    return {"threat": SimpleNamespace(threatIndex=index)}


class TestSituation:
    def _run(self, targets, **kw):
        body = {"targets": [t.model_dump() for t in targets], "scenario": SCENARIO_DICT}
        body.update(kw)
        return _post("assess_situation", body).json()

    def test_global_level_counting_rule_unit(self):
        """计数规则单元：≥0.75 或 ≥0.55×2 → severe；≥0.55 → high；≥0.32 → moderate。"""
        assert global_level_of([_row(0.80)])[0] == "severe"
        assert global_level_of([_row(0.60), _row(0.56)])[0] == "severe"
        assert global_level_of([_row(0.60)])[0] == "high"
        assert global_level_of([_row(0.40)])[0] == "moderate"
        assert global_level_of([_row(0.10), _row(0.20)])[0] == "low"

    def test_global_level_integration(self):
        """V1.0 基线：T-17(0.870)/T-04(0.756) 双 severe → 全局 severe。"""
        out = self._run(ALL_TARGETS)
        assert out["globalThreatLevel"] == "severe"

    def test_single_friendly_target_global(self):
        out = self._run([T03])
        assert out["globalThreatLevel"] == "low"

    def test_main_attack_single_direction(self):
        """T-17（正南向心）单高危目标 → 单方向 + 一致性系数。"""
        out = self._run([T17])
        assert "方向一致性" in out["mainAttackText"]
        assert out["mainAttackBearing"] is not None

    def test_main_attack_none(self):
        out = self._run([T03])
        assert out["mainAttackText"] == "无显著威胁方向"
        assert out["mainAttackBearing"] is None

    def test_main_attack_multi_direction(self):
        """南侧 T-17/T-04 + 东北向 T-02 → 离散分簇或单方向（结构非空即可）。"""
        out = self._run([T17, T04, T02])
        assert isinstance(out["mainAttackText"], str) and out["mainAttackText"]

    def test_priority_order_sorted(self):
        out = self._run(ALL_TARGETS)
        sums = {s["uuid"]: s["threat"]["threatIndex"] for s in out["targetSummaries"]}
        order = out["priorityOrder"]
        assert set(order) == set(sums)
        for a, b in zip(order, order[1:]):
            assert sums[a] >= sums[b]

    def test_alert_templates(self):
        out = self._run(ALL_TARGETS)
        joined = "\n".join(out["alerts"])
        # 分级告警文案模板（红/橙/黄）
        assert "威胁指数" in joined and "研判意图" in joined
        # 海域事件（T-17 hostile boat 入核心禁区）
        assert "海域事件" in joined
        # 持续监视（T-05 沿基线平行）
        assert "持续监视" in joined

    def test_target_summaries_carry_type_label(self):
        out = self._run(ALL_TARGETS)
        labels = {s["uuid"]: s["typeLabel"] for s in out["targetSummaries"]}
        assert labels["T-17"] == "船"
        assert labels["T-02"] == "无人机"

    def test_asset_threats_camel(self):
        out = self._run(ALL_TARGETS)
        assert out["assetThreats"]  # 指挥中心 → 非 None 指数
        assert set(out["assetThreats"]) <= {"指挥中心"}


# ==============================================================================
# 七、方案算子（分层预算/时序/资源）
# ==============================================================================


class TestPlan:
    def _run(self, targets=ALL_TARGETS, **kw):
        return generate_plan(
            targets, SCENE, KNOWLEDGE,
            kw.get("intent_results"), kw.get("threat_results"),
        )

    def _task(self, out, uuid: str) -> PlanTask:
        return next(t for t in out.tasks if uuid in t.targetUuids)

    def test_tasks_cover_all_targets(self):
        """tasks 逐目标一份：uuid 集合与输入全等，taskType 四枚举且 label 恒映射。"""
        out = self._run()
        assert len(out.tasks) == len(ALL_TARGETS)
        assert {t.targetUuids[0] for t in out.tasks} == {t.uuid for t in ALL_TARGETS}
        for task in out.tasks:
            assert task.taskType in TASK_TYPES
            assert task.taskTypeLabel == TASK_TYPE_LABELS[task.taskType]
            assert task.planText

    def test_task_type_labels_literal(self):
        """taskType/标签映射按接口文档字面（soft kill 带空格）。"""
        assert TASK_TYPES == ("monitor", "soft kill", "intercept", "none")
        assert TASK_TYPE_LABELS == {
            "monitor": "监视", "soft kill": "软杀伤", "intercept": "拦截", "none": "无",
        }

    def test_friendly_none_task(self):
        """友方目标 → none：planText 写明原因、equipments 空。"""
        out = self._run()
        task = self._task(out, "T-03")
        assert task.taskType == "none"
        assert "我方目标" in task.planText
        assert task.equipments == []

    def test_hostile_intercept_with_equipments(self):
        """T-06 远处逼近（存在发射窗口）→ intercept：装备 equipmentTypeCode=uid
        原样、名称/域与知识库一致、planText 含策略与梯次拦截。"""
        out = self._run([T06])
        task = out.tasks[0]
        assert task.taskType == "intercept"
        assert task.equipments
        for e in task.equipments:
            unit = next(u for u in KNOWLEDGE.units if u.uid == e.equipmentTypeCode)
            assert e.equipmentType == unit.name
            assert e.domain == unit.domain
            assert e.quantity >= 1
        assert "策略：" in task.planText and "梯次拦截" in task.planText

    def test_hard_fail_degrades_to_soft_kill(self):
        """T-17 已突入硬杀伤包线（发射窗口丧失）→ 降级 soft kill：
        软杀伤装备保留，planText 附硬拦截受限说明。"""
        out = self._run([T17])
        task = out.tasks[0]
        assert task.taskType == "soft kill"
        assert task.equipments
        assert "说明" in task.planText

    def test_low_threat_monitor_or_none(self):
        """过路商船（低威胁沿基线平行）不占处置资源：monitor/none 二态。"""
        out = self._run([T05])
        task = out.tasks[0]
        assert task.taskType in ("monitor", "none")
        assert task.equipments == []

    def test_ammo_ledger_shared(self):
        """跨目标共享弹药账本：同 uid 装备总量不超 magazine（-1 不限）。"""
        out = self._run()
        spent: dict[str, int] = {}
        for task in out.tasks:
            for e in task.equipments:
                spent[e.equipmentTypeCode] = spent.get(e.equipmentTypeCode, 0) + e.quantity
        magazine = {u.uid: u.magazine for u in KNOWLEDGE.units}
        for uid, n in spent.items():
            if magazine[uid] != -1:
                assert n <= magazine[uid]

    def test_layer_budget_values(self):
        """层数预算纯函数：威胁定上限 + 打击力修正（+1 封顶 3 / 弱火力封顶 1）。"""
        hi = THREAT_THRESHOLDS[2] + 0.01
        mid = THREAT_THRESHOLDS[1] + 0.01
        assert _layer_budget(hi, 0.5) == 3
        assert _layer_budget(mid, 0.5) == 2
        assert _layer_budget(THREAT_THRESHOLDS[0], 0.5) == 1
        assert _layer_budget(mid, 0.9) == 3
        assert _layer_budget(hi, 0.9) == 3
        assert _layer_budget(hi, 0.3) == 1

    def test_aggregate_equipments_counts(self):
        """同单元多层计多次：软杀伤 + 两层硬拦截同用一单元 → quantity 累计。"""
        cg = next(u for u in KNOWLEDGE.units if u.uid == "UNIT-CG-01")
        ew = next(u for u in KNOWLEDGE.units if u.uid == "UNIT-EW-01")
        soft = _Engage(unit=ew, cap_label="电子压制", pk=0.35,
                       layer=0, launch=10.0, intercept=10.0)
        layers = [
            _Engage(unit=cg, cap_label="航线封堵拦截", pk=0.70,
                    layer=2, launch=60.0, intercept=120.0),
            _Engage(unit=cg, cap_label="登临检查", pk=0.90,
                    layer=3, launch=180.0, intercept=300.0),
        ]
        equips = _aggregate_equipments(soft, layers)
        by_code = {e.equipmentTypeCode: e for e in equips}
        assert len(equips) == 2
        assert by_code["UNIT-CG-01"].quantity == 2
        assert by_code["UNIT-EW-01"].quantity == 1
        assert by_code["UNIT-CG-01"].equipmentType == cg.name
        assert by_code["UNIT-CG-01"].domain == "surface"

    def test_render_task_text_sections(self):
        """任务级 planText：首行态势摘要 + 策略；intercept 含软杀伤/梯次/累计；
        monitor 含监视说明；none 写明原因。"""
        threat = SimpleNamespace(threatIndex=0.72, levelLabel="高")
        feat = {"primary_asset": {"tcpa_s": 420.0}}
        soft = _Engage(unit=KNOWLEDGE.units[2], cap_label="电子压制", pk=0.35,
                       layer=0, launch=10.0, intercept=10.0)
        layers = [_Engage(unit=KNOWLEDGE.units[0], cap_label="航线封堵拦截", pk=0.70,
                          layer=2, launch=60.0, intercept=120.0)]
        text = _render_task_text("T-17", "对抗活动", threat, feat, "软硬梯次",
                                 "intercept", soft, layers, "")
        assert text.startswith("T-17（对抗活动｜威胁高 0.72｜TCPA 420s）")
        assert "策略：软硬梯次" in text
        assert "软杀伤：电子干扰分队 电子压制 @T+10s（Pk 0.35）" in text
        assert "梯次拦截：第2层·中程" in text
        assert "累计抗击成功率" in text

        monitor_text = _render_task_text("T-05", "正常通行", threat, feat, "仅监视",
                                         "monitor", None, [], "")
        assert "仅保持跟踪监视" in monitor_text

        none_text = _render_task_text("T-03", "我方", threat, feat, "备注",
                                      "none", None, [], _SKIP_FRIENDLY)
        assert "无（我方目标，不列入处置）" in none_text

    def test_snake_degrades_pk(self):
        """蛇形机动命中 featureRules → 航线封堵拦截 pk 衰减（0.70×0.7=0.49）；
        隐身（rcs<0.1）另衰减 0.8。集成路径 maneuver 分类近段敏感，故直接锁
        effective_pk 纯函数数值。"""
        from app.operators.plan import effective_pk
        snake_ctx = {"domain": "surface", "altitude_km": 0.0, "maneuver": "snake",
                     "speed_kmh": 100.0, "rcs": 1.0}
        assert math.isclose(
            effective_pk("航线封堵拦截", 0.70, KNOWLEDGE, snake_ctx), 0.49, abs_tol=1e-6
        )
        snake_stealth = dict(snake_ctx, rcs=0.08)
        assert math.isclose(
            effective_pk("航线封堵拦截", 0.70, KNOWLEDGE, snake_stealth),
            0.70 * 0.7 * 0.8, abs_tol=1e-6,
        )

    def test_http_tasks_contract(self):
        """HTTP 端点：输出 {"tasks":[...]} 新契约，camelCase 键齐备。"""
        body = {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
            "knowledge": KNOWLEDGE.model_dump(),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 200
        tasks = r.json()["tasks"]
        assert len(tasks) == len(ALL_TARGETS)
        for t in tasks:
            assert set(t) == {"targetUuids", "taskType", "taskTypeLabel",
                              "planText", "equipments"}
            assert t["taskType"] in TASK_TYPES
            assert t["taskTypeLabel"] == TASK_TYPE_LABELS[t["taskType"]]
            for e in t["equipments"]:
                assert set(e) == {"equipmentType", "equipmentTypeCode",
                                  "domain", "quantity"}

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
                    "featureRules": {k: v.model_dump() for k, v in KNOWLEDGE.featureRules.items()},
                    "intentPolicies": {k: v.model_dump() for k, v in KNOWLEDGE.intentPolicies.items()},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledgeDir": str(tmp_path),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 200
        tasks = r.json()["tasks"]
        assert len(tasks) == 1
        assert tasks[0]["targetUuids"] == ["T-17"]

    def test_builtin_knowledge_fallback(self):
        """knowledge/knowledgeDir 均缺 → 加载内置 operator/data/knowledge/
        （镜像 backend 真相源：类编码 UNIT-UAV/UNIT-USV 两条）。"""
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 200
        tasks = r.json()["tasks"]
        assert len(tasks) == 1
        assert tasks[0]["taskType"] in TASK_TYPES
        assert tasks[0]["planText"]
        codes = {e["equipmentTypeCode"] for e in tasks[0]["equipments"]}
        assert codes <= {"UNIT-UAV", "UNIT-USV"}

    def test_knowledge_direct_overrides_builtin(self):
        """直传 knowledge 优先于内置库（装备 uid 取直传知识库）。"""
        body = {
            "targets": [T17.model_dump()],
            "scenario": SCENARIO_DICT,
            "knowledge": KNOWLEDGE.model_dump(),
        }
        r = _post("generate_defense_plan", body)
        assert r.status_code == 200
        used_uids = {
            e["equipmentTypeCode"]
            for t in r.json()["tasks"] for e in t["equipments"]
        }
        assert used_uids <= {u.uid for u in KNOWLEDGE.units}


# ==============================================================================
# 八、链式回灌一致性（回灌 vs 全内部计算结论全等；键=uuid）
# ==============================================================================


class TestChaining:
    def test_threat_intent_backfill_consistent(self):
        a = evaluate_threat_core(T17, SCENE)  # 全内部
        intent, _ = fuse_intent(T17, SCENE)
        b = evaluate_threat_core(T17, SCENE, intent_result=intent)  # 回灌
        assert a[0].model_dump() == b[0].model_dump()

    def test_situation_backfill_consistent(self):
        rows_a, intents, threats = assess_all(ALL_TARGETS, SCENE, None, None)
        rows_b, _, _ = assess_all(ALL_TARGETS, SCENE, intents, threats)
        for ra, rb in zip(rows_a, rows_b):
            assert ra["threat"].model_dump() == rb["threat"].model_dump()
            assert ra["intent"].model_dump() == rb["intent"].model_dump()

    def test_http_backfill_consistent(self):
        """HTTP 层：situation 回灌（intentResults/threatResults 键=uuid）与全内部结论一致。"""
        full = _post("assess_situation", {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
        }).json()
        summaries = {s["uuid"]: (s["intent"], s["threat"]) for s in full["targetSummaries"]}
        backfilled = _post("assess_situation", {
            "targets": [t.model_dump() for t in ALL_TARGETS],
            "scenario": SCENARIO_DICT,
            "intentResults": {k: v[0] for k, v in summaries.items()},
            "threatResults": {k: v[1] for k, v in summaries.items()},
        }).json()
        assert full["globalThreatLevel"] == backfilled["globalThreatLevel"]
        assert full["priorityOrder"] == backfilled["priorityOrder"]
        assert full["assetThreats"] == backfilled["assetThreats"]

    def test_plan_backfill_consistent(self):
        _, intents, threats = assess_all(ALL_TARGETS, SCENE, None, None)
        a = generate_plan(ALL_TARGETS, SCENE, KNOWLEDGE, None, None)
        b = generate_plan(ALL_TARGETS, SCENE, KNOWLEDGE, intents, threats)
        assert [t.model_dump() for t in a.tasks] == [t.model_dump() for t in b.tasks]


# ==============================================================================
# 九、几何与投影（经纬度往返 / 多边形 ray-casting / CPA·TCPA / 十六方位）
# ==============================================================================


class TestGeometry:
    def test_bearing_text_format(self):
        assert bearing_text(2.0) == "北(2°)"
        assert bearing_text(143.0) == "东南(143°)"
        assert bearing_text(0.0) == "北(0°)"

    def test_projection_roundtrip(self):
        """经纬度 → km 投影 → 反投影 ≈ 原经纬度（equirectangular 可逆）。"""
        track_km = project_track(T17, SCENE)
        for p, raw in zip(track_km, T17.track):
            lon, lat = to_lonlat(SCENE, p.x, p.y)
            assert abs(lon - raw.longitude) < 1e-4
            assert abs(lat - raw.latitude) < 1e-4
            assert math.isclose(p.alt * 1000.0, raw.altitude, abs_tol=1e-6)
            assert math.isclose(p.speed * 1000.0, raw.speed, abs_tol=1e-6)

    def test_origin_is_assets_centroid(self):
        """投影原点 = assets 顶点质心（指挥中心对称多边形 → 质心 (0,0)）。"""
        assert abs(SCENE.lon0) < 1e-9 and abs(SCENE.lat0) < 1e-9
        assert math.isclose(SCENE.assets[0].x, 0.0, abs_tol=1e-6)
        assert math.isclose(SCENE.assets[0].y, 0.0, abs_tol=1e-6)

    def test_point_in_poly_square(self):
        square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
        assert point_in_poly(5.0, 5.0, square)
        assert point_in_poly(0.5, 9.5, square)
        assert not point_in_poly(10.5, 5.0, square)
        assert not point_in_poly(-0.1, -0.1, square)

    def test_zone_deepest_on_overlap(self):
        """重叠取最深：核心禁区与识别区重叠区 → 核心禁区（alert 深度 3）。"""
        assert zone_label(1.0, 1.0, SCENE.zones) == "核心禁区"
        # 领海与预警区重叠（y ∈ [-30,-24] 且 |x|<40）→ 领海（深度 3 > 预警区 1）
        assert zone_label(5.0, -27.0, SCENE.zones) == "领海"

    def test_far_zone_label(self):
        assert zone_label(0.0, 60.0, SCENE.zones) == "远域（预警区外）"

    def test_features_bearing_from_center(self):
        r = _post("assess_intent", _target_body(T17))
        fs = r.json()["featuresSummary"]
        assert fs["bearingFromCenter"].startswith("南")

    def test_features_summary_si_units(self):
        """出口单位 m / m/s：T-02 高度 1200m、速度 ≈5.6m/s。"""
        r = _post("assess_intent", _target_body(T02))
        fs = r.json()["featuresSummary"]
        assert math.isclose(fs["altitude"], 1200.0, rel_tol=1e-3)
        assert math.isclose(fs["speed"], 5.6, rel_tol=1e-2)
        assert -180.0 <= fs["position"][0] <= 180.0
        assert -90.0 <= fs["position"][1] <= 90.0

    def test_tcpa_closing_semantics(self):
        """逼近目标 tcpa>0、closing=True；远离目标 closing=False。"""
        feat_in = extract_features(T17, SCENE)
        assert feat_in["primary_asset"]["closing"] is True
        assert feat_in["primary_asset"]["tcpa_s"] > 0
        feat_out = extract_features(T03, SCENE)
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
        feat = extract_features(T17, SCENE)
        assert feat["maneuver"] in ManeuverEnum
        assert feat["maneuver_label"]  # 分域中文标签非空

    def test_border_parallel_detection(self):
        """T-05 沿基线平行 → border_parallel=True、borderDistMean 可得。"""
        feat = extract_features(T05, SCENE)
        assert feat["border_parallel"] is True
        assert feat["border_dist_mean_km"] is not None
