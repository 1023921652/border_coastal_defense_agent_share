"""态势装配：研判矩阵构建 + 卡片装配（海防智能体文案层）+ HTTP 推送 + 降级模板。

对应架构图「多模态态势装配智能体」。职责拆分（配合图节点 assemble → analyze）：
- build_matrix：意图/威胁算子结果 → 研判矩阵（graph 与 tool/maritime.py 共用）
- build_matrix_from_summaries：综合态势算子 targetSummaries → 研判矩阵
  （直连循环专用；与 build_matrix 同形，缺 summary 目标产降级快照）
- build_card_targets：矩阵 + 态势算子逐目标摘要 → 卡片 targets 数组
  （接口文档 V1.0 3.1.5 situation 载荷形状）
- fallback_synthesis / fallback_headline：两层降级模板（对齐 operator
  AssessSituationOutput 字段面，前端消费口唯一）
- assemble_and_publish：海防智能体输出（agent_result）+ 算子数据 → 最终卡片 → 推送

降级链（任何一层失败 card 必推）：
- 态势算子失败（assemble 节点处理）→ 规则估算降级版 synthesis + 模板文案
- 海防智能体失败/超时（agent_result=None）→ aiAssess=None（前端不打
  AI 研判标签；headline 恒模板，等级/标题不受影响）
- 落库失败 → WARN（situation_cards 是审计增强，不影响推卡）
- 推送失败 → WARN 丢一轮（30s 心跳轮兜底刷新）
"""
from __future__ import annotations

import logging

from app.c2 import client as c2
from app.core.time import now_bj_aware
from app.situation.repository import new_situation_id, save_card

logger = logging.getLogger(__name__)

# 威胁等级 → 全局等级映射（与 operator synthesis 计数定级同口径；
# 算子规范 V1.0 四级：low/moderate/high/severe）
_GLOBAL_BY_THREAT = {
    "low": ("low", "低"),
    "moderate": ("moderate", "一般"),
    "high": ("high", "重要"),
    "severe": ("severe", "严重"),
}
_LEVEL_ORDER = {"low": 0, "moderate": 1, "high": 2, "severe": 3}

# 意图 8 类英文枚举 → 中文标签（betp 键域映射；与 operator/app/schemas.py
# 同名常量人工同步——backend 不 import operator 代码，契约镜像维护）
INTENT_LABELS = {
    "normal_transit": "正常通行",
    "patrol": "巡察巡逻",
    "recon": "观察侦察",
    "approach": "接近进入",
    "shadowing": "跟踪监视",
    "evading": "规避逃逸",
    "suspicious": "可疑活动",
    "confrontation": "对抗活动",
}


def build_matrix(
    targets: list[dict],
    intent_results: dict[str, dict],
    threat_results: dict[str, dict],
) -> dict[str, dict]:
    """意图 + 威胁算子结果 → 研判矩阵 {uuid: TargetSnapshot.vars}。

    threat_results 项为 evaluate-threat 输出（含内嵌 intent / featuresSummary）；
    威胁降级时退回 intent_results 的 intent/features。graph 与
    tool/maritime.py 共用本函数（形状单一真相源）。
    """
    from app.agent.subagent.maritime.classify import TYPE_LABELS, TargetSnapshot

    matrix: dict[str, dict] = {}
    for t in targets:
        tid = t["uuid"]
        threat_res = threat_results.get(tid) or {}
        intent_res = intent_results.get(tid) or {}
        intent = threat_res.get("intent") or intent_res.get("intent") or {}
        threat = threat_res.get("threat") or {}
        feat = (
            threat_res.get("featuresSummary")
            or intent_res.get("featuresSummary")
            or {}
        )
        # 威胁评估、意图研判都成功才返回ok
        status = (
            "failed"
            if threat_res.get("status") == "failed" or intent_res.get("status") == "failed"
            else "ok"
        )
        schema = t.get("schema") or {}
        type_code = schema.get("type") or "unknown"
        pa = feat.get("primaryAsset") or {}
        matrix[tid] = vars(TargetSnapshot(
            uuid=tid,
            type=type_code,
            typeLabel=TYPE_LABELS.get(type_code, "不明目标"),
            iff=schema.get("iff") or "unknown",
            intentLabel=intent.get("primaryLabel") or "意图待定",
            primaryIntent=intent.get("primaryIntent") or "unknown",
            confidence=float(intent.get("confidence") or 0.0),
            ambiguous=bool(intent.get("ambiguous") or False),
            threatIndex=float(threat.get("threatIndex") or 0.0),
            threatLevel=threat.get("threatLevel") or "low",
            threatLevelLabel=threat.get("levelLabel") or "低",
            primaryAsset=threat.get("primaryAsset") or "",
            zone=feat.get("zone") or "远域（预警区外）",
            maneuver=feat.get("maneuverLabel") or "常规航行",
            cpa=float(pa.get("cpa") or 0.0),
            tcpa=float(pa.get("tcpa") or 0.0),
            domain=feat.get("domain") or "surface",
            status=status,
        ))
    return matrix


