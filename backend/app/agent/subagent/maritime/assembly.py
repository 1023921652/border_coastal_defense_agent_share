"""态势装配：研判矩阵构建 + 卡片装配（海防智能体文案层）+ HTTP 推送 + 降级模板。

对应架构图「多模态态势装配智能体」。职责拆分（配合图节点 assemble → analyze）：
- build_matrix：意图/威胁算子结果 → 研判矩阵（graph 与 tool/maritime.py 共用）
- build_card_targets：矩阵 + 态势算子逐目标摘要 → 卡片 targets 数组（新契约）
- fallback_synthesis / fallback_headline：两层降级模板（对齐 operator
  AssessSituationOutput 字段面，前端消费口唯一）
- assemble_and_publish：海防智能体输出（agent_result）+ 算子数据 → 最终卡片 → 推送

降级链（任何一层失败 card 必推）：
- 态势算子失败（assemble 节点处理）→ 规则估算降级版 synthesis + 模板文案
- 海防智能体失败/超时（agent_result=None）→ ai_assess=None（前端不打
  AI 研判标签；headline 恒模板，分级/标题不受影响）
- 落库失败 → WARN（situation_cards 是审计增强，不影响推卡）
- 推送失败 → WARN 丢一轮（30s P2 心跳兜底刷新）
"""
from __future__ import annotations

import logging

from app.c2 import client as c2
from app.core.time import now_bj_aware
from app.situation.repository import new_situation_id, save_card

logger = logging.getLogger(__name__)

# 威胁等级 → 全局等级映射（与 operator synthesis 计数定级同口径；
# 2026-11 规范 v2 四级：low/moderate/high/severe）
_GLOBAL_BY_THREAT = {
    "low": ("low", "低"),
    "moderate": ("moderate", "一般"),
    "high": ("high", "重要"),
    "severe": ("severe", "严重"),
}
_LEVEL_ORDER = {"low": 0, "moderate": 1, "high": 2, "severe": 3}


def build_matrix(
    targets: list[dict],
    intent_results: dict[str, dict],
    threat_results: dict[str, dict],
) -> dict[str, dict]:
    """意图 + 威胁算子结果 → 研判矩阵 {tid: TargetSnapshot.vars}。

    threat_results 项为 evaluate-threat 输出（含内嵌 intent / features_summary）；
    威胁降级时退回 intent_results 的 intent/features。graph 与
    tool/maritime.py 共用本函数（形状单一真相源）。
    """
    from app.agent.subagent.maritime.classify import TargetSnapshot

    matrix: dict[str, dict] = {}
    for t in targets:
        tid = t["target_id"]
        threat_res = threat_results.get(tid) or {}
        intent_res = intent_results.get(tid) or {}
        intent = threat_res.get("intent") or intent_res.get("intent") or {}
        threat = threat_res.get("threat") or {}
        feat = (
            threat_res.get("features_summary")
            or intent_res.get("features_summary")
            or {}
        )
        # 威胁评估、意图研判都成功才返回ok
        status = (
            "failed"
            if threat_res.get("status") == "failed" or intent_res.get("status") == "failed"
            else "ok"
        )
        schema = t.get("schema") or {}
        # features_summary 新契约（2026-11 规范 v2）：cpa/tcpa 收敛进
        # primary_asset 子对象；maneuver 取分域中文标签
        pa = feat.get("primary_asset") or {}
        matrix[tid] = vars(TargetSnapshot(
            target_id=tid,
            name=threat_res.get("name") or schema.get("name") or tid,
            type=schema.get("type") or "unknown",
            type_label=schema.get("type") or "unknown",
            iff=schema.get("iff") or "unknown",
            intent_label=intent.get("primary_label") or "意图待定",
            primary_intent=intent.get("primary_intent") or "unknown",
            confidence=float(intent.get("confidence") or 0.0),
            ambiguous=bool(intent.get("ambiguous") or False),
            threat_index=float(threat.get("threat_index") or 0.0),
            threat_level=threat.get("threat_level") or "low",
            threat_level_label=threat.get("level_label") or "低",
            primary_asset=threat.get("primary_asset") or "",
            zone=feat.get("zone") or "远域（预警区外）",
            maneuver=feat.get("maneuver_label") or "常规航行",
            cpa=float(pa.get("cpa_km") or 0.0),
            tcpa=float(pa.get("tcpa_s") or 0.0),
            domain=feat.get("domain") or "surface",
            status=status,
        ))
    return matrix


def build_card_targets(
    matrix: dict, summaries: list[dict], targets_meta: dict
) -> list[dict]:
    """研判矩阵 + 态势算子逐目标摘要 + 最新位置 → 卡片 targets 数组。

    summaries 来自 assess-situation 的 target_summaries（type/type_label/iff
    权威来源）；降级无 summaries 时回退 matrix + schema 字段。
    """
    by_tid = {s.get("tid"): s for s in summaries if s.get("tid")}
    items = []
    for tid, m in matrix.items():
        meta = targets_meta.get(tid) or {}
        latest = meta.get("latest") or {}
        latest_pos = latest.get("position") or {}
        s = by_tid.get(tid) or {}
        feat = s.get("features_summary") or {}
        pos = feat.get("position") or [latest_pos.get("x"), latest_pos.get("y")]
        items.append({
            "tid": tid,
            "name": m.get("name") or tid,
            "type": s.get("type") or m.get("type"),
            "type_label": s.get("type_label") or m.get("type_label"),
            "iff": s.get("iff") or m.get("iff"),
            "intent_label": m.get("intent_label", "意图待定"),
            "intent_confidence": m.get("confidence", 0.0),
            "threat_index": m.get("threat_index", 0.0),
            "threat_level": m.get("threat_level", "low"),
            "threat_level_label": m.get("threat_level_label", "低"),
            "position": {
                "x": pos[0] if pos else None,
                "y": pos[1] if len(pos) > 1 else None,
                "lon": latest_pos.get("lon"),
                "lat": latest_pos.get("lat"),
                "speed": feat.get("speed_kmh") if s else latest.get("motion", {}).get("speed"),
                "heading": feat.get("heading_deg") if s else latest.get("motion", {}).get("heading"),
            },
            "domain": m.get("domain", "surface"),
            "status": m.get("status", "ok"),
            "alerts": s.get("alerts") or [],
        })
    return items


