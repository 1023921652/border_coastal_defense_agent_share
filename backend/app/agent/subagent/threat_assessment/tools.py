"""威胁评估子代理对外暴露的 @tool —— 主 agent 调用入口。

约束（与 document_rag/tools.py 一致）：
- docstring 写清"何时调用 / 不调用 / 参数含义"（主 agent 据此做工具选择）
- 异常返回字符串（不抛），让 agent 可继续处理
- **例外**：TenantContextMissingError 是系统级 bug，必须 re-raise（不吞）

权限：route_to_threat_assessment 是写操作（写入 threat_assessments 审计表 +
回写 targets.threat_level），需要 defense:assess scope。其余 11 个 @tool 都是
只读，不校验 scope（任意登录态即可，靠 repository where 隔离）。
"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.subagent.threat_assessment.exceptions import ThreatAssessmentError
from app.agent.subagent.threat_assessment.schemas import ThreatReport
from app.agent.subagent.threat_assessment.service import aassess_threat
from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.exceptions import TenantContextMissingError
from app.core.context import tenant_id_ctx_var, user_id_ctx_var
from app.core.tenant import has_scope

logger = logging.getLogger(__name__)

REQUIRED_SCOPE = "defense:assess"


def _format_report(r: ThreatReport) -> str:
    """把 ThreatReport 格式化为 LLM 友好 markdown 报告。"""
    lines = [
        f"# 威胁评估报告 - 目标 {r.target_id}",
        "",
        f"- **综合威胁分**: {r.breakdown.final_score:.1f} / 100",
        f"- **威胁等级**: **{r.threat_level.upper()}**",
        f"- **建议处置**: {r.recommended_action}",
        "",
        "## PACT 因子分解",
        f"- **P (Proximity 接近度)**: {r.breakdown.p:.2f}",
        f"- **A (Ability 能力)**: {r.breakdown.a:.2f}",
        f"- **C (Course 意图)**: {r.breakdown.c:.2f}",
        f"- **T (Timeliness 危急度)**: {r.breakdown.t:.2f}",
        f"- *raw_score*: {r.breakdown.raw_score:.2f}",
        "",
        "## 上下文",
        f"- 域: {r.domain}  目标类型: {r.target_type}",
        f"- 航迹: {r.track_id}",
        f"- 关联防区: {r.zone_code or '-'}",
    ]
    if r.distance_km is not None:
        lines.append(f"- 距离防区中心: {r.distance_km:.1f} km")
    if r.eta_minutes is not None:
        lines.append(f"- 预计到达 ETA: {r.eta_minutes:.0f} 分钟")
    lines.append(f"- 数据置信度: {r.confidence:.2f}")
    if r.is_low_confidence:
        lines.append(
            "- ⚠️ 低置信度（已按 0.8 折扣调整 final_score，需人工复核）"
        )
    lines.append(f"- 评估时间: {fmt_beijing(r.assessed_at)}")
    return "\n".join(lines)


@tool
async def route_to_threat_assessment(target_id: int) -> str:
    """威胁评估：对指定目标执行 PACT 综合评估（Proximity × Ability × Course × Timeliness）并返回威胁报告。

    适用场景：
    - 用户询问"评估目标 X 的威胁等级"
    - 用户询问"目标 X 是否构成威胁""目标 X 威胁研判"
    - 用户要求对具体目标做战术威胁分析

    不适用场景：
    - 纯情报查询（位置/类型等）→ 用 query_target_by_id
    - 批量目标列表 → 用 query_targets_by_zone / query_targets_by_domain_level
    - 历史评估趋势 → 用 query_assessment_history

    参数：
        target_id: defense_targets.id（必填，正整数）

    权限：需要 defense:assess scope；member 角色默认不持有，仅 admin/owner。

    返回：Markdown 报告，含 PACT 四因子分解、综合分、威胁等级、处置建议
    """
    # ========== scope gate ==========
    tid_raw = tenant_id_ctx_var.get()
    uid_raw = user_id_ctx_var.get()
    if not has_scope(REQUIRED_SCOPE):
        logger.info(
            "[scope] defense:assess denied: tid=%s uid=%s",
            tid_raw, uid_raw,
        )
        return (
            "⚠️ 当前用户无 defense:assess 权限，无法执行威胁评估。"
            "请联系企业管理员调整角色 scope。"
        )

    logger.info(
        "route_to_threat_assessment called: target_id=%s tid=%s uid=%s",
        target_id, tid_raw, uid_raw,
    )
    try:
        report = await aassess_threat(target_id)
    except TenantContextMissingError:
        # 系统级 bug：contextvar 未 set；re-raise 让上层（chat service）发 500
        raise
    except ThreatAssessmentError as e:
        logger.warning(
            "threat assessment failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return (
            f"⚠️ 评估失败 [{e.error_code}]：{e.user_msg}"
            f"（{e.detail or '无详情'}）"
        )
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_threat_assessment target_id=%s",
            target_id,
        )
        return f"⚠️ 评估失败 [TA_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_threat_assessment done: target_id=%s level=%s score=%.1f",
        target_id, report.threat_level, report.breakdown.final_score,
    )
    return _format_report(report)
