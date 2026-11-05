"""防御方案生成算子（generate_defense_plan）——包线时序 + 软硬杀伤分层分配。

流程：意图策略匹配（intent_policies 直接驱动）→ 能力筛选（特征衰减）→
包线时序可行性（速度矢量外推进 range_km 环时刻解 t_in，发射=max(反应,
t_in−飞行)，软杀伤瞬时）→ 分层预算（软杀伤先导 layer0 → 远程1 → 中程2 →
末端3；威胁定层数上限、打击力修正）→ 弹药/交战通道逐次审计 → 全场统一
时间轴（含监视目标）+ 中文方案报告。

operator 无内置知识库（真相源在 backend）：knowledge 请求直传优先，
knowledge_dir 目录（units.json + tactics.json）次之，均缺 400 MISSING_FIELD。
"""
from __future__ import annotations

import json
import math
import os

from app.errors import OperatorHttpError
from app.operators.features import dist, velocity_vector
from app.operators.synthesis import assess_all, global_level_of
from app.schemas import (
    CapabilitySpec,
    DefenseKnowledge,
    DefenseUnit,
    InterceptionItem,
    IntentResult,
    PlanGenerationInput,
    PlanGenerationOutput,
    PlanSummary,
    ResourceUsageItem,
    Scenario,
    TargetPlanItem,
    TargetSchema,
    TimelineEvent,
    ThreatResult,
    THREAT_THRESHOLDS,
)

# 层级中文标签
LAYER_NAMES = {0: "软杀伤先导", 1: "第1层·远程", 2: "第2层·中程", 3: "第3层·末端"}

# 软杀伤纳入门槛：威胁 ≥ moderate 下界
_SOFT_MIN_INDEX = THREAT_THRESHOLDS[0]

_MONITOR_ACTOR = "预警雷达/观通体系"
_MONITOR_ACTION = "对{tid}持续跟踪监视，不暴露火力单元"
_SKIP_FRIENDLY = "我方目标，不列入处置"

# 时序容差（s）：浮点解的发射窗口判定余量
_T_EPS = 1e-6


# ---- 特征衰减（feature_rules 触发判定：特征名 → 目标上下文条件） ----

_FEATURE_CONDITIONS = {
    "超低空突防": lambda c: c["domain"] == "air" and c["altitude_km"] < 0.3,
    "低空掠海": lambda c: c["domain"] == "surface" and c["speed_kmh"] > 40.0,
    "蛇形机动": lambda c: c["maneuver"] in ("snake", "erratic"),
    "高速突防": lambda c: c["speed_kmh"] > (600.0 if c["domain"] == "air" else 60.0),
    "隐身目标": lambda c: c["rcs"] < 0.1,
}


def _target_context(target: TargetSchema, feat: dict) -> dict:
    return {
        "domain": feat["domain"],
        "altitude_km": feat["altitude_km"],
        "maneuver": feat["maneuver"].value if hasattr(feat["maneuver"], "value") else feat["maneuver"],
        "speed_kmh": feat["speed_kmh"],
        "rcs": target.rcs,
    }


def effective_pk(
    cap_name: str, base_pk: float, knowledge: DefenseKnowledge, ctx: dict
) -> float:
    """基准 Pk × Π 命中的特征衰减系数（判定条件未知的特征规则不触发）。"""
    pk = base_pk
    for rule_name, rule in knowledge.feature_rules.items():
        factor = rule.degrade.get(cap_name)
        if factor is None:
            continue
        cond = _FEATURE_CONDITIONS.get(rule_name)
        if cond is not None and cond(ctx):
            pk *= factor
    return min(1.0, max(0.0, pk))


# ---- 包线时序 ----


def solve_entry_time(
    px: float, py: float, vx: float, vy: float, ux: float, uy: float, radius_km: float
) -> float | None:
    """匀速外推：目标进入以单元为心、radius_km 为半径圆环的最早时刻 (s)。

    已在环内 → 0；轨迹与环不相交 → None。"""
    dx, dy = px - ux, py - uy
    d_now = math.hypot(dx, dy)
    if d_now <= radius_km:
        return 0.0
    a = vx * vx + vy * vy
    if a <= 1e-12:  # 目标静止且在环外
        return None
    b = 2.0 * (dx * vx + dy * vy)
    c = d_now * d_now - radius_km * radius_km
    disc = b * b - 4.0 * a * c
    if disc < 0.0:
        return None
    root = math.sqrt(disc)
    t1 = (-b - root) / (2.0 * a)
    t2 = (-b + root) / (2.0 * a)
    for t in (t1, t2):
        if t >= -_T_EPS:
            return max(0.0, t)
    return None


