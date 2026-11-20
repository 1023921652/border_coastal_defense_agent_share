"""算子处置方案 → 确定性纯文本序列化。

方案=operator generate_defense_plan 原文六键（summary/targetPlans/timeline/
resourceUsage/planText，V1.0 7.3），两个消费方由本模块承接：
- report_agent 复盘简报「处置方案回顾」：format_plan 把任务定稿方案
  渲染为注入 HumanMessage 的材料文本
- service.generate_and_dispatch 对话回显：summarize_plan 产单行短摘要
  （route_to_coa 文本返回）

无外部依赖（纯函数），report_agent 与 coa service 均可 import，无环。
"""
from __future__ import annotations

from typing import Any, List, Optional


def _fmt_num(v: Any, suffix: str = "") -> str:
    """数字确定性格式化（int 不带小数、float 保留一位）；空值返空串。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        return f"{v:.1f}{suffix}"
    return f"{v}{suffix}"


def _intercept_lines(items: List[dict], label: str) -> List[str]:
    """softKill / interceptLayers 条目 → 紧凑文本行（空值跳过；距离 m / 时刻 s）。"""
    lines: List[str] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        segs = [f"{label}："]
        if it.get("unitName"):
            segs.append(str(it["unitName"]))
        if it.get("capability"):
            segs.append(str(it["capability"]))
        if it.get("layerName"):
            segs.append(f"[{it['layerName']}]")
        if it.get("distance") is not None:
            segs.append(f"距离{_fmt_num(it.get('distance'), 'm')}")
        if it.get("launch") is not None:
            segs.append(f"发射+{_fmt_num(it.get('launch'), 's')}")
        if it.get("pkEffective") is not None:
            segs.append(f"Pk{_fmt_num(it.get('pkEffective'))}")
        if it.get("feasible") is False:
            segs.append(f"不可行（{it.get('reason') or '原因未说明'}）")
        lines.append(" ".join(segs))
    return lines


def format_plan(plan: Optional[dict]) -> str:
    """算子方案 → 确定性纯文本（report_agent 简报材料；空值跳过）。

    结构：全局概览（summary）→ 逐目标块（targetPlans：威胁/策略/软杀伤/
    拦截梯次/行动时序）→ 时间线（timeline）→ 资源消耗（resourceUsage）→
    方案全文（planText，指挥员定稿版含值班员指令追加段）。
    """
    if not plan:
        return ""
    blocks: List[str] = []

    summary = plan.get("summary") or {}
    if summary:
        head = (
            f"[全局] 威胁等级 {summary.get('globalLevelLabel', '?')}"
            f"（指数 {_fmt_num(summary.get('globalThreatLevel'))}），"
            f"目标 {summary.get('nTargets', '?')} 个：拦截 {summary.get('nIntercepted', '?')}"
            f" / 监视 {summary.get('nMonitored', '?')}"
            f" / 受限 {summary.get('nConstrained', '?')}"
            f" / 跳过 {summary.get('nSkipped', '?')}"
        )
        blocks.append(head)

    targets = plan.get("targetPlans") or []
    for tp in targets:
        if not isinstance(tp, dict):
            continue
        lines = [
            f"目标 {tp.get('uuid', '?')}（{tp.get('intentLabel', '')}"
            f"·威胁 {tp.get('threatLevelLabel', '')}"
            f" {_fmt_num(tp.get('threatIndex'))}）"
        ]
        if tp.get("policyNote"):
            lines.append(f"策略：{tp['policyNote']}")
        if tp.get("skipReason"):
            lines.append(f"跳过原因：{tp['skipReason']}")
        if tp.get("monitorOnly"):
            lines.append("处置方式：仅跟踪监视")
        if tp.get("softKill"):
            lines += _intercept_lines([tp["softKill"]], "软杀伤")
        lines += _intercept_lines(tp.get("interceptLayers") or [], "拦截")
        for a in tp.get("actions") or []:
            if not isinstance(a, dict):
                continue
            seg = f"行动 T+{_fmt_num(a.get('tOffsetS'), 's')}"
            if a.get("actor"):
                seg += f"｜{a['actor']}"
            if a.get("action"):
                seg += f"｜{a['action']}"
            lines.append(seg)
        blocks.append("\n".join(lines))

    timeline = plan.get("timeline") or []
    if timeline:
        tl = [
            f"T+{_fmt_num(t.get('tOffsetS'), 's')} {t.get('actor', '')} {t.get('action', '')}"
            for t in timeline if isinstance(t, dict)
        ]
        blocks.append("【时间线】\n" + "\n".join(tl))

    usage = plan.get("resourceUsage") or []
    if usage:
        ru = [
            f"{u.get('name', '')}（{u.get('kind', '')}·{u.get('asset', '')}）："
            f"已用 {u.get('used', 0)}/{u.get('magazine', '?')}"
            for u in usage if isinstance(u, dict)
        ]
        blocks.append("【资源消耗】\n" + "\n".join(ru))

    if plan.get("planText"):
        blocks.append(f"【方案全文】\n{plan['planText']}")

    return "\n\n".join(blocks)


def summarize_plan(plan: Optional[dict]) -> str:
    """算子方案 → 单行短摘要（route_to_coa 对话回显）。"""
    if not plan:
        return "处置方案已生成（无内容条目）"
    summary = plan.get("summary") or {}
    targets = plan.get("targetPlans") or []
    tids = [tp.get("uuid", "?") for tp in targets if isinstance(tp, dict)]
    parts = [
        f"目标 {','.join(tids)}" if tids else "无目标条目",
        f"拦截 {summary.get('nIntercepted', 0)}",
        f"监视 {summary.get('nMonitored', 0)}",
    ]
    return f"处置方案已生成（{'; '.join(parts)}），方案详情已推送指挥端。"
