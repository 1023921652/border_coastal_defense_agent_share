"""海防想定与防御知识库获取层（真相源在 operator，本地常量仅降级 fallback）。

坐标系：以指挥所 (lon 121.62, lat 31.20) 为原点的局部笛卡尔平面，
x 向东、y 向北，单位 km；速度 m/s。经纬度仅前端展示层使用，
operator 侧一律消费 x/y。前端模拟器的 x/y 换算基准（ORIGIN_LON/LAT）
须与 operator app/knowledge.py 的数据保持一致。

**修改想定/知识库只改 operator 侧**（app/knowledge.py 或其数据文件）；
本模块常量已不是真相源，仅 operator 不可达时应急，防双份漂移。

获取链（afetch_scenario / afetch_knowledge）：
远端开关 → TTL 缓存（单飞锁防击穿）→ GET operator → 失败 WARN 降级
本地 deepcopy + 负缓存（短 TTL 内不再发 HTTP，防研判 30s 节拍每拍吃
connect timeout）。
"""
from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# 指挥所原点经纬度（模拟器 x/y 换算基准；与 operator knowledge.py 数据一致）
ORIGIN_LON = 121.62
ORIGIN_LAT = 31.20

# ---- 降级 fallback（与 operator app/knowledge.py 的 DEFAULT_* 同源拷贝）----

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


# ============ 拉取层（缓存 + 单飞 + 降级 + 负缓存）============


class _ScenarioCache:
    """单份数据（scenario 或 knowledge）的拉取缓存。

    状态三态：成功缓存（值 + 到期时刻）/ 负缓存（仅到期时刻，期间直接走本地）/
    空（下次调用发起 HTTP）。单飞锁保证并发未命中时只放一个 HTTP（防击穿）。
    """

    def __init__(self, label: str, fallback: dict) -> None:
        self._label = label
        self._fallback = fallback
        self._lock = asyncio.Lock()
        self._value: Optional[dict] = None
        self._ok_until: float = 0.0
        self._fail_until: float = 0.0

    async def get(self, remote_fetch) -> dict:
        """remote_fetch：无参 async 工厂（operators.afetch_scenario 等），便于测试注入。"""
        now = time.monotonic()
        if not settings.tracks_scenario_remote_enabled:
            return copy.deepcopy(self._fallback)
        if self._value is not None and now < self._ok_until:
            return copy.deepcopy(self._value)
        if now < self._fail_until:
            return copy.deepcopy(self._fallback)

        async with self._lock:  # 双检：等锁期间别的协程可能已刷新
            now = time.monotonic()
            if self._value is not None and now < self._ok_until:
                return copy.deepcopy(self._value)
            if now < self._fail_until:
                return copy.deepcopy(self._fallback)
            try:
                data = await remote_fetch()
            except Exception as e:  # noqa: BLE001 —— 降级路径：任何失败都不阻断研判链
                self._fail_until = now + settings.tracks_scenario_fail_ttl_sec
                logger.warning(
                    "[scenario] %s 拉取失败，%.0fs 内降级本地常量: %r",
                    self._label, settings.tracks_scenario_fail_ttl_sec, e,
                )
                return copy.deepcopy(self._fallback)
            self._value = copy.deepcopy(data)  # 存拷贝：返回体与缓存体互不污染
            self._ok_until = now + settings.tracks_scenario_cache_ttl_sec
            self._fail_until = 0.0
            return copy.deepcopy(self._value)


_scenario_cache = _ScenarioCache("想定", DEFAULT_SCENARIO)
_knowledge_cache = _ScenarioCache("知识库", DEFAULT_DEFENSE_KNOWLEDGE)


async def afetch_scenario() -> dict:
    """当前想定（operator 真相源；不可达时本地 fallback）。返回全新深拷贝。"""
    from app.agent.tool._shared import operators

    return await _scenario_cache.get(operators.afetch_scenario)


async def afetch_knowledge() -> dict:
    """当前防御知识库（operator 真相源；不可达时本地 fallback）。返回全新深拷贝。"""
    from app.agent.tool._shared import operators

    return await _knowledge_cache.get(operators.afetch_knowledge)
