"""海防想定与防御知识库常量（backend 单一真相源，operator 纯无状态）。

坐标系：以指挥所 (lon 121.62, lat 31.20) 为原点的局部笛卡尔平面，
x 向东、y 向北，单位 km；速度 m/s。经纬度仅前端展示层使用，
operator 侧一律消费 x/y。前端模拟器的 x/y 换算基准（ORIGIN_LON/LAT）
须与本模块保持一致。
"""
from __future__ import annotations

import copy

# 指挥所原点经纬度（模拟器 x/y 换算基准）
ORIGIN_LON = 121.62
ORIGIN_LAT = 31.20

# ---- 海防想定（operator Scenario 契约）----

DEFAULT_SCENARIO: dict = {
    "center": [0.0, 0.0],
    "name": "东海指挥区海防想定",
    "border_label": "领海基线",
    "enemy_side": "east",
    "assets": [
        {"name": "指挥中心", "x": 0.0, "y": 0.0, "importance": 1.0, "alert_radius": 12.0},
        {"name": "海底光缆禁锚区", "x": -6.0, "y": 9.0, "importance": 0.8, "alert_radius": 8.0},
        {"name": "港口", "x": 8.0, "y": -6.0, "importance": 0.6, "alert_radius": 8.0},
    ],
    "border": [
        [-20.0, -10.0], [-8.0, -7.0], [0.0, -6.0], [8.0, -7.0], [20.0, -10.0],
    ],
    "zones": [
        {"name": "核心禁区", "center": [0.0, 0.0], "radius": 10.0},
        {"name": "外围警戒带", "baseline": [[-22.0, 6.0], [22.0, 6.0]], "band_width": 5.0},
    ],
}

# ---- 防御知识图谱（operator DefenseKnowledge 契约）----

DEFAULT_DEFENSE_KNOWLEDGE: dict = {
    "units": [
        {"uid": "UNIT-CG-3102", "name": "海巡3102执法艇", "kind": "执法艇",
         "asset": "港口", "max_speed": 18.0, "magazine": 2},
        {"uid": "UNIT-CG-3108", "name": "海巡3108执法艇", "kind": "执法艇",
         "asset": "港口", "max_speed": 18.0, "magazine": 2},
        {"uid": "UNIT-UAV-01", "name": "侦察无人机分队", "kind": "无人机",
         "asset": "指挥中心", "max_speed": 30.0, "magazine": 6},
        {"uid": "UNIT-EW-01", "name": "电子干扰分队", "kind": "电子对抗",
         "asset": "指挥中心", "magazine": 4},
        {"uid": "UNIT-HQ9", "name": "红旗-9防空连", "kind": "防空单元",
         "asset": "指挥中心", "magazine": 8},
    ],
    "capabilities": [
        {"unit_uid": "UNIT-CG-3102", "capability_name": "VHF安全通告",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship"],
         "pk": 0.5, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-CG-3108", "capability_name": "舰艇抵近查证",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship"],
         "pk": 0.75, "soft": True, "layer": "middle"},
        {"unit_uid": "UNIT-UAV-01", "capability_name": "光电侦察取证",
         "engages": ["fishing", "cargo", "tanker", "patrol", "missile_boat", "warship",
                     "uav", "fighter", "aircraft", "missile", "submarine", "unknown"],
         "pk": 0.7, "soft": True, "layer": "outer"},
        {"unit_uid": "UNIT-EW-01", "capability_name": "电子干扰压制",
         "engages": ["uav", "fighter", "aircraft", "missile"],
         "pk": 0.65, "soft": True, "layer": "outer"},
        {"unit_uid": "UNIT-HQ9", "capability_name": "中程防空拦截",
         "engages": ["uav", "fighter", "aircraft", "missile"],
         "pk": 0.9, "soft": False, "layer": "outer"},
        {"unit_uid": "UNIT-HQ9", "capability_name": "近程防空拦截",
         "engages": ["uav", "fighter", "aircraft", "missile", "missile_boat"],
         "pk": 0.8, "soft": False, "layer": "middle"},
    ],
    "feature_rules": [
        {"condition": "rcs < 0.1", "degrade_factor": 0.8,
         "affected_capability": "中程防空拦截"},
        {"condition": "rcs < 0.1", "degrade_factor": 0.85,
         "affected_capability": "近程防空拦截"},
        {"condition": "wave_height > 1.5", "degrade_factor": 0.85,
         "affected_capability": "舰艇抵近查证"},
    ],
    "intent_policies": [
        {"intent_type": "benign", "policy_description": "保持例行跟踪监视，不做处置",
         "allowed_max_force": "跟踪监视"},
        {"intent_type": "recon", "policy_description": "先软杀伤警告驱离，视情升级查证",
         "allowed_max_force": "警告驱离"},
        {"intent_type": "feint", "policy_description": "保持戒备，预留拦截窗口不轻易开火",
         "allowed_max_force": "火力锁定"},
        {"intent_type": "attack", "policy_description": "全梯次拦截处置，软硬杀伤协同",
         "allowed_max_force": "硬杀伤"},
    ],
}


def to_operator_scenario() -> dict:
    """想定深拷贝（防调用方污染常量）。"""
    return copy.deepcopy(DEFAULT_SCENARIO)


def to_operator_knowledge() -> dict:
    """知识库深拷贝（防调用方污染常量）。"""
    return copy.deepcopy(DEFAULT_DEFENSE_KNOWLEDGE)
