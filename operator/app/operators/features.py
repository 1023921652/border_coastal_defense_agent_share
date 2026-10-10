"""航迹窗口特征提取（三算子共用的确定性基础层）。

一次 O(n) 遍历产出意图/威胁决策所需的全部特征：
- 标签特征：tags_all（全窗 union）、tag_ratio（覆盖点占比）、tags_recent（最近 k 点）
- 运动学：sog 序列统计、cog 单步最大转向（0/360 环绕归一）、急转次数、徘徊指数
- 名单：latest_flag（最新点 flag）

铁律：纯函数、无 IO、同输入同输出（确定性算子的可测试性与可复现性根基）。
距离用局部平面近似（equirectangular）：窗口尺度 <100km 时相对误差可忽略，
不引入地球模型复杂度。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.schemas import TrackPoint

# 「当前仍在」判定的最近点数（1Hz 下 ≈10s：越界/静默是否持续看最近行为）
RECENT_K = 10
# 单步转向角超过此值计一次急转（度）
SHARP_TURN_DEG = 25.0

_M_PER_DEG_LAT = 110_540.0
_M_PER_DEG_LON_EQ = 111_320.0


@dataclass
class WindowFeatures:
    n: int
    latest_flag: str
    tags_all: set[str] = field(default_factory=set)
    tag_ratio: dict[str, float] = field(default_factory=dict)
    tags_recent: set[str] = field(default_factory=set)
    sog_mean: float = 0.0
    sog_max: float = 0.0
    sog_last: float = 0.0
    max_turn_deg: float = 0.0
    sharp_turn_cnt: int = 0
    loiter_index: float = 0.0

    def has(self, tag: str) -> bool:
        return tag in self.tags_all

    def ratio(self, tag: str) -> float:
        return self.tag_ratio.get(tag, 0.0)

    def in_recent(self, tag: str) -> bool:
        return tag in self.tags_recent


def _turn_delta(cog_a: float, cog_b: float) -> float:
    """相邻两航向角差，0/360 环绕归一到 [0, 180]。"""
    d = abs(cog_b - cog_a) % 360.0
    return min(d, 360.0 - d)


def _dist_m(a: TrackPoint, b: TrackPoint) -> float:
    """局部平面近似距离（米）。"""
    mx = math.cos(math.radians((a.lat + b.lat) / 2))
    dx = (b.lon - a.lon) * _M_PER_DEG_LON_EQ * mx
    dy = (b.lat - a.lat) * _M_PER_DEG_LAT
    return math.hypot(dx, dy)


def extract_features(window: list[TrackPoint]) -> WindowFeatures:
    f = WindowFeatures(n=len(window), latest_flag=window[-1].flag)

    tag_cnt: dict[str, int] = {}
    sog_sum = 0.0
    path_len = 0.0
    for p in window:
        f.sog_max = max(f.sog_max, p.sog)
        sog_sum += p.sog
        for t in p.anomaly_tags:
            tag_cnt[t] = tag_cnt.get(t, 0) + 1
    f.tags_all = set(tag_cnt)
    f.tag_ratio = {t: c / f.n for t, c in tag_cnt.items()}
    f.sog_mean = sog_sum / f.n
    f.sog_last = window[-1].sog

    for p in window[-min(RECENT_K, f.n):]:
        f.tags_recent.update(p.anomaly_tags)

    for a, b in zip(window, window[1:]):
        turn = _turn_delta(a.cog, b.cog)
        f.max_turn_deg = max(f.max_turn_deg, turn)
        if turn >= SHARP_TURN_DEG:
            f.sharp_turn_cnt += 1
        path_len += _dist_m(a, b)

    if path_len > 0:
        f.loiter_index = max(0.0, 1.0 - _dist_m(window[0], window[-1]) / path_len)
    return f