def _position_at(px: float, py: float, vx: float, vy: float, t: float) -> tuple[float, float]:
    return px + vx * t, py + vy * t


def schedule_engagement(
    unit: DefenseUnit, ux: float, uy: float, feat: dict
) -> tuple[float, float, float, float] | None:
    """解单候选时序：返回 (t_in, launch_t, intercept_t, distance_km) 或 None（不可行）。"""
    pa = feat["primary_asset"]
    last_pos = feat["position_km"]
    vx, vy = velocity_vector(feat["heading_deg"], feat["speed_kmh"] / 3600.0)
    px, py = last_pos[0], last_pos[1]

    t_in = solve_entry_time(px, py, vx, vy, ux, uy, unit.range_km)
    if t_in is None:
        return None

    if unit.intercept_speed_mps <= 0.0:
        # 软杀伤：瞬时作用，发射即交会
        launch = max(unit.reaction_s, 0.0)
        lx, ly = _position_at(px, py, vx, vy, launch)
        return t_in, launch, launch, dist(lx, ly, ux, uy)

    # 飞行时间迭代一轮：以环沿距离为初值，再用发射点距离修正
    fly0 = unit.range_km * 1000.0 / unit.intercept_speed_mps
    launch = max(unit.reaction_s, t_in - fly0)
    lx, ly = _position_at(px, py, vx, vy, launch)
    fly1 = dist(lx, ly, ux, uy) * 1000.0 / unit.intercept_speed_mps
    launch = max(unit.reaction_s, t_in - fly1)
    if launch > t_in + _T_EPS:
        return None  # 反应时间过长：目标穿越包线也来不及发射
    lx, ly = _position_at(px, py, vx, vy, launch)
    return t_in, launch, launch + fly1, dist(lx, ly, ux, uy)


# ---- 知识库加载 ----


def load_knowledge_dir(dir_path: str) -> DefenseKnowledge:
    """knowledge_dir 目录加载：units.json + tactics.json（capabilities/
    feature_rules/intent_policies 合并）。文件缺失/解析失败 500 fail-fast。"""
    base = os.path.realpath(dir_path)
    if not os.path.isdir(base):
        raise OperatorHttpError(
            500, "INTERNAL_ERROR", f"知识库目录不存在: {dir_path}", "generate_defense_plan"
        )

    def _read(name: str):
        path = os.path.realpath(os.path.join(base, name))
        if os.path.commonpath([base, path]) != base:
            raise OperatorHttpError(
                500, "INTERNAL_ERROR", f"知识库路径越界: {path}", "generate_defense_plan"
            )
        if not os.path.isfile(path):
            raise OperatorHttpError(
                500, "INTERNAL_ERROR", f"知识库文件缺失: {name}", "generate_defense_plan"
            )
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise OperatorHttpError(
                500, "INTERNAL_ERROR", f"知识库文件解析失败: {name} ({e})", "generate_defense_plan"
            ) from e

    units_doc = _read("units.json")
    tactics_doc = _read("tactics.json")
    units = units_doc.get("units", units_doc) if isinstance(units_doc, dict) else units_doc
    try:
        return DefenseKnowledge(
            units=units,
            capabilities=tactics_doc.get("capabilities", {}),
            feature_rules=tactics_doc.get("feature_rules", {}),
            intent_policies=tactics_doc.get("intent_policies", {}),
        )
    except Exception as e:  # 结构非法转 500（数据文件错误 fail-fast）
        raise OperatorHttpError(
            500, "INTERNAL_ERROR", f"知识库结构校验失败: {e}", "generate_defense_plan"
        ) from e


def resolve_knowledge(req: PlanGenerationInput) -> DefenseKnowledge:
    """knowledge 直传 > knowledge_dir；均缺 400 MISSING_FIELD（不建内置库，
    真相源在 backend）。"""
    if req.knowledge is not None:
        return req.knowledge
    if req.knowledge_dir is not None:
        return load_knowledge_dir(req.knowledge_dir)
    raise OperatorHttpError(
        400,
        "MISSING_FIELD",
        "防御知识库必须提供：knowledge 直传对象或 knowledge_dir 目录二选一",
        "generate_defense_plan",
    )


