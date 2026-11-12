"""方案生成服务核心（双入口共用）：查态势 → 注入智能体 → 回填 MySQL → 推送方案帧。

双入口：
- 入口1（大屏按钮）：HTTP ``POST /api/v1/agent/situation/coa-request`` → api 层
  create_task 调本模块
- 入口2（值班员对话）：主控 route_to_coa(situation_id) @tool → 同一核心

铁律：generate_and_dispatch **永不抛**——任何失败降级为 ⚠️ 文案返回调用方，
同时推送 coa_result error 帧（大屏方案卡显示错误态）。对话入口也推
（大屏同步弹方案卡）。

并发去重：同一态势生成中时，后续请求直接返回「生成中」文案——防值班员
连点触发双算子双 LLM。

结构化处置指令：智能体只输出结构化数据（CoaStructuredOutput 契约，targets-only
任务下发载荷：逐目标 tactic_ids 战术关联/soft_kills 多条/intercept_layers/
actions），调用时注入战术库（app/c2/knowledge.py::COA_TACTICS）与知识库
（aget_knowledge 实时数据，弹药量需最新）。智能体结合值班员指令/约束在
算子底稿上调整——以指令和约束为最高优先级。解析/归一失败整包拒绝
（raise CoaAgentError → error 帧，无 md 文本保底，见 agent.py）。
对话回显由 render.summarize_structured_plan 产单行短摘要（md 已废除）。
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.agent.subagent.coa_agent.agent import invoke_coa_agent
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.subagent.coa_agent.render import summarize_structured_plan
from app.c2 import client as c2
from app.c2.client import aget_knowledge
from app.situation.repository import (
    get_card_by_uuid,
    get_coa_record,
    update_coa,
)
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[str] = set()
_in_flight_lock = asyncio.Lock()

# 方案卡回显的目标摘要（前端渲染关联态势用；卡片 targets 为研判链
# build_card_targets 新契约，取核心展示子集）
_SUMMARY_TARGET_KEYS = ("tid", "name", "iff", "intent_label", "threat_index", "threat_level_label")


def _card_summary(card: dict) -> dict:
    """card_json → coa_result 帧的关联态势卡摘要（前端本地的 P0 卡可能已被
    关闭/顶替，回显数据必须由后端组装）。"""
    return {
        "priority": card.get("priority", "P2"),
        "headline": card.get("headline", ""),
        "generated_at": card.get("generated_at", ""),
        "targets": [
            {k: t.get(k) for k in _SUMMARY_TARGET_KEYS}
            for t in card.get("targets") or []
        ],
    }


def _knowledge_md(knowledge: dict) -> str:
    """aget_knowledge 结果 → 条目式 markdown（注入智能体上下文）。

    知识库实时拉取（弹药量需最新），失败回退本地兜底由 aget_knowledge 内部
    承担——本函数只做格式化，防御性容忍缺键（空知识库产空清单）。
    结构对齐 2026-11 规范 v2：capabilities/feature_rules/intent_policies 为
    字典（能力名/特征名/意图 8 类作键）。
    """
    layer_names = {0: "软杀伤先导", 1: "第1层·远程", 2: "第2层·中程", 3: "第3层·末端"}
    lines = ["【防御知识库】装备/能力/弹药的事实来源："]
    for u in knowledge.get("units") or []:
        caps = "、".join(u.get("capabilities") or [])
        lines.append(
            f"- 装备 {u.get('name')}（{u.get('uid')}，"
            f"{'软' if u.get('kind') == 'soft' else '硬'}杀伤，{u.get('domain')}域，"
            f"驻地 {u.get('asset')}，能力 {caps}，作战半径 {u.get('range_km')}km，"
            f"反应 {u.get('reaction_s')}s，弹药 {u.get('magazine')}，"
            f"交战通道 {u.get('simultaneous')}）"
        )
    for cap_name, c in (knowledge.get("capabilities") or {}).items():
        lines.append(
            f"- 能力 {c.get('label') or cap_name}（{'软' if c.get('soft') else '硬'}杀伤·"
            f"{layer_names.get(c.get('layer'), c.get('layer'))}，"
            f"Pk{c.get('pk')}，适配 {','.join(c.get('engages') or [])}）"
        )
    for feat_name, r in (knowledge.get("feature_rules") or {}).items():
        degrade = "、".join(f"{cap}×{f}" for cap, f in (r.get("degrade") or {}).items())
        lines.append(f"- 特征衰减：{r.get('label') or feat_name} → {degrade}")
    for intent, p in (knowledge.get("intent_policies") or {}).items():
        lines.append(
            f"- 意图策略：{intent} → 拦截{'√' if p.get('intercept') else '×'}"
            f"软杀伤{'√' if p.get('soft') else '×'}监视{'√' if p.get('monitor') else '×'}"
            f"（{p.get('note')}）"
        )
    return "\n".join(lines)


def _situation_md(card: dict, suggestion: str = "", constraints: str = "") -> str:
    """card_json + 值班员指令/约束 → 注入智能体的态势摘要 markdown。

    摘要供 LLM 理解态势背景并提取 situation_id（调 generate_coa 用）；
    指令/约束由 LLM 拿算子结构化底稿后调整遵循——plan_generation 契约无
    指令/约束参数，采纳体现发生在智能体层。
    """
    synth = card.get("synthesis") or {}
    lines = [
        f"[态势 {card.get('situation_id')}]（{card.get('priority')}）{card.get('headline', '')}",
        f"全局威胁等级「{synth.get('global_level_label', '低')}」：{synth.get('main_attack_text', '')}",
        "研判目标：",
    ]
    for t in card.get("targets") or []:
        lines.append(
            f"- {t.get('tid')}（{t.get('iff', 'unknown')}）{t.get('name', '')}："
            f"{t.get('intent_label', '未知')}，威胁指数 {float(t.get('threat_index') or 0):.2f}"
            f"（{t.get('threat_level_label', '低')}）"
        )
    if card.get("degraded_targets"):
        lines.append(f"注意：{','.join(card['degraded_targets'])} 研判降级，相关条目可靠性受限")
    lines += [
        "",
        f"生成方案：调用 generate_coa 工具，situation_id 传 {card.get('situation_id')}。",
    ]
    if suggestion:
        lines += [
            "",
            "值班员处置指令（最高优先级，方案中必须采纳体现；与规则算子底稿冲突时以指令为准）：",
            suggestion,
        ]
    if constraints:
        lines += [
            "",
            "值班员处置约束（最高优先级，方案中必须严格遵守；与规则算子底稿冲突时以约束为准）：",
            constraints,
        ]
    return "\n".join(lines)


async def _publish(envelope: dict) -> bool:
    """coa_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_coa_result(envelope)


