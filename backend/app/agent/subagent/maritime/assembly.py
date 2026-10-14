"""态势装配：卡片构建（海防智能体文案层）+ Redis 推送 + 降级模板。

对应架构图「多模态态势装配智能体」。职责拆分（配合图节点 assemble → analyze）：
- build_card_targets：研判矩阵 + 最新位置 → 卡片 targets 数组（兼综合算子输入）
- fallback_synthesis / fallback_headline：两层降级模板
- assemble_and_publish：海防智能体输出（agent_result）+ 算子数据 → 最终卡片 → publish

降级链（任何一层失败 card 必推）：
- 综合算子失败（assemble 节点处理）→ global_index 规则估算 + 模板 summary
- 海防智能体失败/超时（agent_result=None）→ headline/synthesis 文案用模板
- 落库失败 → WARN（situation_cards 是审计增强，不影响推卡）
- publish 失败 → WARN 丢一轮（30s P2 心跳兜底刷新）
"""
from __future__ import annotations

import json
import logging

from app.core.config import settings
from app.core.time import now_bj_aware
from app.db.redis.clients import str_redis_client
from app.situation.repository import new_situation_id, save_card

logger = logging.getLogger(__name__)


def build_card_targets(matrix: dict, targets_meta: dict) -> list[dict]:
    """研判矩阵 + 各目标最新位置 → 卡片 targets 数组（综合算子的输入同构）。"""
    items = []
    for tid, m in matrix.items():
        meta = targets_meta.get(tid) or {}
        latest = meta.get("latest") or {}
        items.append({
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
    return items


def fallback_synthesis(matrix: dict) -> dict:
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


def fallback_headline(matrix: dict) -> str:
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return "全域研判降级"
    top = max(ok, key=lambda m: m.get("threat_score", 0))
    return f"{top['target_id']} 威胁 {top.get('threat_score', 0)} 分（{top.get('threat_level')}）"


def _matrix_lines(matrix: dict) -> str:
    lines = []
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_score", 0))[:8]:
        status = "" if m.get("status") == "ok" else "（研判降级）"
        lines.append(
            f"- {tid}（{m.get('flag', 'unknown')}）：{m.get('intent', '未知')}"
            f"，威胁 {m.get('threat_score', 0)}（{m.get('threat_level')}）{status}"
        )
    return "\n".join(lines)


def _fallback_analysis_md(headline: str, matrix: dict, synthesis: dict) -> str:
    """海防智能体降级时的分析 markdown（模板拼装，仍回写主控——记忆不断档）。"""
    return "\n".join([
        f"**{headline}**",
        "",
        synthesis.get("summary", ""),
        "",
        f"全局指数 {synthesis.get('global_index', 0)}/100，关注顺序："
        + " > ".join(synthesis.get("focus_order") or []),
        "",
        "目标研判矩阵：",
        _matrix_lines(matrix),
    ])


async def assemble_and_publish(
    *,
    matrix: dict,
    card_targets: list[dict],
    synthesis: dict,
    priority: str,
    reason: str,
    agent_result: dict | None,
) -> tuple[dict, str]:
    """构建最终研判卡片并 publish 到 situation:cards。

    文案层优先取海防智能体输出（agent_result），失败/缺失走模板降级；
    数据字段（score/level/position）一律来自算子确定性结果。
    返回 (card, analysis_md)——publish 失败也返回（P2 心跳兜底）。
    """
    headline = (agent_result or {}).get("headline") or fallback_headline(matrix)
    synth_text = (agent_result or {}).get("synthesis_text") or synthesis.get("summary", "")
    final_reason = (agent_result or {}).get("reason_polish") or reason

    degraded = [tid for tid, m in matrix.items() if m.get("status") != "ok"]

    # 态势 id：1~999 纯数字取号（需查库）。取号失败降级随机号——此刻库必挂，
    # save_card 必然同样失败，号仅用于帧展示（前端不受影响），WARN 即过
    try:
        sid = await new_situation_id()
    except Exception:  # noqa: BLE001
        import random
        sid = str(random.randint(1, 999))
        logger.warning("[maritime] 态势取号失败，降级随机号 sid=%s", sid, exc_info=True)

    card = {
        "situation_id": sid,
        "priority": priority,
        "reason": final_reason,
        "headline": headline,
        "generated_at": now_bj_aware().isoformat(),
        "targets": card_targets,
        "synthesis": {
            "global_index": synthesis.get("global_index", 0),
            "text": synth_text,
            "focus_order": synthesis.get("focus_order", []),
        },
    }
    if degraded:
        card["degraded_targets"] = degraded

    # 落库失败不阻断推卡（态势记录是审计增强，主链路是前端展示）
    try:
        await save_card(card)
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片落库失败 sid=%s", card["situation_id"], exc_info=True)

    try:
        await str_redis_client.publish(
            settings.situation_channel, json.dumps(card, ensure_ascii=False)
        )
        logger.info("[maritime] 卡片已推送 %s：%s", priority, headline)
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片 publish 失败（P2 心跳兜底）", exc_info=True)

    analysis_md = (agent_result or {}).get("analysis_md") or _fallback_analysis_md(
        headline, matrix, synthesis
    )
    return card, analysis_md