# ---- 分层预算与分配 ----


class _Ledger:
    """弹药与交战通道账本（跨目标共享逐次扣减）。"""

    def __init__(self, knowledge: DefenseKnowledge):
        self.remaining = {u.uid: u.magazine for u in knowledge.units}
        self.sim_used: dict[str, int] = {}
        self.usage: dict[str, int] = {}

    def ammo_left(self, uid: str) -> bool:
        # magazine=0 → 无弹药；-1 → 不限
        r = self.remaining.get(uid, 0)
        return r == -1 or r > 0

    def channel_left(self, uid: str, unit: DefenseUnit) -> bool:
        return self.sim_used.get(uid, 0) < unit.simultaneous

    def spend(self, uid: str) -> None:
        if self.remaining.get(uid) != -1:
            self.remaining[uid] -= 1
        self.sim_used[uid] = self.sim_used.get(uid, 0) + 1
        self.usage[uid] = self.usage.get(uid, 0) + 1


def _unit_pos(unit: DefenseUnit, scenario: Scenario) -> tuple[float, float]:
    a = next((x for x in scenario.assets if x.name == unit.asset), None)
    if a is not None:
        return a.x, a.y
    return 0.0, 0.0  # 要地失配（防御性兜底：坐标系原点）


def _layer_budget(threat_index: float, fire_power: float) -> int:
    """层数预算：威胁定上限（≥0.75→3 / ≥0.55→2 / 其余→1）；
    打击力修正（可用硬杀伤 Σpk ≥0.85 → +1 封顶3；<0.4 → 封顶1）。"""
    if threat_index >= THREAT_THRESHOLDS[2]:
        n = 3
    elif threat_index >= THREAT_THRESHOLDS[1]:
        n = 2
    else:
        n = 1
    if fire_power >= 0.85:
        n = min(3, n + 1)
    elif fire_power < 0.4:
        n = 1
    return n


def _allocate(
    target: TargetSchema,
    feat: dict,
    threat: ThreatResult,
    knowledge: DefenseKnowledge,
    scenario: Scenario,
    ledger: _Ledger,
    soft: bool,
) -> tuple[InterceptionItem | None, list[InterceptionItem], list[str], str]:
    """单目标软/硬分配。

    返回 (soft_kill, intercept_layers, actions, fail_reason)；
    fail_reason 非空表示想硬拦截但完全不可行（首原因）。"""
    ctx = _target_context(target, feat)
    tval = target.type.value

    # 候选收集：(unit, cap_name, cap, pk_eff)
    candidates: list[tuple[DefenseUnit, str, CapabilitySpec, float]] = []
    for cap_name, cap in knowledge.capabilities.items():
        if tval not in cap.engages:
            continue
        if cap.soft != soft:
            continue
        for unit in knowledge.units:
            if cap_name in unit.capabilities:
                pk = effective_pk(cap_name, cap.pk, knowledge, ctx)
                candidates.append((unit, cap_name, cap, pk))

    if not candidates:
        return None, [], [], "知识库无适配该类型目标的处置能力"

    def _build_item(
        unit: DefenseUnit, cap_name: str, cap: CapabilitySpec, pk: float
    ) -> InterceptionItem | None:
        ux, uy = _unit_pos(unit, scenario)
        sched = schedule_engagement(unit, ux, uy, feat)
        if sched is None:
            return None
        t_in, launch, intercept, d_km = sched
        return InterceptionItem(
            unit_uid=unit.uid,
            unit_name=unit.name,
            unit_kind=unit.kind,
            unit_asset=unit.asset,
            capability=cap_name,
            layer=cap.layer,
            layer_name=LAYER_NAMES.get(cap.layer, f"第{cap.layer}层"),
            pk_effective=round(pk, 4),
            distance_km=round(d_km, 2),
            launch_t_s=round(max(launch, unit.reaction_s), 2),
            intercept_t_s=round(intercept, 2),
            feasible=True,
            reason="",
        )

    # ---- 软杀伤：全局 pk 最高且可行（不占弹药：软杀伤经 channel 但 magazine 语义为器材批次，仍扣减） ----
    if soft:
        pool = [
            (u, n, c, pk)
            for (u, n, c, pk) in candidates
            if ledger.ammo_left(u.uid) and ledger.channel_left(u.uid, u)
        ]
        pool.sort(key=lambda x: -x[3])
        for u, n, c, pk in pool:
            item = _build_item(u, n, c, pk)
            if item is not None:
                ledger.spend(u.uid)
                return item, [], [], ""
        return None, [], [], "软杀伤单元时序/资源不可行"

    # ---- 硬杀伤：分层择优（层 1→2→3，同层 pk 最高，跨层分散单元） ----
    # 打击力 = 每层最优可行 pk 之和（预算修正依据）
    by_layer: dict[int, list[tuple[DefenseUnit, str, CapabilitySpec, float]]] = {}
    for cand in candidates:
        by_layer.setdefault(cand[2].layer, []).append(cand)

    def _layer_best(layer: int, used_units: set[str]):
        pool = [
            c
            for c in by_layer.get(layer, [])
            if ledger.ammo_left(c[0].uid) and ledger.channel_left(c[0].uid, c[0])
        ]
        pool.sort(key=lambda c: (c[0].uid in used_units, -c[3]))
        for cand in pool:
            item = _build_item(*cand)
            if item is not None:
                return cand, item
        return None, None

    fire_power = 0.0
    for layer in (1, 2, 3):
        cand, _ = _layer_best(layer, set())
        if cand is not None:
            fire_power += cand[3]
    n_max = _layer_budget(threat.threat_index, fire_power)

    layers: list[InterceptionItem] = []
    actions: list[str] = []
    used_units: set[str] = set()
    first_fail = ""
    for layer in (1, 2, 3):
        if len(layers) >= n_max:
            break
        cand, item = _layer_best(layer, used_units)
        if item is None:
            if not first_fail and by_layer.get(layer):
                first_fail = f"第{layer}层无可行分配（时序/弹药/通道受限）"
            continue
        used_units.add(cand[0].uid)
        ledger.spend(cand[0].uid)
        layers.append(item)
        actions.append(
            f"{item.layer_name}·{_cap_label(knowledge, item.capability)}发射"
            f"（T+{item.intercept_t_s:.0f}s 预计拦截，有效杀伤概率{item.pk_effective * 100:.0f}%）"
        )
    return None, layers, actions, first_fail


