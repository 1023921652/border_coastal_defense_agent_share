"""防御筹划算子（plan_generation）——知识图谱分层梯次防御方案生成。

流程：意图策略匹配 → 能力筛选（受限表达式工况衰减）→ 软杀伤先行 +
梯次硬拦截（outer→middle→inner→terminal）→ 弹药逐发审计 + 全场统一
时间轴 + 中文方案报告。operator 无状态：知识库必须由调用方传入
（knowledge 直传，knowledge_dir 由端点层白名单加载），均缺 422。
"""
from __future__ import annotations

import ast
import math

from app.operators.features import dist
from app.operators.synthesis import _GLOBAL_BY_THREAT, assess_all
from app.schemas import (
    _ALLOWED_EXPR_FIELDS,
    CapabilitySpec,
    DefenseKnowledge,
    DefenseUnit,
    IntentResult,
    InterceptLayerItem,
    PlanGenerationInput,
    PlanGenerationOutput,
    PlanSummary,
    ResourceUsageItem,
    Scenario,
    SingleTargetAction,
    SoftKillAllocation,
    TargetPlanItem,
    TargetSchema,
    TimelineEvent,
    ThreatResult,
)

# 梯次层级顺序（远界 → 末端）
_LAYER_ORDER = ("outer", "middle", "inner", "terminal")
_MAX_INTERCEPT_LAYERS = 2       # 单目标最多分配的硬杀伤梯次数
_SOFT_LEAD_S = 60               # 软杀伤先行窗口：首层发射预留的通告时间
_LAYER_HANDOFF_S = 30           # 层间衔接：前层交会后再预留的战果评估时间
_INTERCEPTOR_SPEED_KMS = 1.0    # 拦截弹平均速度 (km/s)，交会时间估算用

# 处置门槛：威胁等级达到 high/severe 才分配处置资源
_ACTIONABLE_LEVELS = ("high", "severe")

# 友方/监视/受限的标准文案
_SKIP_FRIENDLY = "我方目标，不列入处置"
_NO_CAPABILITY = "知识库无适配该类型目标的处置能力"
_NO_AMMO = "适配单元拦截弹药库存耗尽"


# ---- 受限条件表达式求值（绝不裸 eval） ----


class _FieldMissing(Exception):
    """条件引用了白名单内字段但上下文未提供（如 wave_height）——规则不触发。"""


class RuleSyntaxError(ValueError):
    """条件表达式含白名单外字段/节点/语法错误——调用方知识库错误，422。"""


