"""方案生成服务核心（双入口共用，V1.0 直推算子原文版）。

双入口：
- 入口1（admin 按钮）：HTTP ``POST /api/v1/agent/coa-request`` → api 层
  create_task 调本模块
- 入口2（值班员对话）：主控 route_to_coa(targets) @tool → 同一核心
- 入口3（自动研判）：研判链威胁跃变 analyze_node fire-and-forget 调用
  （graph.py，目标=threatIndex≥0.55 目标）

链路（无 LLM——润色链已随 V1.0 契约退役）：窗口按 uuid 重建航迹 →
af_assess_situation 链式回灌（意图/威胁结论与研判链口径一致）→
af_plan_generation 算子方案原文六键 → planText 尾部追加「值班员处置
指令/处置约束」段（纯文本拼接，满足 6.2.4 约束段完整体现）→
push_coa_result 帧（situationId=最新研判卡）+ situation_cards.
coa_structured_json 回填原文。

铁律：generate_and_dispatch **永不抛**——任何失败降级为 ⚠️ 文案返回
调用方，同时推送 coa_result error 帧（指挥端方案卡显示错误态）。

并发去重：in-flight 键=uuid 元组（生成中重复请求直返「生成中」文案，
防值班员连点触发双算子）。
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.agent.subagent.coa_agent.render import summarize_plan
from app.agent.tool._shared.operators import (
    af_assess_situation,
    af_plan_generation,
    build_target_schema,
)
from app.c2 import client as c2
from app.c2.client import aget_knowledge, aget_scenario
from app.situation.repository import (
    get_coa_record,
    get_latest_card,
    update_coa,
)
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[tuple[str, ...]] = set()
_in_flight_lock = asyncio.Lock()

# 方案帧 headline 模板（uuid 串过长截断；接口文档 6.2 headline ≤60 字符）
_HEADLINE_MAX = 60


def _build_headline(targets: list[str]) -> str:
    """headline=「{uuid 串}处置方案」模板（服务端定值，非 LLM 产物）。"""
    raw = f"{','.join(targets)}处置方案"
    return raw[:_HEADLINE_MAX]


def _append_operator_sections(plan_text: str, suggestions: str, constraints: str) -> str:
    """planText 尾部追加「值班员处置指令/处置约束」段（纯文本拼接，非 LLM）。

    满足接口文档 6.2.4「约束段完整体现」——值班员输入原样呈现，不加工。
    两参数均空时 planText 原样返回。
    """
    sections: list[str] = [plan_text.rstrip()]
    if suggestions:
        sections.append(f"## 值班员处置指令\n{suggestions}")
    if constraints:
        sections.append(f"## 值班员处置约束\n{constraints}")
    return "\n\n".join(sections)


async def _publish(envelope: dict) -> bool:
    """coa_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_coa_result(envelope)


async def generate_and_dispatch(
    targets: list[str], suggestions: str = "", constraints: str = ""
) -> str:
    """凭目标 uuid 列表生成处置方案：窗口重建 → 算子 → 回填 → 推 coa_result 帧。

    suggestions 为值班员人工处置指令、constraints 为人工处置约束（admin
    确认对话框 / 值班员口头指令），均可留空——以纯文本追加段并入 planText
    尾部（非 LLM）。永不抛；返回方案短摘要（成功）或 ⚠️ 文案（失败/生成中）。
    """
    key = tuple(targets)
    async with _in_flight_lock:
        if key in _in_flight:
            # 去重键只按目标集合：生成中不比较指令差异，防连点双算子
            return f"目标 {','.join(targets)} 的处置方案正在生成中，请稍候。"
        _in_flight.add(key)
    # trace 上下文在 task 运行期 set（阶段Ⅳ 方案生成链路锚点）：_generate 内
    # 的算子/c2 接口 span 自动挂本链路
    trace_id = trace_context.new_trace_id("coa")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    try:
        result = await _generate(targets, suggestions, constraints)
        ok = not result.startswith("⚠️")
        recorder.record_span(
            interface="coa_round", name="方案生成轮次", agent="plan", stage_no=4,
            trace_id=trace_id, ok=ok,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=(
                f"targets={','.join(targets)}"
                + (f" 指令={suggestions[:60]}" if suggestions else "")
                + (f" 约束={constraints[:60]}" if constraints else "")
            ),
            output_summary=result[:200] if ok else None,
            error=None if ok else result,
            request={"targets": targets, "suggestions": suggestions,
                     "constraints": constraints},
        )
        return result
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(key)