def _cap_label(knowledge: DefenseKnowledge, cap_name: str) -> str:
    cap = knowledge.capabilities.get(cap_name)
    return cap.label if cap is not None else cap_name


# ---- 方案生成核心 ----


def generate_plan(
    targets: list[TargetSchema],
    scenario: Scenario,
    knowledge: DefenseKnowledge,
    intent_results: dict[str, IntentResult] | None = None,
    threat_results: dict[str, ThreatResult] | None = None,
) -> PlanGenerationOutput:
    """确定性方案生成核心（纯函数）。"""
    rows, _, _ = assess_all(targets, scenario, intent_results, threat_results)

    # 处置顺序：威胁降序 + TCPA 升序（高威胁目标优先抢占资源）
    ordered = sorted(
        rows,
        key=lambda r: (-r["threat"].threat_index, r["feat"]["primary_asset"]["tcpa_s"]),
    )

    ledger = _Ledger(knowledge)
    plans: list[TargetPlanItem] = []
    n_intercepted = n_monitored = n_constrained = n_skipped = 0

    for r in ordered:
        t, intent, threat, feat = r["target"], r["intent"], r["threat"], r["feat"]
        policy = knowledge.intent_policies.get(intent.primary_intent.value)
        note = policy.note if policy is not None else f"按「{intent.primary_label}」处置原则动态管控"
        item = TargetPlanItem(
            tid=t.id,
            name=t.name or t.id,
            intent_label=intent.primary_label,
            threat_index=threat.threat_index,
            threat_level_label=threat.level_label,
            tcpa_s=round(feat["primary_asset"]["tcpa_s"], 2),
            policy_note=note,
            monitor_only=False,
            assigned=False,
        )

        # ① 我方目标 → 主动跳过
        if t.iff == "friendly":
            item.skip_reason = _SKIP_FRIENDLY
            n_skipped += 1
            plans.append(item)
            continue

        want_intercept = policy.intercept if policy is not None else threat.threat_index >= THREAT_THRESHOLDS[1]
        want_soft = policy.soft if policy is not None else threat.threat_index >= _SOFT_MIN_INDEX
        want_monitor = policy.monitor if policy is not None else False

        # ② 策略全否决 → 跳过（如正常通行）
        if policy is not None and not (want_intercept or want_soft or want_monitor):
            item.skip_reason = note
            n_skipped += 1
            plans.append(item)
            continue

        # ③ 仅监视：策略只要监视 / 威胁未达处置门槛
        if (want_monitor and not want_intercept and not want_soft) or (
            not want_intercept and not want_soft and threat.threat_index < _SOFT_MIN_INDEX
        ):
            item.monitor_only = True
            n_monitored += 1
            plans.append(item)
            continue

        # ④ 软杀伤先导（威胁 ≥ moderate 且策略允许）
        soft_item: InterceptionItem | None = None
        soft_actions: list[str] = []
        if want_soft and threat.threat_index >= _SOFT_MIN_INDEX:
            soft_item, _, soft_actions, soft_fail = _allocate(
                t, feat, threat, knowledge, scenario, ledger, soft=True
            )
            if soft_item is not None:
                item.soft_kill = soft_item
                item.assigned = True
                soft_actions = [
                    f"{_cap_label(knowledge, soft_item.capability)}开机"
                    f"（对{t.id}，预计效果{soft_item.pk_effective * 100:.0f}%）"
                ]

        # ⑤ 硬杀伤分层
        if want_intercept:
            _, layers, hard_actions, hard_fail = _allocate(
                t, feat, threat, knowledge, scenario, ledger, soft=False
            )
            item.intercept_layers = layers
            cum = 1.0
            if item.soft_kill is not None:
                cum *= 1.0 - item.soft_kill.pk_effective
            for ly in layers:
                cum *= 1.0 - ly.pk_effective
            item.cumulative_pk = round(1.0 - cum, 4)
            item.actions = soft_actions + hard_actions
            if layers:
                item.assigned = True
                n_intercepted += 1
            elif item.soft_kill is not None:
                # 有软无硬 → 受限（软杀伤先行、硬拦截不可行）
                item.skip_reason = hard_fail or "硬拦截资源/时序受限"
                n_constrained += 1
            else:
                item.skip_reason = hard_fail or soft_fail or "处置资源不可行"
                n_constrained += 1
        elif item.soft_kill is not None:
            # 策略只要软杀伤
            item.actions = soft_actions
            n_constrained += 1
        else:
            # 想处置但软硬都没分成
            item.skip_reason = "处置资源不可行"
            n_constrained += 1
        plans.append(item)

    # ---- 全场时间轴（发射/开机事件 + 监视目标 t=0 事件） ----
    timeline: list[TimelineEvent] = []
    for item in plans:
        if item.monitor_only:
            timeline.append(
                TimelineEvent(
                    t_offset_s=0,
                    tid=item.tid,
                    actor=_MONITOR_ACTOR,
                    action=_MONITOR_ACTION.format(tid=item.tid),
                )
            )
        if item.soft_kill is not None:
            timeline.append(
                TimelineEvent(
                    t_offset_s=int(item.soft_kill.launch_t_s),
                    tid=item.tid,
                    actor=item.soft_kill.unit_name,
                    action=(
                        f"{_cap_label(knowledge, item.soft_kill.capability)}开机"
                        f"（对{item.tid}，预计效果{item.soft_kill.pk_effective * 100:.0f}%）"
                    ),
                )
            )
        for ly in item.intercept_layers:
            timeline.append(
                TimelineEvent(
                    t_offset_s=int(ly.launch_t_s),
                    tid=item.tid,
                    actor=ly.unit_name,
                    action=(
                        f"{ly.layer_name}·{_cap_label(knowledge, ly.capability)}发射"
                        f"（T+{ly.intercept_t_s:.0f}s 预计拦截，"
                        f"有效杀伤概率{ly.pk_effective * 100:.0f}%）"
                    ),
                )
            )
    timeline.sort(key=lambda e: (e.t_offset_s, e.tid))

    # ---- 资源占用审计（仅列已消耗单元） ----
    unit_by_uid = {u.uid: u for u in knowledge.units}
    resource_usage = [
        ResourceUsageItem(
            uid=uid,
            name=unit_by_uid[uid].name,
            kind=unit_by_uid[uid].kind,
            asset=unit_by_uid[uid].asset,
            used=used,
            magazine=ledger.remaining[uid],
        )
        for uid, used in sorted(ledger.usage.items())
        if used > 0
    ]

    # ---- 全局等级（与态势算子同一映射口径）----
    global_lv, global_label = global_level_of(rows)

    # ---- 知识图谱计数（实现口径：nodes=units+capabilities+assets+targets，
    #      edges=unit→capability 挂载 + unit→asset 部署 + capability→engages 适配） ----
    graph_nodes = (
        len(knowledge.units)
        + len(knowledge.capabilities)
        + len(scenario.assets)
        + len(targets)
    )
    graph_edges = (
        sum(len(u.capabilities) for u in knowledge.units)
        + len(knowledge.units)
        + sum(len(c.engages) for c in knowledge.capabilities.values())
    )

    summary = PlanSummary(
        global_threat_level=global_lv,
        global_level_label=global_label,
        n_targets=len(rows),
        n_intercepted=n_intercepted,
        n_monitored=n_monitored,
        n_constrained=n_constrained,
        n_skipped=n_skipped,
        graph_nodes=graph_nodes,
        graph_edges=graph_edges,
    )

    plan_text = _render_plan_text(summary, plans, timeline, resource_usage)
    return PlanGenerationOutput(
        summary=summary,
        target_plans=plans,
        timeline=timeline,
        resource_usage=resource_usage,
        plan_text=plan_text,
    )