async def generate_and_dispatch(
    situation_id: str, suggestion: str = "", constraints: str = ""
) -> str:
    """凭态势 id 生成处置方案：查库 → 智能体 → 回填 → publish coa_result 帧。

    suggestion 为值班员人工处置指令、constraints 为人工处置约束（大屏确认
    对话框 / 值班员口头指令），均可留空——建议空则按态势数据直接生成。
    态势卡是系统级数据（后台研判链产出，租户恒 tracks_system_tenant_id，
    见 app/situation/repository.py 模块说明）——本函数与调用方租户无关。
    永不抛；返回处置指令短摘要（成功）或 ⚠️ 文案（失败/生成中）。
    """
    async with _in_flight_lock:
        if situation_id in _in_flight:
            # 去重键只按 sid：同一态势生成中不比较指令差异，防连点双 LLM
            return f"态势 {situation_id} 的处置方案正在生成中，请稍候。"
        _in_flight.add(situation_id)
    # trace 上下文在 task 运行期 set（阶段Ⅳ 方案生成链路锚点）：_generate 内
    # 的算子/c2 接口 span（generate_coa 工具 + 推帧）自动挂本链路
    trace_id = trace_context.new_trace_id("coa")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    try:
        result = await _generate(situation_id, suggestion, constraints)
        ok = not result.startswith("⚠️")
        recorder.record_span(
            interface="coa_round", name="方案生成轮次", agent="plan", stage_no=4,
            trace_id=trace_id, ok=ok, task_id=situation_id,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=(
                f"sid={situation_id}"
                + (f" 指令={suggestion[:60]}" if suggestion else "")
                + (f" 约束={constraints[:60]}" if constraints else "")
            ),
            output_summary=result[:200] if ok else None,
            error=None if ok else result,
            request={"situation_id": situation_id, "suggestion": suggestion,
                     "constraints": constraints},
        )
        return result
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(situation_id)


