"""战术库 prompt 格式化——数据真相源在 ``app/c2/knowledge.py::COA_TACTICS``。

基于海警跨域协同模拟数据（「1+1+1」编成 3 装备 9 能力 × engages 目标类型 ×
意图分级 × 工况衰减规则）逐条生成，覆盖四步拦截（封堵→警告→压缩→引导停船）、
执法取证与五类异常分支；智能体为每个目标从库中选择战术填入
TargetPlanOut.tactic_ids（调用时经 format_tactics_md 注入智能体上下文，
条目带稳定 tactic_id 供输出关联引用）。

知识库装备/能力升级（KNOWLEDGE_VERSION 递增）时战术库须同步评审——
detail 中的 Pk/衰减系数/engages 与 knowledge.py 保持事实一致。
"""
from __future__ import annotations

from app.c2.knowledge import get_tactics


def format_tactics_md() -> str:
    """战术库条目式 markdown（带稳定 id，调用 coa_agent 时注入智能体上下文）。"""
    lines = ["【战术库】按目标类型/意图/威胁为每个目标选择战术（可组合，tactic_ids 只能取方括号内 id）："]
    for i, t in enumerate(get_tactics(), 1):
        lines.append(f"{i}. [{t['tactic_id']}] {t['title']}：{t['detail']}")
    return "\n".join(lines)