def _eval_node(node: ast.expr, fields: dict[str, float]):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise RuleSyntaxError(f"条件表达式不支持字面量 {node.value!r}")
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in _ALLOWED_EXPR_FIELDS:
            raise RuleSyntaxError(f"条件表达式引用了不允许的字段 {node.id!r}")
        if node.id not in fields:
            raise _FieldMissing(node.id)
        return fields[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _eval_node(node.operand, fields)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and isinstance(
        node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)
    ):
        a = _eval_node(node.left, fields)
        b = _eval_node(node.right, fields)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if b == 0.0:
            raise RuleSyntaxError("条件表达式出现除零")
        return a / b
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, fields)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval_node(comp, fields)
            if not _cmp_op(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        result = is_and
        for v in node.values:
            r = bool(_eval_node(v, fields))
            if is_and and not r:
                return False
            if not is_and and r:
                return True
            result = r
        return result
    raise RuleSyntaxError(f"条件表达式不允许节点 {type(node).__name__}")


def _cmp_op(op, a: float, b: float) -> bool:
    if isinstance(op, ast.Lt):
        return a < b
    if isinstance(op, ast.LtE):
        return a <= b
    if isinstance(op, ast.Gt):
        return a > b
    if isinstance(op, ast.GtE):
        return a >= b
    if isinstance(op, ast.Eq):
        return a == b
    if isinstance(op, ast.NotEq):
        return a != b
    raise RuleSyntaxError(f"条件表达式不支持比较符 {type(op).__name__}")


def eval_condition(expr: str, fields: dict[str, float]) -> bool:
    """白名单 AST 求值：仅数值比较/算术/逻辑组合 + 白名单字段名。
    语法或字段非法 → RuleSyntaxError（端点转 422）；字段缺失 → False。"""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise RuleSyntaxError(f"条件表达式语法错误: {expr!r}") from e
    try:
        return bool(_eval_node(tree.body, fields))
    except _FieldMissing:
        return False  # 环境字段（wave_height 等）未提供 → 规则不触发


def effective_pk(cap: CapabilitySpec, knowledge: DefenseKnowledge,
                 fields: dict[str, float]) -> float:
    """基准 Pk × Π 命中的工况衰减因子。"""
    pk = cap.pk
    for rule in knowledge.feature_rules:
        if rule.affected_capability != cap.capability_name:
            continue
        if eval_condition(rule.condition, fields):
            pk *= rule.degrade_factor
    return min(1.0, max(0.0, pk))


# ---- 知识库检索辅助 ----


def _unit_of(knowledge: DefenseKnowledge, uid: str) -> DefenseUnit | None:
    return next((u for u in knowledge.units if u.uid == uid), None)


def _unit_pos(unit: DefenseUnit, scenario: Scenario) -> tuple[float, float]:
    """单元阵地坐标：优先想定要地匹配，其次 current_pos，最后原点。"""
    a = next((x for x in scenario.assets if x.name == unit.asset), None)
    if a is not None:
        return a.x, a.y
    if unit.current_pos is not None:
        return unit.current_pos[0], unit.current_pos[1]
    return 0.0, 0.0


def _policy_note(knowledge: DefenseKnowledge, intent: IntentResult) -> tuple[str, str]:
    """意图 → 策略条目。返回 (policy_note, allowed_max_force)。"""
    p = next(
        (x for x in knowledge.intent_policies if x.intent_type == intent.primary_intent),
        None,
    )
    if p is None:
        return f"按「{intent.primary_label}」处置原则动态管控", "视情升级"
    return p.policy_description, p.allowed_max_force


def _match_caps(knowledge: DefenseKnowledge, target: TargetSchema,
                fields: dict[str, float], soft: bool) -> list[tuple[CapabilitySpec, float]]:
    """engages 命中目标类型 + 指定软/硬属性的能力候选（含衰减后 Pk）。"""
    out = []
    for cap in knowledge.capabilities:
        if cap.soft != soft or target.type not in cap.engages:
            continue
        out.append((cap, effective_pk(cap, knowledge, fields)))
    return out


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
    ordered = sorted(rows, key=lambda r: (-r["threat"].threat_index, r["feat"]["tcpa"]))

    # 弹药账本（跨目标共享逐发扣减）与单元消耗统计
    remaining = {u.uid: u.magazine for u in knowledge.units}
    usage: dict[str, int] = {}

    plans: list[TargetPlanItem] = []
    n_intercepted = n_monitored = n_constrained = n_skipped = 0

    for r in ordered:
        t, intent, threat, feat = r["target"], r["intent"], r["threat"], r["feat"]
        note, max_force = _policy_note(knowledge, intent)
        item = TargetPlanItem(
            tid=t.id,
            name=t.name,
            intent_label=intent.primary_label,
            threat_index=threat.threat_index,
            threat_level_label=threat.level_label,
            tcpa_s=feat["tcpa"],
            policy_note=note,
            monitor_only=False,
            assigned=False,
        )
        fields = {"rcs": t.rcs, "speed": feat["speed"], "alt": feat["altitude"]}
        px, py = feat["position"]

        # ① 友方 → 主动跳过
        if t.iff == "friendly":
            item.monitor_only = False
            item.assigned = False
            item.skip_reason = _SKIP_FRIENDLY
            n_skipped += 1
            plans.append(item)
            continue

        # ② 良性意图或低威胁 → 仅监视
        if intent.primary_intent == "benign" or threat.threat_level not in _ACTIONABLE_LEVELS:
            item.monitor_only = True
            item.assigned = False
            n_monitored += 1
            plans.append(item)
            continue

        # ③ 软杀伤先行：取衰减后 Pk 最高的软能力（通信手段不占弹药）
        soft_caps = _match_caps(knowledge, t, fields, soft=True)
        soft_alloc: SoftKillAllocation | None = None
        if soft_caps:
            cap, pk = max(soft_caps, key=lambda c: c[1])
            unit = _unit_of(knowledge, cap.unit_uid)
            soft_alloc = SoftKillAllocation(
                unit=unit.name if unit else cap.unit_uid,
                capability=cap.capability_name,
                effective_pk=round(pk, 4),
                execution_time=0,
            )
        item.soft_kill = soft_alloc

        # ④ 梯次硬拦截：层序去重，每层取 Pk 最高且弹药可用的能力
        hard_caps = _match_caps(knowledge, t, fields, soft=False)
        by_layer: dict[str, tuple[CapabilitySpec, float]] = {}
        for cap, pk in hard_caps:
            unit = _unit_of(knowledge, cap.unit_uid)
            if unit is None or remaining.get(unit.uid, 0) <= 0:
                continue  # 单元缺配或弹药耗尽
            if cap.layer not in by_layer or pk > by_layer[cap.layer][1]:
                by_layer[cap.layer] = (cap, pk)
        picked = [
            by_layer[ly] for ly in _LAYER_ORDER if ly in by_layer
        ][:_MAX_INTERCEPT_LAYERS]

        if not picked:
            item.monitor_only = False
            item.assigned = soft_alloc is not None  # 仅软杀伤也算已分配处置
            if not item.assigned:
                item.skip_reason = (
                    _NO_AMMO if hard_caps else _NO_CAPABILITY
                )
                n_constrained += 1
            else:
                n_intercepted += 1
                item.actions = _soft_actions(_target_desc(t), soft_alloc)
            plans.append(item)
            continue

        # 发射/交会时刻：软杀伤预留 → 首层发射 → 交会 → 层间衔接
        layers: list[InterceptLayerItem] = []
        cum_pk = 1.0
        t_cursor = _SOFT_LEAD_S if soft_alloc is not None else 0
        for cap, pk in picked:
            unit = _unit_of(knowledge, cap.unit_uid)
            ux, uy = _unit_pos(unit, scenario)
            fly_s = math.ceil(dist(px, py, ux, uy) / _INTERCEPTOR_SPEED_KMS)
            launch = t_cursor
            hit = launch + fly_s
            layers.append(
                InterceptLayerItem(
                    layer=cap.layer,
                    unit=unit.name,
                    capability=cap.capability_name,
                    launch_time_offset=launch,
                    intercept_time_offset=hit,
                    effective_pk=round(pk, 4),
                )
            )
            remaining[unit.uid] -= 1
            usage[unit.uid] = usage.get(unit.uid, 0) + 1
            cum_pk *= 1.0 - pk
            t_cursor = hit + _LAYER_HANDOFF_S

        item.monitor_only = False
        item.assigned = True
        item.intercept_layers = layers
        item.cumulative_pk = round(1.0 - cum_pk, 4)
        item.actions = _build_actions(t.id, _target_desc(t), soft_alloc, layers)
        n_intercepted += 1
        plans.append(item)

    # 全场时间轴（动作展开 + 升序）
    timeline: list[TimelineEvent] = []
    seq = 0
    for item in plans:
        for act in item.actions:
            seq += 1
            act.action_id = f"A-{seq:03d}"
            timeline.append(
                TimelineEvent(
                    t_offset_s=act.time_offset,
                    tid=item.tid,
                    actor=act.actor,
                    action=act.instruction,
                )
            )
    timeline.sort(key=lambda e: (e.t_offset_s, e.tid))

    # 资源占用审计（仅列已消耗单元）
    resource_usage = [
        ResourceUsageItem(
            uid=u.uid,
            name=u.name,
            kind=u.kind,
            asset=u.asset,
            used=used,
            magazine=remaining[u.uid],
        )
        for u in knowledge.units
        if (used := usage.get(u.uid, 0)) > 0
    ]

    # 全局等级（与态势算子同一映射口径）
    lv_order = {"low": 0, "moderate": 1, "high": 2, "severe": 3}
    worst = max(rows, key=lambda r: lv_order[r["threat"].threat_level])["threat"].threat_level
    global_lv, global_label = _GLOBAL_BY_THREAT[worst]

    summary = PlanSummary(
        global_threat_level=global_lv,
        global_level_label=global_label,
        n_targets=len(rows),
        n_intercepted=n_intercepted,
        n_monitored=n_monitored,
        n_constrained=n_constrained,
        n_skipped=n_skipped,
        graph_nodes=len(knowledge.units)
        + len(knowledge.capabilities)
        + len(knowledge.feature_rules)
        + len(knowledge.intent_policies),
        graph_edges=len(knowledge.units)  # 部署边 unit→asset
        + len(knowledge.capabilities)     # 挂载边 unit→capability
        + len(knowledge.feature_rules),   # 衰减边 rule→capability
    )

    plan_text = _render_plan_text(
        summary, plans, timeline, resource_usage
    )
    return PlanGenerationOutput(
        summary=summary,
        target_plans=plans,
        timeline=timeline,
        resource_usage=resource_usage,
        plan_text=plan_text,
    )


def _target_desc(t: TargetSchema) -> str:
    return f"{t.name}({t.id})"


def _soft_actions(desc: str, soft: SoftKillAllocation | None) -> list[SingleTargetAction]:
    if soft is None:
        return []
    return [
        SingleTargetAction(
            action_id="",
            time_offset=soft.execution_time,
            actor=soft.unit,
            instruction=f"对 {desc} 实施{soft.capability}",
        )
    ]


def _build_actions(tid: str, desc: str, soft: SoftKillAllocation | None,
                   layers: list[InterceptLayerItem]) -> list[SingleTargetAction]:
    actions = _soft_actions(desc, soft)
    for ly in layers:
        actions.append(
            SingleTargetAction(
                action_id="",
                time_offset=ly.launch_time_offset,
                actor=ly.unit,
                instruction=f"[{ly.layer}] {ly.capability} 对 {tid} 发射处置",
            )
        )
        actions.append(
            SingleTargetAction(
                action_id="",
                time_offset=ly.intercept_time_offset,
                actor=ly.unit,
                instruction=f"[{ly.layer}] 与 {tid} 预定交会处置（Pk {ly.effective_pk:.2f}）",
            )
        )
    return actions


_LAYER_CN = {"outer": "远界", "middle": "中界", "inner": "近界", "terminal": "末端"}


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
        f"本次共研判目标 {summary.n_targets} 个：分配处置 {summary.n_intercepted} 个、"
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
            lines.append("  处置：仅保持雷达跟踪监视，暂不分配处置资源")
        elif not p.assigned:
            lines.append(f"  处置：未分配（{p.skip_reason}）")
        else:
            if p.soft_kill is not None:
                lines.append(
                    f"  软杀伤：{p.soft_kill.unit} 实施{p.soft_kill.capability}"
                    f" @T+{p.soft_kill.execution_time}s"
                )
            for ly in p.intercept_layers:
                lines.append(
                    f"  梯次拦截：[{_LAYER_CN.get(ly.layer, ly.layer)}] {ly.unit}"
                    f" {ly.capability} 发射@T+{ly.launch_time_offset}s"
                    f" 交会@T+{ly.intercept_time_offset}s（Pk {ly.effective_pk:.2f}）"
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
                f"  {ru.name}（{ru.uid}｜依托{ru.asset}）：消耗 {ru.used}，剩余 {ru.magazine}"
            )
    else:
        lines.append("  本轮未消耗弹药器材")
    return "\n".join(lines)


async def plan_generation(req: PlanGenerationInput) -> PlanGenerationOutput:
    """端点入口：knowledge 必须由调用方传入（operator 无状态）。
    knowledge / knowledge_dir 均缺 → ValueError（端点层转 422）。"""
    knowledge = req.knowledge
    if knowledge is None and req.knowledge_dir is not None:
        knowledge = load_knowledge_dir(req.knowledge_dir)
    if knowledge is None:
        raise ValueError(
            "防御知识库必须提供：knowledge 直传对象或 knowledge_dir 目录二选一"
        )
    return generate_plan(
        req.targets, req.scenario, knowledge,
        req.intent_results, req.threat_results,
    )


def load_knowledge_dir(dir_path: str) -> DefenseKnowledge:
    """knowledge_dir 白名单加载（.json 后缀 + 防路径穿越）。
    目录内 units.json / capabilities.json / feature_rules.json /
    intent_policies.json 均可选，全缺按空知识库处理。"""
    import json
    import os

    base = os.path.realpath(dir_path)
    if not os.path.isdir(base):
        raise ValueError(f"知识库目录不存在: {dir_path}")

    def _read(name: str) -> dict | list:
        path = os.path.realpath(os.path.join(base, name))
        if os.path.commonpath([base, path]) != base:
            raise ValueError(f"知识库路径越界: {path}")
        if not name.endswith(".json") or not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    return DefenseKnowledge(
        units=_read("units.json"),
        capabilities=_read("capabilities.json"),
        feature_rules=_read("feature_rules.json"),
        intent_policies=_read("intent_policies.json"),
    )
