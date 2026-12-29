"""处置方案 → 确定性纯文本序列化。

方案=三键结构 {situationId, headline, targetPlans[]}（tasks 新契约），
消费方由本模块承接：
- report_agent 复盘简报「处置方案回顾」：format_plan 把任务定稿方案
  渲染为注入 HumanMessage 的材料文本
- service.generate_and_dispatch 对话回显：summarize_plan 产单行短摘要
  + plan_brief 产逐任务明细（目标/任务类型/装备与数量——route_to_coa
  文本返回，主控 LLM 据此直接呈现方案内容）
- 快速路径 planText 模板回退：fallback_task_plan_text 从「任务四字段 +
  意图/威胁研判摘要」确定性拼装（LLM 总结失败/缺项保底，行式格式与
  LLM 输出同构——无人协同平台按行解析 planText）

无外部依赖（纯函数），report_agent 与 coa service 均可 import，无环。
"""
from __future__ import annotations

from typing import Optional

# taskType → 模板策略行（fallback 行式渲染与 LLM 总结格式同构）
_TASK_STRATEGY_LINES = {
    "intercept": "策略：分配拦截梯次，梯次封堵处置",
    "soft kill": "策略：软杀伤先导压制，暂不硬拦截",
    "monitor": "策略：仅保持跟踪监视，暂不分配处置资源",
    "none": "策略：不列入处置（我方目标或政策否决）",
}


def fallback_task_plan_text(
    task: dict,
    intent: Optional[dict] = None,
    threat: Optional[dict] = None,
) -> str:
    """快速路径 planText 模板回退（确定性，LLM 总结失败/缺项保底）。

    行式格式与 PLAN_TEXT_SYSTEM_PROMPT 约定的 LLM 输出同构：首行态势
    摘要（意图/威胁）→ 策略行（按 taskType）→ 装备行（有装备才出）。
    研判数据缺失（None/畸形）时首行降级为 uuid 裸行——无人协同平台
    按行解析不受影响。
    """
    uuids = ",".join(str(u) for u in (task.get("targetUuids") or [])) or "?"
    task_type = str(task.get("taskType") or "none")

    head = uuids
    if isinstance(intent, dict) and intent.get("primaryLabel"):
        label = str(intent["primaryLabel"])
        amb = "（意图待定）" if intent.get("ambiguous") else ""
        if isinstance(threat, dict):
            try:
                head = (
                    f"{uuids}（{label}{amb}｜威胁"
                    f"{threat.get('levelLabel') or '-'} "
                    f"{float(threat.get('threatIndex', 0)):.2f}）"
                )
            except (TypeError, ValueError):
                pass
        else:
            head = f"{uuids}（{label}{amb}）"

    lines = [head, _TASK_STRATEGY_LINES.get(task_type, _TASK_STRATEGY_LINES["none"])]
    seg = "、".join(
        f"{e.get('equipmentType', '')}×{e.get('quantity', '?')}"
        for e in (task.get("equipments") or []) if isinstance(e, dict)
    )
    if seg:
        lines.append(f"装备：{seg}")
    return "\n".join(lines)


def format_plan(plan: Optional[dict]) -> str:
    """三键方案 → 确定性纯文本（report_agent 简报材料；空值跳过）。

    结构：方案标题（headline）→ 逐任务块（targetPlans：taskTypeLabel·
    targetUuids·equipments·planText 任务级处置文本）。
    """
    if not plan:
        return ""
    blocks = []

    if plan.get("headline"):
        blocks.append(f"【方案标题】{plan['headline']}")

    for tp in plan.get("targetPlans") or []:
        if not isinstance(tp, dict):
            continue
        uuids = ",".join(str(u) for u in (tp.get("targetUuids") or []))
        lines = [f"任务 {uuids or '?'}（{tp.get('taskTypeLabel', '')}）"]
        equips = tp.get("equipments") or []
        if equips:
            seg = "、".join(
                f"{e.get('equipmentType', '')}×{e.get('quantity', '?')}"
                for e in equips if isinstance(e, dict)
            )
            if seg:
                lines.append(f"装备：{seg}")
        if tp.get("planText"):
            lines.append(str(tp["planText"]))
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks)


def plan_brief(plan: Optional[dict]) -> str:
    """三键方案 → 逐任务明细简报（route_to_coa 对话回显明细段）。

    每任务一行：目标 uuid｜任务类型（taskTypeLabel）｜装备 类型×数量；
    无装备如实标「无配置」。供主控 LLM 直接表格化呈现给值班员
    （三要素：任务类型、装备类型、数量——不含 planText 长文）。
    """
    if not plan:
        return ""
    lines = []
    for tp in plan.get("targetPlans") or []:
        if not isinstance(tp, dict):
            continue
        uuids = ",".join(str(u) for u in (tp.get("targetUuids") or [])) or "?"
        seg = "、".join(
            f"{e.get('equipmentType', '')}×{e.get('quantity', '?')}"
            for e in (tp.get("equipments") or []) if isinstance(e, dict)
        )
        lines.append(f"- 目标 {uuids}｜{tp.get('taskTypeLabel', '')}｜装备：{seg or '无配置'}")
    return "\n".join(lines)


def summarize_plan(plan: Optional[dict]) -> str:
    """三键方案 → 单行计数摘要（route_to_coa 对话回显）。

    「目标 n·拦截 x·监视 y」：目标数=展平 targetUuids 去重计数。
    """
    if not plan:
        return "处置方案已生成（无任务条目）"
    tasks = [t for t in (plan.get("targetPlans") or []) if isinstance(t, dict)]
    uuids = {u for t in tasks for u in (t.get("targetUuids") or [])}

    def _n(task_type: str) -> int:
        return sum(1 for t in tasks if t.get("taskType") == task_type)

    parts = [
        f"目标 {len(uuids)}",
        f"拦截 {_n('intercept')}",
        f"监视 {_n('monitor')}",
    ]
    return f"处置方案已生成（{'; '.join(parts)}），方案详情已推送指挥端。"
