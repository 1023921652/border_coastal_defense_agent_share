"""态势装配节点：综合算子 + headline LLM 简报 + 研判卡片构建 + Redis 推送。

对应架构图「多模态态势装配智能体」。降级链：
- 综合算子失败 → global_index 用规则估算（最高分×0.5 + 高危数×10）+ 模板 summary
- headline LLM 失败 → 模板拼接（最高威胁目标 + 等级）
- publish 失败 → WARN 丢一轮（30s P2 心跳兜底刷新）
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from app.agent.llm import get_llm
from app.agent.subagent.maritime.prompts import HEADLINE_SYSTEM_PROMPT
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tool._shared.operators import af_synthesis
from app.core.config import settings
from app.core.time import now_bj_aware
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_HEADLINE_TIMEOUT_SEC = 10.0
_HEADLINE_LLM_TIMEOUT_SEC = 15.0   # 思考型 LLM 首字延迟高，8s 实测不够（降级模板兜底仍在）


def _fallback_synthesis(matrix: dict) -> dict:
    """综合算子降级：规则估算全局指数 + 模板简报。"""
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return {"global_index": 0, "summary": "全域研判降级，暂无有效结论", "focus_order": []}
    top = max(ok, key=lambda m: m.get("threat_score", 0))
    high_cnt = sum(1 for m in ok if m.get("threat_level") in ("high", "critical"))
    index = min(100, int(top.get("threat_score", 0) * 0.5 + high_cnt * 15))
    order = [m["target_id"] for m in sorted(ok, key=lambda x: -x.get("threat_score", 0))]
    return {
        "global_index": index,
        "summary": f"{top['target_id']} 威胁 {top.get('threat_score', 0)} 分"
                   f"（{top.get('threat_level')}），高危目标 {high_cnt} 个",
        "focus_order": order,
    }


def _fallback_headline(matrix: dict) -> str:
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return "全域研判降级"
    top = max(ok, key=lambda m: m.get("threat_score", 0))
    return f"{top['target_id']} 威胁 {top.get('threat_score', 0)} 分（{top.get('threat_level')}）"


async def _make_headline(matrix: dict, synthesis: dict) -> str:
    """30 字级标题简报；LLM 失败降级模板。"""
    import asyncio

    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    lines = [
        f"{m['target_id']}：{m.get('intent', '未知')}，威胁 {m.get('threat_score', 0)}"
        f"（{m.get('threat_level')}）"
        for m in sorted(ok, key=lambda x: -x.get("threat_score", 0))[:6]
    ]
    user = (
        f"当前全局态势指数：{synthesis.get('global_index', 0)}\n"
        f"目标研判：\n" + "\n".join(lines)
    )
    try:
        llm = get_llm()
        resp = await asyncio.wait_for(
            llm.ainvoke([
                {"role": "system", "content": HEADLINE_SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ]),
            timeout=_HEADLINE_LLM_TIMEOUT_SEC,
        )
        text = (resp.content or "").strip().strip('"').strip("'")
        if text:
            return text[:60]
    except Exception:  # noqa: BLE001 —— headline 降级不阻断推卡
        logger.warning("[maritime] headline LLM 降级为模板", exc_info=True)
    return _fallback_headline(matrix)


async def assemble_card(
    *,
    matrix: dict,
    priority: str,
    reason: str,
    targets_meta: dict,
) -> dict:
    """构建研判卡片并 publish 到 situation:cards。返回卡片（publish 失败也返回）。"""
    # 1. 综合算子（真实 LLM，失败规则降级）
    ok_matrix = {tid: m for tid, m in matrix.items()}
    synthesis_items = []
    for tid, m in matrix.items():
        meta = targets_meta.get(tid) or {}
        latest = meta.get("latest") or {}
        synthesis_items.append({
            "target_id": tid,
            "flag": m.get("flag", "unknown"),
            "intent": m.get("intent", "未知"),
            "intent_confidence": m.get("confidence", 0.0),
            "threat_score": m.get("threat_score", 0),
            "threat_level": m.get("threat_level", "low"),
            "anomaly_tags": m.get("anomaly_tags", []),
            "position": {
                "lon": latest.get("lon"), "lat": latest.get("lat"),
                "sog": latest.get("sog"), "cog": latest.get("cog"),
            } if latest else None,
            "status": m.get("status", "ok"),
        })
    try:
        synthesis = await af_synthesis(synthesis_items)
    except OperatorError as e:
        logger.warning("[maritime] 综合算子降级：%s", e)
        synthesis = _fallback_synthesis(matrix)

    # 2. headline 简报（30 字级，失败模板）
    headline = await _make_headline(matrix, synthesis)

    # 3. 卡片（契约见 plan 第七节；targets 只放研判结论，位置取最新点）
    degraded = [tid for tid, m in matrix.items() if m.get("status") != "ok"]
    card = {
        "priority": priority,
        "reason": reason,
        "headline": headline,
        "generated_at": now_bj_aware().isoformat(),
        "targets": synthesis_items,
        "synthesis": {
            "global_index": synthesis.get("global_index", 0),
            "text": synthesis.get("summary", ""),
            "focus_order": synthesis.get("focus_order", []),
        },
    }
    if degraded:
        card["degraded_targets"] = degraded

    # 4. 推送（失败 WARN 丢一轮，P2 心跳兜底）
    try:
        await str_redis_client.publish(
            settings.situation_channel, json.dumps(card, ensure_ascii=False)
        )
        logger.info("[maritime] 卡片已推送 %s：%s", priority, headline)
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片 publish 失败（P2 心跳兜底）", exc_info=True)
    return card
