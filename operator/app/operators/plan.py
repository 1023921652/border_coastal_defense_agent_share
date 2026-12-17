"""防御方案生成算子（generate_defense_plan）——包线时序 + 软硬杀伤分层分配。

流程：意图策略匹配（intentPolicies 直接驱动）→ 能力筛选（特征衰减）→
包线时序可行性（速度矢量外推进 range 环时刻解 t_in，发射=max(反应,
t_in−飞行)，软杀伤瞬时）→ 分层预算（软杀伤先导 layer0 → 远程1 → 中程2 →
末端3；威胁定层数上限、打击力修正）→ 弹药/交战通道逐次审计 → 逐目标
任务项（V2.0 tasks 契约：taskType 四态映射 + planText + equipments 聚合；
跨目标共享 _Ledger 弹药账本——backend 目标组单次调用即组内共享额度）。

知识库三级加载（接口规范 V1.0）：knowledge 请求直传 > knowledgeDir 目录
（units.json + tactics.json）> 内置知识库 ``operator/data/knowledge/``
（与 backend 真相源同源数据的静态导出副本；损坏 500 fail-fast）。
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass

from app.errors import OperatorHttpError
from app.operators.features import Scene, build_scene, dist, velocity_vector
from app.operators.synthesis import assess_all
from app.schemas import (
    CapabilitySpec,
    DefenseKnowledge,
    DefenseUnit,
    EquipmentItem,
    IntentResult,
    PlanGenerationInput,
    PlanGenerationOutput,
    PlanTask,
    TargetSchema,
    ThreatResult,
    TASK_TYPE_LABELS,
    THREAT_THRESHOLDS,
)

# 层级中文标签
LAYER_NAMES = {0: "软杀伤先导", 1: "第1层·远程", 2: "第2层·中程", 3: "第3层·末端"}

# 软杀伤纳入门槛：威胁 ≥ moderate 下界
_SOFT_MIN_INDEX = THREAT_THRESHOLDS[0]

_SKIP_FRIENDLY = "我方目标，不列入处置"

# 时序容差（s）：浮点解的发射窗口判定余量
_T_EPS = 1e-6

# 内置知识库目录（operator/data/knowledge/；plan.py → operators → app → operator）
_BUILTIN_KNOWLEDGE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
    "knowledge",
)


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
    for rule_name, rule in knowledge.featureRules.items():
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
            featureRules=tactics_doc.get("featureRules", tactics_doc.get("feature_rules", {})),
            intentPolicies=tactics_doc.get("intentPolicies", tactics_doc.get("intent_policies", {})),
        )
    except Exception as e:  # 结构非法转 500（数据文件错误 fail-fast）
        raise OperatorHttpError(
            500, "INTERNAL_ERROR", f"知识库结构校验失败: {e}", "generate_defense_plan"
        ) from e


def resolve_knowledge(req: PlanGenerationInput) -> DefenseKnowledge:
    """knowledge 直传 > knowledgeDir 目录 > 内置知识库（operator/data/knowledge/）。"""
    if req.knowledge is not None:
        return req.knowledge
    if req.knowledgeDir is not None:
        return load_knowledge_dir(req.knowledgeDir)
    return load_knowledge_dir(_BUILTIN_KNOWLEDGE_DIR)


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


@dataclass
class _Engage:
    """内部分配结果（软杀伤单项 / 拦截层单项；不进输出契约）。"""

    unit: DefenseUnit
    cap_label: str
    pk: float
    layer: int
    launch: float
    intercept: float

    @property
    def layer_name(self) -> str:
        return LAYER_NAMES.get(self.layer, f"第{self.layer}层")


def _unit_pos(unit: DefenseUnit, scene: Scene) -> tuple[float, float]:
    a = next((x for x in scene.assets if x.name == unit.asset), None)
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
    scene: Scene,
    ledger: _Ledger,
    soft: bool,
) -> tuple[_Engage | None, list[_Engage], str]:
    """单目标软/硬分配。

    返回 (soft_engage, hard_engages, fail_reason)；fail_reason 非空表示
    想硬拦截但完全不可行（首原因）。soft=True 时只解软杀伤单项。"""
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
        return None, [], "知识库无适配该类型目标的处置能力"

    def _build_engage(
        unit: DefenseUnit, cap_name: str, cap: CapabilitySpec, pk: float
    ) -> _Engage | None:
        ux, uy = _unit_pos(unit, scene)
        sched = schedule_engagement(unit, ux, uy, feat)
        if sched is None:
            return None
        _, launch, intercept, _ = sched
        return _Engage(
            unit=unit,
            cap_label=cap.label,
            pk=round(pk, 4),
            layer=cap.layer,
            launch=round(max(launch, unit.reaction_s), 2),
            intercept=round(intercept, 2),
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
            engage = _build_engage(u, n, c, pk)
            if engage is not None:
                ledger.spend(u.uid)
                return engage, [], ""
        return None, [], "软杀伤单元时序/资源不可行"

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
            engage = _build_engage(*cand)
            if engage is not None:
                return cand, engage
        return None, None

    fire_power = 0.0
    for layer in (1, 2, 3):
        cand, _ = _layer_best(layer, set())
        if cand is not None:
            fire_power += cand[3]
    n_max = _layer_budget(threat.threatIndex, fire_power)

    engages: list[_Engage] = []
    used_units: set[str] = set()
    first_fail = ""
    for layer in (1, 2, 3):
        if len(engages) >= n_max:
            break
        cand, engage = _layer_best(layer, used_units)
        if engage is None:
            if not first_fail and by_layer.get(layer):
                first_fail = f"第{layer}层无可行分配（时序/弹药/通道受限）"
            continue
        used_units.add(cand[0].uid)
        ledger.spend(cand[0].uid)
        engages.append(engage)
    return None, engages, first_fail


# ---- 方案生成核心 ----


def _aggregate_equipments(soft: _Engage | None, layers: list[_Engage]) -> list[EquipmentItem]:
    """任务装备清单：软杀伤 + 各拦截层单元计数聚合（同单元多层计多次）。

    equipmentTypeCode=知识库 uid 原样（真相源已改类编码形态，无实例序号）。"""
    counts: dict[str, int] = {}
    units: dict[str, DefenseUnit] = {}
    for e in ([soft] if soft is not None else []) + layers:
        counts[e.unit.uid] = counts.get(e.unit.uid, 0) + 1
        units[e.unit.uid] = e.unit
    return [
        EquipmentItem(
            equipmentType=units[uid].name,
            equipmentTypeCode=uid,
            domain=units[uid].domain,
            quantity=n,
        )
        for uid, n in counts.items()
    ]


def _render_task_text(
    uuid: str,
    intent_label: str,
    threat: ThreatResult,
    feat: dict,
    note: str,
    task_type: str,
    soft: _Engage | None,
    layers: list[_Engage],
    reason: str,
) -> str:
    """任务级处置文本（V2.0 契约 tasks[].planText）。"""
    tcpa = feat["primary_asset"]["tcpa_s"]
    lines = [
        f"{uuid}（{intent_label}｜威胁{threat.levelLabel} {threat.threatIndex:.2f}｜TCPA {tcpa:.0f}s）",
        f"策略：{note}",
    ]
    if task_type == "monitor":
        lines.append("处置：仅保持跟踪监视，暂不分配处置资源")
    elif task_type == "none":
        lines.append(f"处置：无（{reason or '无需处置'}）")
    else:
        if soft is not None:
            lines.append(
                f"软杀伤：{soft.unit.name} {soft.cap_label}"
                f" @T+{soft.launch:.0f}s（Pk {soft.pk:.2f}）"
            )
        cum = 1.0
        for e in ([soft] if soft is not None else []) + layers:
            cum *= 1.0 - e.pk
        for e in layers:
            lines.append(
                f"梯次拦截：{e.layer_name} {e.unit.name} {e.cap_label}"
                f" 发射@T+{e.launch:.0f}s 拦截@T+{e.intercept:.0f}s（Pk {e.pk:.2f}）"
            )
        if layers:
            lines.append(f"累计抗击成功率：{1.0 - cum:.2f}")
        if task_type == "soft kill" and reason:
            lines.append(f"说明：{reason}，先行软杀伤处置")
    return "\n".join(lines)


def generate_plan(
    targets: list[TargetSchema],
    scene: Scene,
    knowledge: DefenseKnowledge,
    intent_results: dict[str, IntentResult] | None = None,
    threat_results: dict[str, ThreatResult] | None = None,
) -> PlanGenerationOutput:
    """确定性方案生成核心（纯函数）：逐目标产 PlanTask（V2.0 tasks 契约）。

    taskType 映射：硬拦截层非空 → intercept；仅软杀伤 → soft kill；
    仅监视 → monitor；友方/策略否决/资源不可行 → none（planText 写明原因）。"""
    rows, _, _ = assess_all(targets, scene, intent_results, threat_results)

    # 处置顺序：威胁降序 + TCPA 升序（高威胁目标优先抢占资源）
    ordered = sorted(
        rows,
        key=lambda r: (-r["threat"].threatIndex, r["feat"]["primary_asset"]["tcpa_s"]),
    )

    ledger = _Ledger(knowledge)
    tasks: list[PlanTask] = []

    for r in ordered:
        t, intent, threat, feat = r["target"], r["intent"], r["threat"], r["feat"]
        policy = knowledge.intentPolicies.get(intent.primaryIntent.value)
        note = policy.note if policy is not None else f"按「{intent.primaryLabel}」处置原则动态管控"

        soft: _Engage | None = None
        layers: list[_Engage] = []
        reason = ""
        task_type = "none"

        if t.iff == "friendly":
            # ① 我方目标 → 主动跳过
            reason = _SKIP_FRIENDLY
        else:
            want_intercept = policy.intercept if policy is not None else threat.threatIndex >= THREAT_THRESHOLDS[1]
            want_soft = policy.soft if policy is not None else threat.threatIndex >= _SOFT_MIN_INDEX
            want_monitor = policy.monitor if policy is not None else False

            # ② 策略全否决 → 跳过（如正常通行）
            if policy is not None and not (want_intercept or want_soft or want_monitor):
                reason = note
            # ③ 仅监视：策略只要监视 / 威胁未达处置门槛
            elif (want_monitor and not want_intercept and not want_soft) or (
                not want_intercept and not want_soft and threat.threatIndex < _SOFT_MIN_INDEX
            ):
                task_type = "monitor"
            else:
                # ④ 软杀伤先导（威胁 ≥ moderate 且策略允许）
                soft_fail = ""
                if want_soft and threat.threatIndex >= _SOFT_MIN_INDEX:
                    soft, _, soft_fail = _allocate(
                        t, feat, threat, knowledge, scene, ledger, soft=True
                    )
                # ⑤ 硬杀伤分层
                hard_fail = ""
                if want_intercept:
                    _, layers, hard_fail = _allocate(
                        t, feat, threat, knowledge, scene, ledger, soft=False
                    )
                if layers:
                    task_type = "intercept"
                elif soft is not None:
                    # 有软无硬 → 软杀伤任务（附受限说明）
                    task_type = "soft kill"
                    reason = hard_fail or "硬拦截资源/时序受限"
                else:
                    # 想处置但软硬都没分成
                    reason = hard_fail or soft_fail or "处置资源不可行"

        tasks.append(
            PlanTask(
                targetUuids=[t.uuid],
                taskType=task_type,
                taskTypeLabel=TASK_TYPE_LABELS[task_type],
                planText=_render_task_text(
                    t.uuid, intent.primaryLabel, threat, feat, note,
                    task_type, soft, layers, reason,
                ),
                equipments=_aggregate_equipments(soft, layers),
            )
        )

    return PlanGenerationOutput(tasks=tasks)


async def generate_defense_plan(req: PlanGenerationInput) -> PlanGenerationOutput:
    """端点入口：knowledge 直传 > knowledgeDir > 内置知识库兜底。"""
    knowledge = resolve_knowledge(req)
    scene = build_scene(req.scenario)
    return generate_plan(
        req.targets,
        scene,
        knowledge,
        req.intentResults,
        req.threatResults,
    )