def build_matrix_from_summaries(
    targets: list[dict], synthesis: dict
) -> dict[str, dict]:
    """综合态势算子 targetSummaries → 研判矩阵（直连循环用；与 build_matrix 同形）。

    以窗口 targets 为真相源迭代（uuid 取窗口目标，summary 多余 uuid 忽略）：
    summary 命中的目标按 TargetSummaryItem 字段组装（type/iff/typeLabel 以
    算子为权威，缺省回退窗口 schema）；未命中——含 synthesis 空 / 整体降级
    路径传 {}——产降级快照，逐字段镜像 build_matrix 的 status="failed"
    零值收敛，保 degradedTargets 与卡片降级标注语义不变。
    """
    from app.agent.subagent.maritime.classify import TYPE_LABELS, TargetSnapshot

    by_tid = {
        s.get("uuid"): s
        for s in (synthesis.get("targetSummaries") or [])
        if isinstance(s, dict) and s.get("uuid")
    }
    matrix: dict[str, dict] = {}
    for t in targets:
        tid = t["uuid"]
        schema = t.get("schema") or {}
        s = by_tid.get(tid) or {}
        intent = s.get("intent") if isinstance(s.get("intent"), dict) else {}
        threat = s.get("threat") if isinstance(s.get("threat"), dict) else {}
        feat = s.get("featuresSummary") if isinstance(s.get("featuresSummary"), dict) else {}
        pa = feat.get("primaryAsset") if isinstance(feat.get("primaryAsset"), dict) else {}
        type_code = s.get("type") or schema.get("type") or "unknown"
        matrix[tid] = vars(TargetSnapshot(
            uuid=tid,
            type=type_code,
            typeLabel=s.get("typeLabel") or TYPE_LABELS.get(type_code, "不明目标"),
            iff=s.get("iff") or schema.get("iff") or "unknown",
            intentLabel=intent.get("primaryLabel") or "意图待定",
            primaryIntent=intent.get("primaryIntent") or "unknown",
            confidence=float(intent.get("confidence") or 0.0),
            ambiguous=bool(intent.get("ambiguous") or False),
            threatIndex=float(threat.get("threatIndex") or 0.0),
            threatLevel=threat.get("threatLevel") or "low",
            threatLevelLabel=threat.get("levelLabel") or "低",
            primaryAsset=threat.get("primaryAsset") or "",
            zone=feat.get("zone") or "远域（预警区外）",
            maneuver=feat.get("maneuverLabel") or "常规航行",
            cpa=float(pa.get("cpa") or 0.0),
            tcpa=float(pa.get("tcpa") or 0.0),
            domain=feat.get("domain") or "surface",
            status="ok" if s else "failed",
        ))
    return matrix


