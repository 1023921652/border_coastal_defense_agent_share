"""海防最新态势快照工具（公共工具层）：maritime_consult_agent 的内部 @tool。

refresh_maritime_assessment——按时间窗最新航迹并行执行意图识别 / 威胁评估 /
态势综合三个确定性算子（镜像 graph.py 的 prepare→intent→threat→assemble 链，
但**无** gate 门禁 / 推卡 / 回写——只读快照，不影响 1Hz 自动研判链的基线）。

设计要点：
- 归属 tool 层但依赖 subagent.maritime.assembly 的纯规则函数
  （build_card_targets / fallback_synthesis）——assembly 只 import core/db，
  不回指 tool 层，无环；与 maritime/agent.py 亦无 import（consult 实例侧解耦，
  避开 tools.py ↔ agent.py 同款的环）
- 算子客户端与航迹窗 registry 直接复用 graph 同源依赖
- 单目标算子失败 → status=failed 降级（同 graph 语义），不阻断其余目标
- 综合算子失败 → fallback_synthesis 规则估算（assembly.py 现成）
- @tool 永不抛：整体兜底 except → ⚠️ 说明文案
"""
from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import tool

from app.agent.subagent.maritime.assembly import (
    build_card_targets,
    fallback_synthesis,
)
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tool._shared.operators import af_intent, af_synthesis, af_threat
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)

# 并行限流（与 graph._operator_sem 同值同语义：intent/threat 同一时刻总量受控）
_operator_sem = asyncio.Semaphore(settings.maritime_operator_concurrency)


def _render(matrix: dict, synthesis: dict) -> str:
    """矩阵 + 综合 → 给 LLM 的紧凑 markdown（与研判卡片文案同构）。"""
    lines = [
        f"全域态势指数 {synthesis.get('global_index', 0)}/100：{synthesis.get('summary', '')}",
        f"关注顺序：{' > '.join(synthesis.get('focus_order') or []) or '无'}",
        "目标研判矩阵：",
    ]
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_score", 0)):
        status = "" if m.get("status") == "ok" else "（研判降级）"
        tags = ",".join(m.get("anomaly_tags") or []) or "-"
        lines.append(
            f"- {tid}（{m.get('flag', 'unknown')}）：{m.get('intent', '未知')}"
            f"（置信 {float(m.get('confidence') or 0):.2f}）/ 威胁 "
            f"{m.get('threat_score', 0)}（{m.get('threat_level')}）"
            f"anomaly=[{tags}]{status}"
        )
    return "\n".join(lines)


@tool
async def refresh_maritime_assessment() -> str:
    """获取最新多目标海防研判快照：对时间窗内全部目标的最新航迹并行执行
    意图识别、威胁评估、态势综合三个确定性算子（毫秒级），返回研判矩阵
    与全域综合结论。

    适用场景：值班员问题需要**当前实时态势**（「现在什么情况」「最新哪个
    目标威胁最高」），或你的历史研判记忆不足/可能过时时刷新。返回的是
    本轮最新数据，与你记忆中的历史研判对比可体现演变趋势。

    返回：研判矩阵 markdown（含全域指数/关注顺序/各目标意图与威胁）或
    ⚠️ 失败说明。
    """
    logger.info("refresh_maritime_assessment called")
    try:
        snap = await track_registry.snapshot()
        targets = [
            {"target_id": tid, "track_window": pts, "latest": pts[-1]}
            for tid, pts in snap.items()
            if pts
        ]
        if not targets:
            return "时间窗内无航迹数据（可能长时间无目标上报），无最新研判可言"

        # 意图并行（单目标失败降级，不阻断）
        intent_results = await asyncio.gather(*(_intent_one(t) for t in targets))

        # 威胁并行（携带各自意图结果；意图失败的目标照跑，intent_result 为空）
        threat_results = await asyncio.gather(*(
            _threat_one(t, intent_results[i]) for i, t in enumerate(targets)
        ))

        matrix: dict[str, dict] = {}
        targets_meta: dict[str, dict] = {}
        for t, intent, threat in zip(targets, intent_results, threat_results):
            tid = t["target_id"]
            latest = t["latest"]
            status = ("failed" if threat.get("status") == "failed"
                      or intent.get("status") == "failed" else "ok")
            matrix[tid] = {
                # target_id 必带：fallback_synthesis 生成 focus_order 依赖（对齐
                # graph gate_node 的 vars(s) 形状）
                "target_id": tid,
                "flag": latest.get("flag", "unknown"),
                "intent": intent.get("intent", "未知"),
                "confidence": intent.get("confidence", 0.0),
                "threat_score": threat.get("threat_score", 0),
                "threat_level": threat.get("threat_level", "low"),
                "anomaly_tags": latest.get("anomaly_tags", []),
                "status": status,
            }
            targets_meta[tid] = {"latest": latest}

        card_targets = build_card_targets(matrix, targets_meta)
        try:
            synthesis = await af_synthesis(card_targets)
        except OperatorError as e:
            logger.warning("[maritime-assessment] 综合算子降级（规则估算）：%s", e)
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
            return await af_intent(tid, target["track_window"])
        except OperatorError as e:
            logger.warning("[maritime-assessment] %s 意图算子降级：%s", tid, e)
            return {"intent": "未知", "confidence": 0.0, "triggers": [],
                    "status": "failed"}


async def _threat_one(target: dict, intent_result: dict) -> dict:
    tid = target["target_id"]
    async with _operator_sem:
        try:
            return await af_threat(tid, target["track_window"], intent_result)
        except OperatorError as e:
            logger.warning("[maritime-assessment] %s 威胁算子降级：%s", tid, e)
            return {"threat_score": 0, "threat_level": "low", "factors": [],
                    "status": "failed"}
