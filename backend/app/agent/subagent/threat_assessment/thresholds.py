"""PACT 威胁评估算法阈值（纯代码常量，非 env 运行配置——不入 app/core/config.py）。

所有阈值集中在此文件，便于后续调参（不改算法代码）。
分段阈值是从工业实践 + 军事防御常识给出的初始值，需根据实际数据校准。
"""
from __future__ import annotations

# ============ base_score ============
# Score = base_score × P × A × C × T，截断到 [0,100]
# 权重乘积理论区间 [0.0375, 16.0]，base_score = 100/16 = 6.25 让最大理论值 = 100
# 实际从 app.core.config.settings.pact_base_score 读取（默认 6.25）


# ============ P 因子：Proximity 接近度 ============
# (distance_km 阈值, 基础分)；按距离从小到大匹配，距离 >= 阈值用对应分
# 距离越近，分越高
PROXIMITY_BANDS: list[tuple[float, float]] = [
    (200.0, 0.3),  # >= 200km → 0.3
    (100.0, 0.5),  # 100-200km → 0.5
    (60.0, 0.7),   # 60-100km → 0.7
    (30.0, 1.0),   # 30-60km → 1.0
    (10.0, 1.4),   # 10-30km → 1.4
    (1.0, 1.8),    # 1-10km → 1.8
    (0.0, 2.0),    # < 1km → 2.0（已进入核心区）
]

# 防区级别修正（叠加到 P 基础分上）
ZONE_LEVEL_MOD: dict[str, float] = {
    "core": 0.3,         # 核心区：目标靠近则威胁加剧
    "warning": 0.1,      # 警戒区
    "monitoring": 0.0,   # 监控区
    "peripheral": -0.1,  # 外围区
    "far_sea": -0.2,     # 远海
}

# P 因子值域
P_MIN, P_MAX = 0.3, 2.0


# ============ A 因子：Ability 能力 ============
# 按 (domain, target_type) 查能力基础分
ABILITY_TABLE: dict[tuple[str, str], float] = {
    # 边防域
    ("border", "人员"): 0.7,
    ("border", "车辆"): 1.0,
    ("border", "无人机"): 1.5,
    ("border", "装甲"): 1.7,
    # 海防域
    ("vessel", "商船"): 0.5,
    ("vessel", "渔船"): 0.7,
    ("vessel", "海警船"): 1.2,
    ("vessel", "战斗舰"): 1.8,
    ("vessel", "潜艇"): 2.0,
    # 空防域
    ("air", "民航"): 0.5,
    ("air", "通用航空"): 0.8,
    ("air", "无人机"): 1.2,
    ("air", "战斗机"): 2.0,
    ("air", "轰炸机"): 2.0,
}

# 速度修正：超过阈值则能力基础分加成
# (domain, speed_threshold, bonus)
SPEED_MOD: list[tuple[str, float, float]] = [
    ("air", 800.0, 0.2),     # 航空 > 800 km/h
    ("vessel", 55.56, 0.2),  # 船舶 > 30 节（≈55.56 km/h）
    ("border", 90.0, 0.1),   # 车辆 > 90 km/h
]

# 未知 target_type 的 fallback（同时 WARN 日志）
ABILITY_DEFAULT = 1.0

# A 因子值域
A_MIN, A_MAX = 0.5, 2.0


# ============ C 因子：Course/Intent 意图 ============
# 航向与"目标→防区中心"方位的夹角 θ（度），θ 越小越像直冲
COURSE_BANDS: list[tuple[float, float]] = [
    (135.0, 0.5),  # 背离
    (90.0, 0.7),
    (60.0, 1.0),
    (30.0, 1.5),
    (0.0, 2.0),    # 直冲
]

# 异常行为加成（叠加到 C 基础分上）
ANOMALY_BONUS: dict[str, float] = {
    "ais_off": 0.3,       # AIS 关闭
    "speed_jump": 0.2,    # 速度突变（Δv > 30%）
    "zigzag": 0.2,        # Z 字航行
    "loiter": 0.2,        # 抵近停留
    "no_transponder": 0.3, # 应答机关闭
}

# C 因子值域
C_MIN, C_MAX = 0.5, 2.0


# ============ T 因子：Timeliness 危急度 ============
# ETA（分钟）分段：朝向防区时，距离/速度换算 ETA
TIMELINESS_BANDS: list[tuple[float, float]] = [
    (180.0, 0.5),  # >= 180min
    (60.0, 0.8),
    (30.0, 1.0),
    (15.0, 1.3),
    (5.0, 1.7),
    (0.0, 2.0),    # < 5min
]

# 静止目标（speed=0）的 fallback：按距离分段
STATIC_DISTANCE_BANDS: list[tuple[float, float]] = [
    (20.0, 0.5),  # >= 20km
    (5.0, 1.0),
    (1.0, 1.5),
    (0.0, 2.0),   # < 1km（已抵近）
]

# 背离时的 T 因子
T_AWAY = 0.5

# T 因子值域
T_MIN, T_MAX = 0.5, 2.0


# ============ 等级划分 ============
# 从 critical 到 low，命中第一个 >= 阈值的等级
# (level, threshold)
LEVEL_THRESHOLDS: list[tuple[str, float]] = [
    ("critical", 85.0),
    ("high", 60.0),
    ("medium", 30.0),
    ("low", 0.0),
]


# ============ 等级对应的处置建议 ============
LEVEL_ACTIONS: dict[str, str] = {
    "low": "监视：保持目标在监控范围内，记录轨迹。",
    "medium": "跟踪 + 报备：提升探测频率，上报至指挥所。",
    "high": "警告 + 出动准备：发出告警，命令待命单位做好准备。",
    "critical": "立即响应：启动应急响应流程，命令单位出动拦截 / 干预。",
}


def action_for_level(level: str) -> str:
    """获取等级对应的处置建议。"""
    return LEVEL_ACTIONS.get(level, "未定义")