def build_card_targets(
    matrix: dict, summaries: list[dict], targets_meta: dict
) -> list[dict]:
    """研判矩阵 + 态势算子逐目标摘要 + 最新位置 → 卡片 targets 数组
    （3.1.5 situation 载荷形状：{iff,uuid,type,domain,status,position,
    typeLabel,intentLabel,threatIndex,threatLevel,intentConfidence,
    threatLevelLabel}；position 含 rcs。可选解释面两键：intentBetp——
    意图 BetP 分布降序数组 [{intent,label,p}]（backend 映射中文，透视页
    W2 消费）；threatCriteria——AHP 四准则中文键 0-1 得分 dict（W3 雷达图
    消费）；降级目标/无算子数据时两键 None）。

    summaries 来自 assess-situation 的 targetSummaries（type/typeLabel/iff
    权威来源，内嵌完整 intent/threat 对象）；降级无 summaries 时回退
    matrix + 窗口最新点。降级目标（status=failed）取值收敛：
    threatIndex=0 / intentConfidence=0 / intentLabel=意图待定 /
    threatLevel=low / threatLevelLabel=低（matrix 天然满足）。
    """
    by_tid = {s.get("uuid"): s for s in summaries if s.get("uuid")}
    items = []
    for tid, m in matrix.items():
        meta = targets_meta.get(tid) or {}
        latest = meta.get("latest") or {}
        s = by_tid.get(tid) or {}
        intent = s.get("intent") or {}
        threat = s.get("threat") or {}
        betp = intent.get("betp") if isinstance(intent.get("betp"), dict) else None
        crit = threat.get("criteria") if isinstance(threat.get("criteria"), dict) else None
        items.append({
            "uuid": tid,
            "iff": s.get("iff") or m.get("iff"),
            "type": s.get("type") or m.get("type"),
            "domain": m.get("domain", "surface"),
            "status": m.get("status", "ok"),
            "typeLabel": s.get("typeLabel") or m.get("typeLabel"),
            "intentLabel": m.get("intentLabel", "意图待定"),
            "threatIndex": m.get("threatIndex", 0.0),
            "threatLevel": m.get("threatLevel", "low"),
            "intentConfidence": m.get("confidence", 0.0),
            "threatLevelLabel": m.get("threatLevelLabel", "低"),
            # 解释面可选键（透视页 W2/W3 消费；降级/无算子数据 None）
            "intentBetp": (
                [{"intent": k, "label": INTENT_LABELS.get(k, k), "p": round(float(v), 4)}
                 for k, v in sorted(betp.items(), key=lambda kv: kv[1], reverse=True)]
                if betp else None),
            "threatCriteria": (
                {k: round(float(v), 4) for k, v in crit.items()} if crit else None),
            "position": {
                "latitude": latest.get("latitude"),
                "longitude": latest.get("longitude"),
                "speed": latest.get("speed"),
                "rcs": latest.get("rcs"),
            },
        })
    return items


def fallback_synthesis(matrix: dict) -> dict:
    """态势算子降级：规则估算全局等级 + 处置顺序（对齐 AssessSituationOutput
    字段面，前端消费口与算子正路一致）。"""
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return {
            "globalThreatLevel": "low", "globalLevelLabel": "低",
            "mainAttackText": "全域研判降级，暂无有效结论",
            "mainAttackBearing": 0.0, "assetThreats": {},
            "priorityOrder": [], "alerts": ["【黄】态势算子降级，结论为规则估算"],
        }
    worst = max(ok, key=lambda m: _LEVEL_ORDER.get(m.get("threatLevel"), 0)).get("threatLevel", "low")
    global_lv, global_label = _GLOBAL_BY_THREAT.get(worst, ("low", "低"))
    order = [
        m["uuid"]
        for m in sorted(ok, key=lambda x: (-x.get("threatIndex", 0.0), x.get("tcpa", 0.0)))
    ]
    top = max(ok, key=lambda m: m.get("threatIndex", 0.0))
    return {
        "globalThreatLevel": global_lv,
        "globalLevelLabel": global_label,
        "mainAttackText": f"全域研判降级（规则估算）：威胁最高 {top['uuid']}"
                          f"（{top.get('threatLevelLabel')} {top.get('threatIndex', 0.0):.2f}）",
        "mainAttackBearing": 0.0,
        "assetThreats": {},
        "priorityOrder": order,
        "alerts": [],
    }


def fallback_headline(matrix: dict) -> str:
    ok = [m for m in matrix.values() if m.get("status") == "ok"]
    if not ok:
        return "全域研判降级"
    top = max(ok, key=lambda m: m.get("threatIndex", 0.0))
    return f"{top['uuid']} 威胁{top.get('threatLevelLabel')}" \
           f"（指数 {top.get('threatIndex', 0.0):.2f}）"


