"""威胁评估审计查询 @tool（只读）。"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import DataAccessError
from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.repository import alist_assessments_by_target

logger = logging.getLogger(__name__)


@tool
async def query_assessment_history(target_id: int, limit: int = 20) -> str:
    """查询单个目标的历史威胁评估记录（含 PACT 四因子分解、综合分、等级）。

    适用：用户询问"目标 X 之前的威胁评估""X 的评估趋势"。
    参数：
        target_id: defense_targets.id
        limit: 默认 20，上限 1000
    """
    logger.info(
        "query_assessment_history called: target_id=%s limit=%s", target_id, limit
    )
    try:
        records = await alist_assessments_by_target(target_id, limit=limit)
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    if not records:
        return f"（目标 {target_id} 无历史评估记录）"
    lines = [f"## 目标 {target_id} 评估历史  共 {len(records)} 条（按时间倒序）\n"]
    for r in records:
        lines.append(
            f"- [{fmt_beijing(r.assessed_at)}] 综合分 {float(r.final_score):.1f}"
            f"  等级 {r.threat_level}\n"
            f"  PACT: P={float(r.factor_p):.2f} A={float(r.factor_a):.2f}"
            f" C={float(r.factor_c):.2f} T={float(r.factor_t):.2f}"
            f"  raw={float(r.raw_score):.2f}\n"
            f"  距离: {float(r.distance_km):.1f}km"
            + (f"  ETA: {float(r.eta_minutes):.0f}min" if r.eta_minutes is not None else "")
            + f"  算法版本: {r.algo_version}"
            + (f"  触发者: {r.triggered_by}" if r.triggered_by else "")
            + "\n"
        )
    return "\n".join(lines)