async def _generate(targets: list[str], suggestions: str, constraints: str) -> str:
    # monotonic 起点：单调时钟不受系统时钟跳变（activator._last_push_ts 同范式）
    t0 = time.monotonic()
    label = ",".join(targets)

    # 1. 关联态势卡（situationId 来源；无卡无法关联 → ⚠️ 不推送不瞎造）
    try:
        card = await get_latest_card()
    except Exception:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[coa] 最新态势卡查询失败 targets=%s", label)
        card = None
    if card is None or not card.get("situationId"):
        msg = "当前无研判态势卡，无法关联处置方案"
        logger.warning("[coa] %s targets=%s", msg, label)
        return f"⚠️ {msg}"
    situation_id = str(card["situationId"])

    # 2. 窗口按 uuid 重建航迹（missing 目标跳过 WARN；全 missing ⚠️ 不瞎造）
    schemas = []
    missing: list[str] = []
    for uuid in targets:
        schema = await build_target_schema(uuid)
        if schema is None:
            missing.append(uuid)
        else:
            schemas.append(schema)
    if missing:
        logger.warning("[coa] 目标不在航迹窗口跳过 sid=%s missing=%s", situation_id, missing)
    if not schemas:
        msg = f"目标 {label} 均不在航迹窗口内，无法重建算子输入"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ {msg}"

    # 3. 算子链：scenario/knowledge 回环拉取（失败回退本地兜底）→ 回灌 → plan
    try:
        scenario = await aget_scenario()
        # 链式回灌：先跑态势算子拿逐目标意图/威胁，plan 消费同一份结论
        # （失败降级为不回灌——plan 内部自算，链路不断）
        intent_results = threat_results = None
        try:
            sit = await af_assess_situation(schemas, scenario)
            summaries = sit.get("targetSummaries") or []
            intent_results = {
                s["uuid"]: s["intent"] for s in summaries if s.get("uuid") and s.get("intent")
            }
            threat_results = {
                s["uuid"]: s["threat"] for s in summaries if s.get("uuid") and s.get("threat")
            }
        except Exception as e:  # noqa: BLE001 —— 回灌是增强不是前置条件
            logger.warning("[coa] 态势回灌降级（plan 内部自算）sid=%s: %r", situation_id, e)
        r = await af_plan_generation(
            schemas, scenario, await aget_knowledge(), intent_results, threat_results
        )
    except Exception as e:  # noqa: BLE001 —— 核心永不抛
        logger.warning(
            "[coa] 方案算子不可达 sid=%s elapsed=%.2fs: %r",
            situation_id, time.monotonic() - t0, e,
        )
        await _try_publish_error(situation_id, "处置方案生成失败（方案算子不可达），请稍后重试")
        return f"⚠️ 态势 {situation_id} 方案生成失败（方案算子不可达：{type(e).__name__}）"

    payload = {k: r.get(k) for k in ("summary", "targetPlans", "timeline", "resourceUsage", "planText")}
    if not payload.get("targetPlans"):
        msg = "方案算子未返回逐目标方案"
        await _try_publish_error(situation_id, msg)
        return f"⚠️ 态势 {situation_id} {msg}"

    # 4. planText 尾部追加值班员指令/约束段（纯文本，非 LLM）
    plan_text = _append_operator_sections(payload.get("planText") or "", suggestions, constraints)
    structured = {
        "summary": payload["summary"],
        "targetPlans": payload["targetPlans"],
        "timeline": payload["timeline"],
        "resourceUsage": payload["resourceUsage"],
        "planText": plan_text,
    }
    headline = _build_headline(targets)

    # 5. 回填 MySQL（算子原文同行后写赢，指挥员编辑 diff 对比真相源）
    try:
        if not await update_coa(situation_id, structured):
            logger.warning("[coa] 方案回填未命中行 sid=%s（记录可能已被清理）", situation_id)
    except Exception:  # noqa: BLE001
        logger.warning("[coa] 方案回填失败 sid=%s（不影响下发）", situation_id, exc_info=True)

    # 6. 推送 coa_result 帧（算子六键原文；对话/自动入口也推，指挥端同步弹方案框）
    envelope = {
        "situationId": situation_id,
        "headline": headline,
        **structured,
        # source=generate：新生成帧 → 前端自动弹框
        "source": "generate",
    }
    if missing:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d missing=%s elapsed=%.2fs",
            situation_id, len(schemas), missing, time.monotonic() - t0,
        )
    else:
        logger.info(
            "[coa] 处置方案已生成下发 sid=%s targets=%d elapsed=%.2fs",
            situation_id, len(schemas), time.monotonic() - t0,
        )
    if not await _publish(envelope):
        logger.warning(
            "[coa] 方案帧推送失败（方案已回填 MySQL）sid=%s elapsed=%.2fs",
            situation_id, time.monotonic() - t0,
        )
    return summarize_plan(structured)


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败文案）。"""
    if not await _publish({"situationId": situation_id, "error": error}):
        logger.warning("[coa] error 帧推送失败 sid=%s", situation_id)


async def refresh_override_and_publish(situation_id: str) -> bool:
    """指挥员修改后方案回写后刷新指挥端：取整行 → override 帧 → 推 coa_result。

    供 PUT /api/v1/agent/situation/{sid}/coa 端点调用（写库由调用方完成
    update_coa_override，本函数只负责帧组装与推送）。override 载荷与算子
    方案同构（六键），帧取 override 六键 + source="override"（前端不重弹）。
    返回推送是否成功（False 仅 WARN，调用方仍返回 200——写库已成功）。
    """
    record = await get_coa_record(situation_id)
    if record is None:
        logger.warning("[coa] refresh_override 未命中行 sid=%s", situation_id)
        return False
    override = record.get("coa_override_json") or {}
    envelope = {
        "situationId": situation_id,
        "headline": (override.get("planText") or "")[:_HEADLINE_MAX] or None,
        "summary": override.get("summary"),
        "targetPlans": override.get("targetPlans"),
        "timeline": override.get("timeline"),
        "resourceUsage": override.get("resourceUsage"),
        "planText": override.get("planText"),
        # source=override：PUT 回写后的刷新帧 → 前端不重弹（用户刚主动关框）
        "source": "override",
    }
    return await _publish(envelope)