def _matrix_lines(matrix: dict) -> str:
    lines = []
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threatIndex", 0.0))[:8]:
        status = "" if m.get("status") == "ok" else "（研判降级）"
        amb = "（意图待定）" if m.get("ambiguous") else ""
        lines.append(
            f"- {tid}（{m.get('iff', 'unknown')}）{m.get('typeLabel')}："
            f"{m.get('intentLabel')}{amb}（置信 {float(m.get('confidence') or 0):.2f}）/ "
            f"威胁指数 {m.get('threatIndex', 0.0):.2f}（{m.get('threatLevelLabel')}）/ "
            f"@{m.get('zone')} {m.get('maneuver')} CPA {m.get('cpa', 0.0):.0f}m "
            f"TCPA {m.get('tcpa', 0.0):.0f}s{status}"
        )
    return "\n".join(lines)


def _fallback_analysis_md(headline: str, matrix: dict, synthesis: dict) -> str:
    """海防智能体降级时的分析 markdown（模板拼装，仍随返回值透出——链路不断档）。"""
    return "\n".join([
        f"**{headline}**",
        "",
        synthesis.get("mainAttackText", ""),
        "",
        f"全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
        f"处置顺序：" + " > ".join(synthesis.get("priorityOrder") or []),
        "",
        "目标研判矩阵：",
        _matrix_lines(matrix),
    ])


async def assemble_and_publish(
    *,
    matrix: dict,
    card_targets: list[dict],
    synthesis: dict,
    agent_result: dict | None,
) -> tuple[dict, str]:
    """构建最终研判卡片并推送到指控平台（c2.push_situation）。

    文案层：headline 由海防智能体产出，失败/缺失降级模板（fallback_headline，
    双保险 or 兜底）；AI 研判文案（aiAssess）只在智能体成功时非 None——
    失败不回退算子文案冒充 AI（前端无 aiAssess 即不打「AI 研判」标签，
    算子确定性字段照常渲染）。数据字段（threatIndex/level/position）一律
    来自算子确定性结果。
    返回 (card, analysis_md)——推送失败也返回（心跳轮兜底）。
    """
    headline = (agent_result or {}).get("headline") or fallback_headline(matrix)
    ai_assess = (agent_result or {}).get("synthesis_text") or None

    degraded = [tid for tid, m in matrix.items() if m.get("status") != "ok"]

    # 态势 id：1~9999 纯数字取号（需查库）。取号失败降级随机号——此刻库必挂，
    # save_card 必然同样失败，号仅用于帧展示（前端不受影响），WARN 即过
    try:
        sid = await new_situation_id()
    except Exception:  # noqa: BLE001
        import random
        sid = str(random.randint(1, 9999))
        logger.warning("[maritime] 态势取号失败，降级随机号 sid=%s", sid, exc_info=True)

    card = {
        "situationId": sid,
        "headline": headline,
        "createTime": now_bj_aware().strftime("%Y-%m-%d %H:%M:%S"),
        "targets": card_targets,
        # 透传完整 synthesis（mainAttackBearing/assetThreats/alerts 等全部字段）；
        # aiAssess 仅智能体成功时非 None（AI 研判标签的数据源）。
        # synthesis 恒为 plain dict（af_assess_situation / fallback_synthesis 均返 dict），
        # spread 安全；空 dict 时仅 aiAssess 字段。
        "synthesis": {**synthesis, "aiAssess": ai_assess},
        "degradedTargets": degraded,
    }

    # 落库失败不阻断推卡（态势记录是审计增强，主链路是前端展示）
    try:
        await save_card(card)
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片落库失败 sid=%s", card["situationId"], exc_info=True)

    try:
        # 经 c2 客户端模块属性访问：conftest/单测 patch c2.push_situation 全局生效
        ok = await c2.push_situation(card)
        if ok:
            logger.info("[maritime] 卡片已推送 %s：%s", headline[:40], headline)
        else:
            logger.warning("[maritime] 卡片推送返回失败（心跳轮兜底）sid=%s", card["situationId"])
    except Exception:  # noqa: BLE001
        logger.warning("[maritime] 卡片推送异常（心跳轮兜底）", exc_info=True)

    analysis_md = (agent_result or {}).get("analysis_md") or _fallback_analysis_md(
        headline, matrix, synthesis
    )
    return card, analysis_md
