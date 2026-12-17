"""处置方案 → 确定性纯文本序列化。

方案=三键结构 {situationId, headline, targetPlans[]}（tasks 新契约），
两个消费方由本模块承接：
- report_agent 复盘简报「处置方案回顾」：format_plan 把任务定稿方案
  渲染为注入 HumanMessage 的材料文本
- service.generate_and_dispatch 对话回显：summarize_plan 产单行短摘要
  （route_to_coa 文本返回）

无外部依赖（纯函数），report_agent 与 coa service 均可 import，无环。
"""
from __future__ import annotations

from typing import Optional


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
