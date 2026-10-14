"""方案生成服务核心（双入口共用）：查态势 → 注入智能体 → 回填 MySQL → WS 下行。

双入口：
- 入口1（大屏按钮）：situation WS 上行 coa_request → api 层 create_task 调本模块
- 入口2（值班员对话）：主控 route_to_coa(situation_id) @tool → 同一核心

铁律：generate_and_dispatch **永不抛**——任何失败降级为 ⚠️ 文案返回调用方，
同时向 situation:cards 频道 publish error 帧（大屏方案卡显示错误态）。
对话入口也 publish（大屏同步弹方案卡）。

并发去重：同一态势生成中时，后续请求直接返回「生成中」文案——防值班员
连点触发双算子双 LLM。
"""
from __future__ import annotations

import asyncio
import json
import logging

from app.agent.subagent.coa_agent.agent import invoke_coa_agent
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.core.config import settings
from app.db.redis.clients import str_redis_client
from app.situation.repository import get_card_by_uuid, update_coa

logger = logging.getLogger(__name__)

_in_flight: set[str] = set()
_in_flight_lock = asyncio.Lock()

# 卡片 targets → 方案算子输入的目标摘要（对齐 operator CoaCardTarget 契约，
# extra=forbid：多带字段 422）
_BRIEF_TARGET_KEYS = ("target_id", "flag", "intent", "threat_score", "threat_level")
# 方案卡回显的目标摘要（前端渲染关联态势用）
_SUMMARY_TARGET_KEYS = _BRIEF_TARGET_KEYS


def _brief_targets(targets: list[dict]) -> list[dict]:
    return [
        {k: t.get(k) for k in _BRIEF_TARGET_KEYS}
        for t in targets or []
    ]


def _card_brief(card: dict) -> dict:
    """card_json → 方案算子输入（智能体原样传给 generate_coa）。"""
    return {
        "situation_id": card.get("situation_id", ""),
        "priority": card.get("priority", "P2"),
        "headline": card.get("headline", ""),
        "global_index": (card.get("synthesis") or {}).get("global_index", 0),
        "targets": _brief_targets(card.get("targets")),
    }


def _card_summary(card: dict) -> dict:
    """card_json → coa_result 帧的关联态势卡摘要（前端本地的 P0 卡可能已被
    关闭/顶替，回显数据必须由后端组装）。"""
    return {
        "priority": card.get("priority", "P2"),
        "headline": card.get("headline", ""),
        "reason": card.get("reason", ""),
        "generated_at": card.get("generated_at", ""),
        "targets": _brief_targets(card.get("targets")),
    }


def _situation_md(card: dict, suggestion: str = "", constraints: str = "") -> str:
    """card_json + 值班员指令/约束 → 注入智能体的态势摘要 markdown。

    suggestion / constraints 非空时依次在算子输入 JSON 之前追加「值班员处置
    指令」「值班员处置约束」段（LLM 生成时采纳/遵守）；均不进 _card_brief
    （operator CoaCardRequest extra=forbid 契约零变化）。末尾附算子输入
    JSON，LLM 原样传递，编造面最小。
    """
    brief = _card_brief(card)
    synth = card.get("synthesis") or {}
    lines = [
        f"[态势 {card.get('situation_id')}]（{card.get('priority')}）{card.get('headline', '')}",
        f"触发原因：{card.get('reason', '')}",
        f"全域指数 {synth.get('global_index', 0)}/100：{synth.get('text', '')}",
        "研判目标：",
    ]
    for t in _brief_targets(card.get("targets")):
        lines.append(
            f"- {t['target_id']}（{t.get('flag', 'unknown')}）：{t.get('intent', '未知')}"
            f"，威胁 {t.get('threat_score', 0)}（{t.get('threat_level', 'low')}）"
        )
    if card.get("degraded_targets"):
        lines.append(f"注意：{','.join(card['degraded_targets'])} 研判降级，相关条目可靠性受限")
    if suggestion:
        lines += [
            "",
            "值班员处置指令（生成方案时须采纳体现；与规则算子约束冲突时以约束为准）：",
            suggestion,
        ]
    if constraints:
        lines += [
            "",
            "值班员处置约束（生成方案时必须严格遵守；与规则算子约束冲突时以更严格者为准）：",
            constraints,
        ]
    lines += [
        "",
        "处置方案算子输入（原样传给 generate_coa 的 card_brief 参数）：",
        json.dumps(brief, ensure_ascii=False),
    ]
    return "\n".join(lines)