def fallback_synthesis(matrix: dict) -> dict:
    """态势算子降级：规则估算全局等级 + 处置顺序（对齐 AssessSituationOutput
    字段面，前端消费口与算子正路一致）。"""
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return {
            "global_threat_level": "low", "global_level_label": "低",
            "main_attack_text": "全域研判降级，暂无有效结论",
            "main_attack_bearing": 0.0, "asset_threats": {},
            "priority_order": [], "alerts": ["【黄】态势算子降级，结论为规则估算"],
        }
    worst = max(ok, key=lambda m: _LEVEL_ORDER.get(m.get("threat_level"), 0)).get("threat_level", "low")
    global_lv, global_label = _GLOBAL_BY_THREAT.get(worst, ("low", "低"))
    order = [
        m["target_id"]
        for m in sorted(ok, key=lambda x: (-x.get("threat_index", 0.0), x.get("tcpa", 0.0)))
    ]
    top = max(ok, key=lambda m: m.get("threat_index", 0.0))
    return {
        "global_threat_level": global_lv,
        "global_level_label": global_label,
        "main_attack_text": f"全域研判降级（规则估算）：威胁最高 {top['target_id']}"
                            f"（{top.get('threat_level_label')} {top.get('threat_index', 0.0):.2f}）",
        "main_attack_bearing": 0.0,
        "asset_threats": {},
        "priority_order": order,
        "alerts": [],
    }


def fallback_headline(matrix: dict) -> str:
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return "全域研判降级"
    top = max(ok, key=lambda m: m.get("threat_index", 0.0))
    return f"{top['target_id']} {top.get('name')} 威胁{top.get('threat_level_label')}" \
           f"（指数 {top.get('threat_index', 0.0):.2f}）"


def _matrix_lines(matrix: dict) -> str:
    lines = []
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_index", 0.0))[:8]:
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


def _fallback_analysis_md(headline: str, matrix: dict, synthesis: dict) -> str:
    """海防智能体降级时的分析 markdown（模板拼装，仍回写主控——记忆不断档）。"""
    return "\n".join([
        f"**{headline}**",
        "",
        synthesis.get("main_attack_text", ""),
        "",
        f"全局威胁等级「{synthesis.get('global_level_label', '低')}」，"
        f"处置顺序：" + " > ".join(synthesis.get("priority_order") or []),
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
    agent_result: dict | None,
) -> tuple[dict, str]:
    """构建最终研判卡片并推送到指控平台（c2.push_situation_card）。

    文案层：headline 由海防智能体产出，失败/缺失降级模板（fallback_headline，
    双保险 or 兜底）；AI 研判文案（ai_assess）只在智能体成功时非 None——
    失败不回退算子文案冒充 AI（前端无 ai_assess 即不打「AI 研判」标签，
    算子确定性字段照常渲染）。priority 由调用方确定性定级传入；数据字段
    （threat_index/level/position）一律来自算子确定性结果。
    返回 (card, analysis_md)——推送失败也返回（P2 心跳兜底）。
    """
    headline = (agent_result or {}).get("headline") or fallback_headline(matrix)
    ai_assess = (agent_result or {}).get("synthesis_text") or None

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
        "headline": headline,
        "generated_at": now_bj_aware().isoformat(),
        "targets": card_targets,
        # 透传完整 synthesis（main_attack_bearing/asset_threats/alerts 等全部字段）；
        # ai_assess 仅智能体成功时非 None（AI 研判标签的数据源）。
        # synthesis 恒为 plain dict（af_assess_situation / fallback_synthesis 均返 dict），
        # spread 安全；空 dict 时仅 ai_assess 字段。
        "synthesis": {**synthesis, "ai_assess": ai_assess},
    }
    if degraded:
        card["degraded_targets"] = degraded

    # 落库失败不阻断推卡（态势记录是审计增强，主链路是前端展示）
    try:
        await save_card(card)
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片落库失败 sid=%s", card["situation_id"], exc_info=True)

    try:
        # 经 c2 客户端模块属性访问：conftest/单测 patch c2.push_situation_card 全局生效
        ok = await c2.push_situation_card(card)
        if ok:
            logger.info("[maritime] 卡片已推送 %s：%s", priority, headline)
        else:
            logger.warning("[maritime] 卡片推送返回失败（P2 心跳兜底）sid=%s", card["situation_id"])
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片推送异常（P2 心跳兜底）", exc_info=True)

    analysis_md = (agent_result or {}).get("analysis_md") or _fallback_analysis_md(
        headline, matrix, synthesis
    )
    return card, analysis_md
