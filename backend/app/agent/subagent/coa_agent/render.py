"""结构化处置指令 → 确定性纯文本序列化。

coa_agent 只输出结构化指令（无 md 方案文本），两个消费方由本模块承接：
- report_agent 复盘简报「处置方案回顾」：format_structured_plan 把落库指令
  （override 优先）渲染为注入 HumanMessage 的材料文本
- service.generate_and_dispatch 对话回显：summarize_structured_plan 产单行
  短摘要（route_to_coa 文本返回，替代原 md）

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
    """soft_kills / intercept_layers 条目 → 紧凑文本行（空值跳过）。"""
    lines: List[str] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        segs = [f"{label}："]
        if it.get("unit_name"):
            segs.append(str(it["unit_name"]))
        if it.get("capability"):
            segs.append(str(it["capability"]))
        if it.get("layer_name"):
            segs.append(f"[{it['layer_name']}]")
        if it.get("distance_km") is not None:
            segs.append(f"距离{_fmt_num(it.get('distance_km'), 'km')}")
        if it.get("launch_t_s") is not None:
            segs.append(f"发射+{_fmt_num(it.get('launch_t_s'), 's')}")
        if it.get("pk_effective") is not None:
            segs.append(f"Pk{_fmt_num(it.get('pk_effective'))}")
        if it.get("feasible") is False:
            segs.append(f"不可行（{it.get('reason') or '原因未说明'}）")
        lines.append(" ".join(segs))
    return lines


def format_structured_plan(plan: Optional[dict]) -> str:
    """结构化指令 → 确定性纯文本（report_agent 简报材料；空值跳过）。

    逐目标块：目标行（tid/name/战术/策略说明）+ 行动序列 + 软杀伤 + 拦截梯次。
    """
    if not plan:
        return ""
    targets = plan.get("targets") or []
    head = f"[处置指令·态势 {plan.get('situation_id', '?')}]（{len(targets)} 目标）"
    if not targets:
        return head
    blocks: List[str] = [head]
    for tp in targets:
        if not isinstance(tp, dict):
            continue
        tid = tp.get("tid", "?")
        lines = [f"目标 {tid} {tp.get('name', '')}".rstrip()]
        if tp.get("tactics"):
            lines.append(f"战术：{tp['tactics']}")
        if tp.get("policy_note"):
            lines.append(f"策略：{tp['policy_note']}")
        if tp.get("skip_reason"):
            lines.append(f"跳过原因：{tp['skip_reason']}")
        if tp.get("monitor_only"):
            lines.append("处置方式：仅跟踪监视")
        for a in tp.get("actions") or []:
            if not isinstance(a, dict):
                continue
            seg = f"行动 {a.get('action_id', '')}"
            if a.get("actor"):
                seg += f"｜{a['actor']}"
            if a.get("time_offset") is not None:
                seg += f"｜T+{_fmt_num(a.get('time_offset'), 's')}"
            if a.get("instruction"):
                seg += f"｜{a['instruction']}"
            lines.append(seg)
        lines += _intercept_lines(tp.get("soft_kills") or [], "软杀伤")
        lines += _intercept_lines(tp.get("intercept_layers") or [], "拦截")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def summarize_structured_plan(plan: Optional[dict]) -> str:
    """结构化指令 → 单行短摘要（route_to_coa 对话回显）。"""
    if not plan or not plan.get("targets"):
        return "处置指令已生成（无目标条目）"
    parts = [
        f"{tp.get('tid', '?')}→{tp.get('tactics') or '未关联战术'}"
        for tp in plan["targets"]
        if isinstance(tp, dict)
    ]
    return f"处置指令已生成（{len(plan['targets'])} 目标）：" + "；".join(parts)