def _render_plan_text(
    summary: PlanSummary,
    plans: list[TargetPlanItem],
    timeline: list[TimelineEvent],
    resource_usage: list[ResourceUsageItem],
) -> str:
    """中文分段方案报告：态势综述 → 逐目标策略 → 统一时间轴 → 资源审计。"""
    lines: list[str] = []
    lines.append(f"【防御处置方案】全局威胁等级：{summary.global_level_label}")
    lines.append("")
    lines.append("一、态势综述")
    lines.append(
        f"本次共研判目标 {summary.n_targets} 个：硬拦截处置 {summary.n_intercepted} 个、"
        f"跟踪监视 {summary.n_monitored} 个、资源受限 {summary.n_constrained} 个、"
        f"主动跳过 {summary.n_skipped} 个；"
        f"知识图谱遍历节点 {summary.graph_nodes} 个、关系边 {summary.graph_edges} 条。"
    )
    lines.append("")
    lines.append("二、逐目标处置策略")
    for p in plans:
        lines.append(
            f"■ {p.tid} {p.name}（{p.intent_label}｜威胁{p.threat_level_label}"
            f" {p.threat_index:.2f}｜TCPA {p.tcpa_s:.0f}s）"
        )
        lines.append(f"  策略：{p.policy_note}")
        if p.monitor_only:
            lines.append("  处置：仅保持跟踪监视，暂不分配处置资源")
        elif not p.assigned:
            lines.append(f"  处置：未分配（{p.skip_reason}）")
        else:
            if p.soft_kill is not None:
                lines.append(
                    f"  软杀伤：{p.soft_kill.unit_name} {p.soft_kill.layer_name}"
                    f" @T+{p.soft_kill.launch_t_s:.0f}s"
                    f"（Pk {p.soft_kill.pk_effective:.2f}）"
                )
            for ly in p.intercept_layers:
                lines.append(
                    f"  梯次拦截：{ly.layer_name} {ly.unit_name}"
                    f" {ly.capability} 发射@T+{ly.launch_t_s:.0f}s"
                    f" 拦截@T+{ly.intercept_t_s:.0f}s（Pk {ly.pk_effective:.2f}）"
                )
            if p.intercept_layers:
                lines.append(f"  累计抗击成功率：{p.cumulative_pk:.2f}")
    lines.append("")
    lines.append("三、统一步调时间轴")
    if timeline:
        for e in timeline:
            lines.append(f"  T+{e.t_offset_s}s  {e.actor}：{e.action}（{e.tid}）")
    else:
        lines.append("  本轮无需处置动作")
    lines.append("")
    lines.append("四、资源占用审计")
    if resource_usage:
        for ru in resource_usage:
            lines.append(
                f"  {ru.name}（{ru.uid}｜依托{ru.asset}）：消耗 {ru.used}，"
                f"剩余 {'不限' if ru.magazine == -1 else ru.magazine}"
            )
    else:
        lines.append("  本轮未消耗弹药器材")
    return "\n".join(lines)


async def generate_defense_plan(req: PlanGenerationInput) -> PlanGenerationOutput:
    """端点入口：knowledge 直传 / knowledge_dir 二选一，均缺 400 MISSING_FIELD。"""
    knowledge = resolve_knowledge(req)
    return generate_plan(
        req.targets,
        req.scenario,
        knowledge,
        req.intent_results,
        req.threat_results,
    )
