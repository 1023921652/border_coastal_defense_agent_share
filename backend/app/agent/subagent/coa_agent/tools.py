"""coa_agent 工具层：generate_coa（智能体内部算子）+ route_to_coa（主控侧路由）。

import 约定（断环）：agent.py 顶部 import 本模块的 generate_coa；route_to_coa
依赖 service.generate_and_dispatch，而 service 又依赖 agent.invoke_coa_agent
（tools→service→agent→tools 三角环）——route_to_coa 函数体内**延迟 import**
service，模块顶层不 import，环即断。

generate_coa（generate_defense_plan 适配）：查态势卡 → 按卡内 targets 重建航迹
窗口目标（build_target_schema）→ 先跑 assess_situation 拿逐目标意图/威胁
（链式回灌：plan 与研判链结论口径一致）→ 调防御方案生成算子（想定 +
知识库由 backend 常量传入，operator 无状态）→ 返回**结构化底稿 JSON**
（summary/target_plans/timeline/resource_usage，plan_text 不再返回——
LLM 直接在结构化底稿上调整）。
值班员指令/约束不进算子（契约无此参数）——由 LLM 拿底稿后在智能体层
结合指令/约束调整（见 prompts.py）。
"""
from __future__ import annotations

import json
import logging

from langchain_core.tools import tool

from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.c2.client import aget_knowledge, aget_scenario
from app.agent.tool._shared.operators import (
    af_assess_situation,
    af_plan_generation,
    build_target_schema,
)
from app.situation.repository import get_card_by_uuid

logger = logging.getLogger(__name__)


@tool
async def generate_coa(situation_id: str) -> str:
    """方案生成算子（generate_defense_plan）：按态势 id 从航迹时间窗重建目标，
    调用包线时序 + 软硬杀伤分层梯次算子，返回确定性处置方案**结构化底稿 JSON**。

    底稿含 summary / target_plans（逐目标 soft_kill 单条 + intercept_layers
    梯次 + actions）/ timeline / resource_usage（弹药审计），装备分配由
    规则算子确定，作为智能体结合值班员指令/约束调整的基础。

    Args:
        situation_id: 态势 id（态势摘要中 [态势 N] 的 N，原样传递）。

    Returns:
        结构化底稿 JSON 字符串，或 ⚠️ 开头的失败说明（态势不存在 /
        航迹窗口过期 / 算子不可达）。
    """
    try:
        card = await get_card_by_uuid(situation_id)
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.warning("[coa-tool] 态势查询失败 sid=%s: %r", situation_id, e)
        return f"⚠️ 态势 {situation_id} 记录查询失败（{type(e).__name__}），请如实告知值班员"
    if card is None:
        return f"⚠️ 态势 {situation_id} 不存在或已过期，请与值班员核对态势 id"

    tids = [t.get("tid") for t in card.get("targets") or [] if t.get("tid")]
    if not tids:
        return f"⚠️ 态势 {situation_id} 卡片无关联目标，无法生成方案"

    # 重建窗口目标：窗口过期（<2 点）的目标不参与本轮方案
    schemas = []
    missing = []
    for tid in tids:
        schema = await build_target_schema(tid)
        if schema is None:
            missing.append(tid)
        else:
            schemas.append(schema)
    if not schemas:
        return (
            f"⚠️ 态势 {situation_id} 的目标航迹窗口已过期"
            f"（{','.join(missing)}），无法重建算子输入；"
            "请告知值班员待目标恢复上报后重新生成"
        )

    try:
        scenario = await aget_scenario()
        # 链式回灌：先跑态势算子拿逐目标意图/威胁，plan 消费同一份结论
        # （失败降级为不回灌——plan 内部自算，链路不断）
        intent_results = threat_results = None
        try:
            sit = await af_assess_situation(schemas, scenario)
            summaries = sit.get("target_summaries") or []
            intent_results = {
                s["tid"]: s["intent"] for s in summaries if s.get("tid") and s.get("intent")
            }
            threat_results = {
                s["tid"]: s["threat"] for s in summaries if s.get("tid") and s.get("threat")
            }
        except Exception as e:  # noqa: BLE001 —— 回灌是增强不是前置条件
            logger.warning("[coa-tool] 态势回灌降级（plan 内部自算）sid=%s: %r", situation_id, e)
        r = await af_plan_generation(
            schemas, scenario, await aget_knowledge(), intent_results, threat_results
        )
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.warning("[coa-tool] 方案算子不可达 sid=%s: %r", situation_id, e)
        return f"⚠️ 方案算子不可达（{type(e).__name__}），本次无法生成规则方案，请如实告知值班员"

    payload = {k: r.get(k) for k in ("summary", "target_plans", "timeline", "resource_usage")}
    if not payload.get("target_plans"):
        return "⚠️ 方案算子未返回逐目标方案，请如实告知值班员"
    draft = json.dumps(payload, ensure_ascii=False)
    if missing:
        return (
            f"（注意：{','.join(missing)} 航迹窗口已过期未参与本轮方案，"
            f"方案仅覆盖在窗目标）\n\n{draft}"
        )
    return draft


@tool
async def route_to_coa(
    situation_id: str, suggestion: str = "", constraints: str = ""
) -> str:
    """处置方案生成：凭态势 id 调方案生成智能体，对指定研判态势生成处置方案。

    适用场景：值班员要求对某态势生成处置方案——「给态势 37 生成方案」
    「态势 42 怎么处置」。态势 id 为 1~999 纯数字，见 P0/P1 卡片头部、
    研判流水条目或对话历史中的 [海防研判] 记录。

    Args:
        situation_id: 态势 id 原样传递（1~999 纯数字，如 37）。
        suggestion: 值班员口头处置指令（可选，如「派艇前出查证，保持 500 米安全距离」）；
            生成方案时须采纳体现。值班员未给出具体指令则不传。
        constraints: 值班员口头处置约束（可选，如「夜间不开探照灯」）；生成方案时
            必须严格遵守。值班员未给出约束则不传。

    返回：处置方案 markdown（同时指控大屏会弹出方案卡），或 ⚠️ 失败说明。
    """
    # 延迟 import 断三角环（见模块 docstring）
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    logger.info(
        "route_to_coa called: sid=%s suggestion=%d字 constraints=%d字",
        situation_id, len(suggestion), len(constraints),
    )
    try:
        result = await generate_and_dispatch(situation_id, suggestion, constraints)
    except CoaAgentError as e:
        logger.warning("coa failed: code=%s detail=%s", e.error_code, e.detail)
        return f"⚠️ 处置方案生成失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in route_to_coa")
        return f"⚠️ 处置方案生成失败 [C_UNKNOWN]：{type(e).__name__}: {e}"
    if result.startswith("⚠️"):
        return result
    return f"[处置方案已生成 · 态势 {situation_id}]\n\n{result}"
