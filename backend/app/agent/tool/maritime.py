"""海防最新态势快照工具（公共工具层）：maritime_consult_agent 的内部 @tool。

refresh_maritime_assessment——按时间窗最新航迹并行执行意图研判 / 威胁评估 /
态势生成三个确定性算子（镜像 graph.py 的 prepare→intent→threat→assemble 链，
但**无**推卡 / 回写——只读快照，不影响自动研判链的基线）。

设计要点：
- 归属 tool 层但依赖 subagent.maritime.assembly 的纯规则函数
  （build_matrix / fallback_synthesis）——assembly 只 import core/db，
  不回指 tool 层，无环；与 maritime/agent.py 亦无 import（consult 实例侧解耦，
  避开 tools.py ↔ agent.py 同款的环）
- 算子客户端与航迹窗 registry 直接复用 graph 同源依赖；想定来自
  tracks/scenario.py（backend 单一真相源，operator 无状态）
- 单目标算子失败 → status=failed 降级（同 graph 语义），不阻断其余目标
- 态势算子失败 → fallback_synthesis 规则估算（assembly.py 现成）
- @tool 永不抛：整体兜底 except → ⚠️ 说明文案
"""
from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import tool

from app.agent.subagent.maritime.assembly import (
    build_matrix,
    fallback_synthesis,
)
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tool._shared.operators import (
    af_assess_intent,
    af_assess_situation,
    af_evaluate_threat,
    schema_from_points,
)
from app.agent.tracks.scenario import to_operator_scenario
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)

# 并行限流（与 graph._operator_sem 同值同语义：intent/threat 同一时刻总量受控）
_operator_sem = asyncio.Semaphore(settings.maritime_operator_concurrency)


def _render(matrix: dict, synthesis: dict) -> str:
    """矩阵 + 态势综合 → 给 LLM 的紧凑 markdown（与研判卡片文案同构）。"""
    lines = [
        f"全域威胁等级「{synthesis.get('global_level_label', '低')}」："
        f"{synthesis.get('main_attack_text', '')}",
        f"处置顺序：{' > '.join(synthesis.get('priority_order') or []) or '无'}",
        "目标研判矩阵：",
    ]
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_index", 0.0)):
        status = "" if m.get("status") == "ok" else "（研判降级）"
        amb = "（意图待定）" if m.get("ambiguous") else ""
        lines.append(
            f"- {tid}（{m.get('iff', 'unknown')}）{m.get('name')}："
            f"{m.get('intent_label')}{amb}（置信 {float(m.get('confidence') or 0):.2f}）/ "
            f"威胁指数 {m.get('threat_index', 0.0):.2f}（{m.get('threat_level_label')}）/ "
            f"@{m.get('zone')} {m.get('maneuver')} CPA {m.get('cpa', 0.0):.1f}km "
            f"TCPA {m.get('tcpa', 0.0):.0f}s{status}"
        )
    return "\n".join(lines)


@tool
async def refresh_maritime_assessment() -> str:
    """获取最新多目标海防研判快照：对时间窗内全部目标的最新航迹并行执行
    意图研判、威胁评估、态势生成三个确定性算子（毫秒级），返回研判矩阵
    与全域综合结论。

    适用场景：值班员问题需要**当前实时态势**（「现在什么情况」「最新哪个
    目标威胁最高」），或你的历史研判记忆不足/可能过时时刷新。返回的是
    本轮最新数据，与你记忆中的历史研判对比可体现演变趋势。

    返回：研判矩阵 markdown（含全域等级/处置顺序/各目标意图与威胁）或
    ⚠️ 失败说明。
    """
    logger.info("refresh_maritime_assessment called")
    try:
        snap = await track_registry.snapshot()
        targets = []
        for tid, pts in snap.items():
            schema = schema_from_points(tid, pts)
            if schema is not None:
                targets.append({"target_id": tid, "schema": schema, "latest": pts[-1]})
        if not targets:
            return "时间窗内无航迹数据（可能长时间无目标上报），无最新研判可言"

        # 意图并行（单目标失败降级，不阻断）
        intent_results_list = await asyncio.gather(*(_intent_one(t) for t in targets))
        intent_results = {
            t["target_id"]: r for t, r in zip(targets, intent_results_list)
        }

        # 威胁并行（携带各自意图结果；意图失败的目标透传 None，算子内部自算）
        threat_results_list = await asyncio.gather(*(
            _threat_one(t, intent_results[t["target_id"]]) for t in targets
        ))
        threat_results = {
            t["target_id"]: r for t, r in zip(targets, threat_results_list)
        }

        # 研判矩阵（assembly.build_matrix：与 graph 同一形状单一真相源）
        matrix = build_matrix(targets, intent_results, threat_results)

        # 态势算子（ok 结果作预计算映射直传，failed 目标由算子内部重算）
        try:
            schemas = [t["schema"] for t in targets]
            intents = {
                tid: r["intent"]
                for tid, r in intent_results.items()
                if r.get("status") != "failed" and r.get("intent")
            }
            threats = {
                tid: r["threat"]
                for tid, r in threat_results.items()
                if r.get("status") != "failed" and r.get("threat")
            }
            synthesis = await af_assess_situation(
                schemas, to_operator_scenario(), intents, threats
            )
        except OperatorError as e:
            logger.warning("[maritime-assessment] 态势算子降级（规则估算）：%s", e)
            synthesis = fallback_synthesis(matrix)

        out = _render(matrix, synthesis)
        logger.info("refresh_maritime_assessment done: targets=%d", len(matrix))
        return out
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in refresh_maritime_assessment")
        return f"⚠️ 最新态势获取失败 [{type(e).__name__}]: {e}"


async def _intent_one(target: dict) -> dict:
    tid = target["target_id"]
    async with _operator_sem:
        try:
            return await af_assess_intent(target["schema"], to_operator_scenario())
        except OperatorError as e:
            logger.warning("[maritime-assessment] %s 意图算子降级：%s", tid, e)
            return {"status": "failed"}


async def _threat_one(target: dict, intent_result: dict) -> dict:
    tid = target["target_id"]
    async with _operator_sem:
        try:
            intent = (
                intent_result.get("intent")
                if intent_result.get("status") != "failed"
                else None
            )
            return await af_evaluate_threat(
                target["schema"], to_operator_scenario(), intent
            )
        except OperatorError as e:
            logger.warning("[maritime-assessment] %s 威胁算子降级：%s", tid, e)
            return {"status": "failed"}