async def _generate(situation_id: str, suggestion: str, constraints: str) -> str:
    # monotonic 起点：单调时钟不受系统时钟跳变（activator._last_push_ts 同范式）
    t0 = time.monotonic()
    # 1. 查态势记录（不存在/DB 故障统一走 error 帧）
    try:
        card = await get_card_by_uuid(situation_id)
    except Exception as e:  # noqa: BLE001 —— 核心永不抛
        logger.exception(
            "[coa] 态势记录查询失败 sid=%s elapsed=%.2fs",
            situation_id, time.monotonic() - t0,
        )
        await _try_publish_error(situation_id, "态势记录查询失败，请稍后重试")
        return f"⚠️ 态势 {situation_id} 记录查询失败（{type(e).__name__}）"
    if card is None:
        msg = f"态势 {situation_id} 不存在或已过期"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ {msg}"

    # 2. 方案智能体（纯结构化输出；战术库由 agent 层静态注入，知识库实时注入）
    try:
        structured = await invoke_coa_agent(
            _situation_md(card, suggestion, constraints),
            _knowledge_md(await aget_knowledge()),
        )
    except CoaAgentError as e:
        logger.warning(
            "[coa] 方案生成失败 sid=%s elapsed=%.2fs: %s",
            situation_id, time.monotonic() - t0, e.detail,
        )
        await _try_publish_error(situation_id, "处置方案生成失败，请稍后重试或联系运维")
        return f"⚠️ 态势 {situation_id} 方案生成失败（{e.detail or e.user_msg}）"

    # 载荷自包含（下发关联），situation_id 服务端定值不信 LLM 输出
    structured["situation_id"] = situation_id

    # 3. 回填 MySQL（structured 同行后写赢；解析失败已在上游转 error 帧不会走到这）
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa] 方案回填未命中行 sid=%s（记录可能已被清理）", situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案回填失败 sid=%s（不影响下发）", situation_id, exc_info=True)

    # 4. 取整行（含历史 override）组装 envelope——指挥员曾修改过的方案继续随帧透传
    record: dict | None = None
    try:
        record = await get_coa_record(situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 取行组装 envelope 失败 sid=%s（用基础 envelope）", situation_id, exc_info=True)

    # 5. 推送 coa_result 帧（含 structured + override）——对话入口也推，大屏同步弹方案卡
    envelope = {
        "type": "coa_result",
        "situation_id": situation_id,
        "card": _card_summary(card),
        "structured": structured,
        "override": record.get("coa_override_json") if record else None,
        # source=generate：新生成帧（admin 按钮 / 值班员对话入口）→ 前端自动弹框
        "source": "generate",
    }
    if not await _publish(envelope):
        logger.warning(
            "[coa] 方案帧推送失败（方案内容仍返回调用方）sid=%s elapsed=%.2fs",
            situation_id, time.monotonic() - t0,
        )

    logger.info(
        "[coa] 处置指令已生成下发 sid=%s targets=%d override=%s elapsed=%.2fs",
        situation_id, len(structured.get("targets") or []),
        bool(record and record.get("coa_override_json")),
        time.monotonic() - t0,
    )
    return summarize_structured_plan(structured)


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败文案）。"""
    if not await _publish(
        {"type": "coa_result", "situation_id": situation_id, "error": error}
    ):
        logger.warning("[coa] error 帧推送失败 sid=%s", situation_id)


async def refresh_override_and_publish(situation_id: str) -> bool:
    """指挥员修改后方案回写后刷新大屏：取整行 → 组装 envelope（含 structured + 新 override）→ 推 coa_result 帧。

    供 PUT /api/v1/agent/situation/{sid}/coa 端点调用（写库由调用方完成 update_coa_override，
    本函数只负责 envelope 组装与推送）。复用 _card_summary 保持摘要字段一致。
    返回推送是否成功（False 仅 WARN，调用方仍返回 200——写库已成功，大屏下一拍轮询自然刷新）。
    """
    record = await get_coa_record(situation_id)
    if record is None:
        logger.warning("[coa] refresh_override 未命中行 sid=%s", situation_id)
        return False
    envelope = {
        "type": "coa_result",
        "situation_id": situation_id,
        "card": _card_summary(record.get("card_json") or {}),
        "structured": record.get("coa_structured_json"),
        "override": record.get("coa_override_json"),
        # source=override：PUT 回写后的刷新帧 → 前端不重弹（用户刚主动关框）
        "source": "override",
    }
    return await _publish(envelope)
