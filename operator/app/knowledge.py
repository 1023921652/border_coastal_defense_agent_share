"""海防想定与防御知识库真相源（operator 单一真相源，HTTP GET 分发给 backend）。

坐标系：以指挥所 (lon 121.62, lat 31.20) 为原点的局部笛卡尔平面，
x 向东、y 向北，单位 km；速度 m/s。经纬度仅前端展示层使用，
operator 侧一律消费 x/y。前端模拟器的 x/y 换算基准（ORIGIN_LON/LAT，
定义在 backend tracks/scenario.py）须与本模块保持一致。

数据模式：
- 常量模式（默认）：DEFAULT_* 内嵌常量，启动零外部依赖；
- 文件模式：OPERATOR_SCENARIO_FILE / OPERATOR_KNOWLEDGE_FILE 非空时
  启动期加载 YAML/JSON 文件，pydantic 校验失败 RuntimeError 拒绝启动
  （fail-fast，防带病上线）；成功打 INFO（版本 + 路径）。

修改想定/知识库只改本模块（或数据文件）；backend 侧同名常量仅是
operator 不可达时的降级 fallback，不再是真相源——防双份漂移。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel

from app.config import settings
from app.schemas import DefenseKnowledge, Scenario

logger = logging.getLogger(__name__)

# 数据版本（人工递增；backend 日志/health 对齐观测用）
SCENARIO_VERSION = "2026.10.29-1"
KNOWLEDGE_VERSION = "2026.10.29-1"

# ---- 海防想定（Scenario 契约）----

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

# ---- 防御知识图谱（DefenseKnowledge 契约）----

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

_ModelT = TypeVar("_ModelT", bound=BaseModel)


def _load_file_as_model(path_str: str, model_cls: type[_ModelT], label: str) -> _ModelT:
    """文件模式加载：.json / .yml / .yaml 按扩展名解析 → pydantic 校验。

    任何失败（文件缺失/IO 错/格式错/校验错）一律 RuntimeError——启动期
    fail-fast，绝不带病提供旧常量静默顶替（那会让运维误以为新配置已生效）。
    """
    path = Path(path_str)
    if not path.is_file():
        raise RuntimeError(f"{label} 数据文件不存在: {path.resolve()}")
    try:
        text = path.read_text(encoding="utf-8")
        raw: Any = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 —— 解析错误统一转启动失败
        raise RuntimeError(f"{label} 数据文件解析失败 ({path}): {e}") from e
    try:
        model = model_cls.model_validate(raw)
    except Exception as e:  # noqa: BLE001 —— pydantic 校验错误细节原样透出便于排障
        raise RuntimeError(f"{label} 数据文件校验失败 ({path}): {e}") from e
    logger.info("%s 数据文件加载成功: %s", label, path)
    return model


# ============ 模块加载即定稿（fail-fast：坏数据在 import 期爆，不带病上线）============

if settings.scenario_file:
    _scenario: Scenario = _load_file_as_model(settings.scenario_file, Scenario, "想定")
else:
    _scenario = Scenario.model_validate(DEFAULT_SCENARIO)

if settings.knowledge_file:
    _knowledge: DefenseKnowledge = _load_file_as_model(
        settings.knowledge_file, DefenseKnowledge, "知识库"
    )
else:
    _knowledge = DefenseKnowledge.model_validate(DEFAULT_DEFENSE_KNOWLEDGE)


def get_scenario() -> Scenario:
    """当前生效想定（pydantic 实例）。端点层 model_dump 出新对象分发。"""
    return _scenario


def get_knowledge() -> DefenseKnowledge:
    """当前生效知识库（pydantic 实例）。"""
    return _knowledge