async def _publish(envelope: dict) -> None:
    await str_redis_client.publish(
        settings.situation_channel, json.dumps(envelope, ensure_ascii=False)
    )


async def generate_and_dispatch(
    situation_id: str, suggestion: str = "", constraints: str = ""
) -> str:
    """凭态势 id 生成处置方案：查库 → 智能体 → 回填 → publish coa_result 帧。

    suggestion 为值班员人工处置指令、constraints 为人工处置约束（大屏确认
    对话框 / 值班员口头指令），均可留空——建议空则按态势数据直接生成。两者
    随方案 md 采纳后自然入档（coa_md 回填），不单独立库列。
    态势卡是系统级数据（后台研判链产出，租户恒 tracks_system_tenant_id，
    见 app/situation/repository.py 模块说明）——本函数与调用方租户无关。
    永不抛；返回方案 markdown（成功）或 ⚠️ 文案（失败/生成中）。
    """
    async with _in_flight_lock:
        if situation_id in _in_flight:
            # 去重键只按 sid：同一态势生成中不比较指令差异，防连点双 LLM
            return f"态势 {situation_id} 的处置方案正在生成中，请稍候。"
        _in_flight.add(situation_id)
    try:
        return await _generate(situation_id, suggestion, constraints)
    finally:
        async with _in_flight_lock:
            _in_flight.discard(situation_id)


async def _generate(situation_id: str, suggestion: str, constraints: str) -> str:
    # 1. 查态势记录（不存在/DB 故障统一走 error 帧）
    try:
        card = await get_card_by_uuid(situation_id)
    except Exception as e:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[coa] 态势记录查询失败 sid=%s", situation_id)
        await _try_publish_error(situation_id, "态势记录查询失败，请稍后重试")
        return f"⚠️ 态势 {situation_id} 记录查询失败（{type(e).__name__}）"
    if card is None:
        msg = f"态势 {situation_id} 不存在或已过期"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ {msg}"

    # 2. 方案智能体（LLM + 规则算子；值班员指令/约束注入态势摘要）
    try:
        md = await invoke_coa_agent(_situation_md(card, suggestion, constraints))
    except CoaAgentError as e:
        logger.warning("[coa] 方案生成失败 sid=%s: %s", situation_id, e.detail)
        await _try_publish_error(situation_id, "处置方案生成失败，请稍后重试或联系运维")
        return f"⚠️ 态势 {situation_id} 方案生成失败（{e.detail or e.user_msg}）"

    # 3. 回填 MySQL（方案与态势的关联 = 同行 coa_md，后写赢；失败仅 WARN）
    try:
        if not await update_coa(situation_id, md):
            logger.warning("[coa] 方案回填未命中行 sid=%s（记录可能已被清理）", situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案回填失败 sid=%s（不影响下发）", situation_id, exc_info=True)

    # 4. publish coa_result 帧（含关联态势卡摘要）——对话入口也推，大屏同步弹方案卡
    envelope = {
        "type": "coa_result",
        "situation_id": situation_id,
        "md": md,
        "card": _card_summary(card),
    }
    try:
        await _publish(envelope)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案帧 publish 失败（方案内容仍返回调用方）", exc_info=True)

    logger.info("[coa] 方案已生成下发 sid=%s len=%d", situation_id, len(md))
    return md


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（Redis 故障不能掩盖业务失败文案）。"""
    try:
        await _publish({"type": "coa_result", "situation_id": situation_id, "error": error})
    except Exception:  # noqa: BLE001
        logger.warning("[coa] error 帧 publish 失败 sid=%s", situation_id, exc_info=True)
