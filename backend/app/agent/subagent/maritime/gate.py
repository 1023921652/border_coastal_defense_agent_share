"""推送门禁（Differential Gate）——「算要每秒算，推要择机推」的核心。

位置：意图/威胁算子输出之后、装配之前。每秒全量解算的结果在这里判定
「要不要打扰人」，过滤掉 90% 无信息增量的平庸数据。

**对比基准语义（关键设计）**：突变判定一律对比「上次推送时的快照（baseline）」，
不是上一帧。若每帧更新缓存，意图/等级在第二帧就「相同」，持久性与降级稳定
判定永远不会达成。skip 轮不更新基线；推送轮（P0/P1/P2）整体快照。

五大触发条件（plan 第七节）：
① 等级跳变（施密特迟滞：升严 75 / 降宽 60 且降级须稳定 5s，对比基准）
② 意图突变（对比基准意图 + 5 窗 3 中持久性，单帧噪声不触发；置信度门 0.7）
③ 空间红线（geo_violation=越核心禁区 P0 / cpa_alarm=会遇告警 P1，标签上升沿：
   标签由上游确定性计算（剧本/装备）非 LLM 噪声，相对基准新增即事件，
   持续越界不重复报——推送后基线已含该标签）
④ 运动突变（speed_surge / sharp_turn / track_resumed，上升沿 → P1）
⑤ 黑白名单定性突变（→black P0；black→其他 P1）

防抖三件套：
- 迟滞：升级需 score≥75，降级需 score<60（中间带 60~74 不动作）
- 持久性：意图类事件需最近 5 次判定中 ≥3 次一致（LLM 输出有抖动）
- 置信度门：意图结论 confidence<0.7 不触发事件（防 LLM 犹豫），仅记账

汇总决策：any P0 → 立即推；any P1 且距上次推送 ≥ situation_p1_min_interval_sec → 推；
距上次推送 ≥ situation_p2_heartbeat_sec → P2 静默推；否则 skip（静默丢弃）。

重启语义：模块级缓存重启丢失，首轮强制降级为 P2 静默刷（防重启警报风暴）；
30s 心跳兜底，不做 Redis 持久化（已评估可接受）。

阈值归属铁律：算法阈值（75/60/5s/5 中 3/0.7）是本文件业务常量；
运行参数（P1 限频 / P2 心跳）在 config.py Settings（演示可调）。
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# ============ 算法阈值（业务常量，不进 Settings） ============
ESCALATE_SCORE = 75      # 升级判定线（施密特迟滞上沿）
DEESCALATE_SCORE = 60    # 降级判定线（迟滞下沿，中间带不动作）
DOWNGRADE_STABLE_SEC = 5.0   # 降级须在窗口内稳定维持的时长
PERSIST_WINDOW = 5       # 持久性判定窗（最近 N 次判定）
PERSIST_MIN = 3          # 窗内最少一致次数
CONFIDENCE_GATE = 0.7    # 置信度门：低于此值的意图结论不产生事件

_LEVEL_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# 高危意图（意图突变命中时按此分 P0/P1）
_HIGH_RISK_INTENTS = {"抵近敏感目标", "逃逸对抗", "关AIS静默", "群组协同"}
# 红线标签（    空间    红线条件）
_ZONE_RED_TAGS = {"geo_violation"}      # 核心禁区越界 → P0
_ZONE_WARN_TAGS = {"cpa_alarm"}         # 会遇告警 → P1   后期可以作为警戒区
# 运动突变标签（条件④）
_MOTION_TAGS = {"speed_surge", "sharp_turn", "track_resumed"}


@dataclass
class TargetSnapshot:
    """单目标本轮研判快照（gate 输入矩阵元素）。"""

    target_id: str
    flag: str = "unknown"
    intent: str = "未知"
    confidence: float = 0.0
    threat_score: int = 0
    threat_level: str = "low"
    anomaly_tags: list[str] = field(default_factory=list)
    status: str = "ok"   # ok / failed（算子降级）


@dataclass
class GateDecision:
    passed: bool
    priority: str = ""       # P0 / P1 / P2（skip 为空）
    reason: str = ""


class _GateState:
    """模块级门禁缓存（进程生命周期；重启丢失由首轮 P2 规则兜底）。"""

    def __init__(self) -> None:
        # - 突变判定的对比基准：等级跳变①、意图突变②、标签上升沿③④、名单突变⑤全部与它比较
        #   - 关键语义（docstring L6-8）：对比的是「上次推送时的快照」而非上一帧——skip 轮不更新它，只有推送轮（P0/P1/P2）经
        #   _snapshot_baseline（L120）整体快照。若每帧都更新，意图/等级第二帧就「相同」，持久性和降级稳定判定永远无法达成
        #   - failed 目标冻结旧基线（降级期结论不可信，恢复后与降级前对比）
        self.baseline: dict[str, dict] = {}        # 上次推送时快照 {tid: {level, score, intent, confidence, flag, tags}}
        self.last_push_ts: float = 0.0
        self.intent_history: dict[str, deque] = {}  # {tid: deque(最近 PERSIST_WINDOW 次意图)}——逐帧记录（skip 轮也记）
        self.downgrade_since: dict[str, float] = {}  # {tid: 降级条件首次满足时刻}
        self.first_round: bool = True

    def reset(self) -> None:
        """测试用：清空全部状态（含 first_round）。"""
        self.__init__()  # type: ignore[misc]


_gate = _GateState()


def reset_gate_state() -> None:
    """测试钩子：重置门禁缓存（首轮 P2 规则恢复）。"""
    _gate.reset()


def _persist_ok(history: deque, value: str) -> bool:
    """持久性检验：最近 PERSIST_WINDOW 次中 value 出现 ≥ PERSIST_MIN 次。"""
    # 返回该值在list中出现的次数
    return list(history).count(value) >= PERSIST_MIN


def _record_intent(tid: str, intent: str) -> deque:
    # 有值返回现有的
    dq = _gate.intent_history.setdefault(tid, deque(maxlen=PERSIST_WINDOW))
    dq.append(intent)
    return dq


def _snapshot_baseline(matrix: dict[str, TargetSnapshot]) -> None:
    """推送时快照基线（突变判定的对比基准）。

    - failed 目标冻结旧基线：降级期结论不可信，恢复后与降级前对比（真实突变仍可检出）
    - 整体替换，顺带淘汰已离窗目标
    """
    new: dict[str, dict] = {}
    for tid, s in matrix.items():
        if s.status == "ok":
            new[tid] = {
                "threat_level": s.threat_level,
                "threat_score": s.threat_score,
                "intent": s.intent,
                "confidence": s.confidence,
                "flag": s.flag,
                "tags": frozenset(s.anomaly_tags),
            }
        elif tid in _gate.baseline:
            new[tid] = _gate.baseline[tid]
    _gate.baseline = new

# _target_events 是单目标判定核心，规则可归纳为「两道守卫 → 首见特例 → 五大条件」，外加逐帧记账。
def _target_events(cur: TargetSnapshot, prev: Optional[dict]) -> list[tuple[str, str]]:
    """单目标五条件判定 → [(priority, reason), ...]。prev 是基线（上次推送快照）。"""
    events: list[tuple[str, str]] = []
    tid = cur.target_id

    # 算子降级目标不参与判定（结论不可信），基线在快照时冻结
    if cur.status != "ok":
        return events

    cur_rank = _LEVEL_RANK.get(cur.threat_level, 0)
    cur_tags = set(cur.anomaly_tags)

    # 意图持久性逐帧记账（skip 轮也记，保证 5 窗语义）
    intent_hist = _record_intent(tid, cur.intent)
    # 目标首次出现
    if prev is None:
        # 首见目标：无基线不作突变判定，红线标签例外——越界就是事件
        # 此处需要加上首见目标是黑目标的处理逻辑
        red = cur_tags & _ZONE_RED_TAGS
        warn = cur_tags & _ZONE_WARN_TAGS
        if red:
            events.append(("P0", f"{tid} 越核心禁区（{','.join(sorted(red))}，首见）"))
        elif warn:
            events.append(("P1", f"{tid} 会遇告警（{','.join(sorted(warn))}，首见）"))
        return events

    prev_rank = _LEVEL_RANK.get(prev.get("threat_level", "low"), 0)
    prev_tags: frozenset = prev.get("tags") or frozenset()
    # 集合的差集运算，表示：在 cur_tags 中，但不在 prev_tags 中的元素。
    new_tags = cur_tags - prev_tags    # 标签上升沿（相对基线新增）

    # ① 等级跳变（施密特迟滞，对比基线）
    if cur.threat_score >= ESCALATE_SCORE and cur_rank > prev_rank:
        events.append((
            "P0",
            f"{tid} 威胁升级 {prev.get('threat_level')}→{cur.threat_level}"
            f"（score {prev.get('threat_score')}→{cur.threat_score}）",
        ))
        _gate.downgrade_since.pop(tid, None)
    elif (
        cur.threat_score < DEESCALATE_SCORE
        and cur_rank < prev_rank
    ):
        since = _gate.downgrade_since.setdefault(tid, time.time())
        if time.time() - since >= DOWNGRADE_STABLE_SEC:
            events.append((
                "P1",
                f"{tid} 威胁降级 {prev.get('threat_level')}→{cur.threat_level}"
                f"（score {cur.threat_score}，已稳定 {DOWNGRADE_STABLE_SEC:.0f}s）",
            ))
            _gate.downgrade_since.pop(tid, None)
    else:
        #
        _gate.downgrade_since.pop(tid, None)

    # ② 意图突变（对比基线意图 + 持久性 + 置信度门）
    prev_intent = prev.get("intent", "未知")
    if cur.intent != prev_intent and cur.confidence >= CONFIDENCE_GATE:
        # 当前逻辑意图识别输出的结果只能是一个字段
        if _persist_ok(intent_hist, cur.intent):
            prio = "P0" if cur.intent in _HIGH_RISK_INTENTS else "P1"
            events.append((prio, f"{tid} 意图突变：{prev_intent}→{cur.intent}"))

    # ③④ 空间红线 / 运动突变（标签上升沿；已是红线 P0 时不再叠加运动 P1）
    # new_tags  标签上升沿（相对基线新增的）
    red_new = new_tags & _ZONE_RED_TAGS
    warn_new = new_tags & _ZONE_WARN_TAGS
    motion_new = new_tags & _MOTION_TAGS
    if red_new:
        events.append(("P0", f"{tid} 越核心禁区（{','.join(sorted(red_new))}）"))
    elif warn_new:
        events.append(("P1", f"{tid} 会遇告警（{','.join(sorted(warn_new))}）"))
    if motion_new and not red_new:
        events.append(("P1", f"{tid} 运动突变（{','.join(sorted(motion_new))}）"))

    # ⑤ 名单定性突变（对比基线）
    prev_flag = prev.get("flag", "unknown")
    if cur.flag != prev_flag:
        if cur.flag == "black":
            events.append(("P0", f"{tid} 名单定性：{prev_flag}→black（黑名单）"))
        elif prev_flag == "black":
            events.append(("P1", f"{tid} 名单定性：black→{cur.flag}"))

    return events


def evaluate(matrix: dict[str, TargetSnapshot]) -> GateDecision:
    """主入口：本轮研判矩阵 → 门禁决策。调用方：maritime 图 gate 节点。"""
    now = time.time()
    p0_events: list[str] = []
    p1_events: list[str] = []

    for tid, snap in matrix.items():
        events = _target_events(snap, _gate.baseline.get(tid))
        for prio, reason in events:
            (p0_events if prio == "P0" else p1_events).append(reason)

    # 离窗目标清理持久窗与降级计时（基线随推送快照整体替换时淘汰）
    for m in (_gate.intent_history, _gate.downgrade_since):
        for tid in list(m):
            if tid not in matrix:
                del m[tid]

    def _push(priority: str, reason: str) -> GateDecision:
        _snapshot_baseline(matrix)
        _gate.last_push_ts = now
        return GateDecision(True, priority, reason)

    # 首轮规则：进程启动后第一次推送强制 P2 静默刷（防重启警报风暴）
    if _gate.first_round:
        _gate.first_round = False
        return _push("P2", "首轮基线推送（静默刷新）")

    if p0_events:
        return _push("P0", "；".join(p0_events))

    if p1_events and now - _gate.last_push_ts >= settings.situation_p1_min_interval_sec:
        return _push("P1", "；".join(p1_events))

    if now - _gate.last_push_ts >= settings.situation_p2_heartbeat_sec:
        return _push("P2", f"心跳保底（{settings.situation_p2_heartbeat_sec:.0f}s 无推送）")

    logger.info(
        "[gate] skip：P0=%d P1=%d（P1 被限频、无事件、P2 未达到心跳）",
        len(p0_events), len(p1_events),
    )
    return GateDecision(False)
