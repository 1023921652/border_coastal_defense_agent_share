"""coa_agent 工具层：generate_coa（智能体内部算子）+ route_to_coa（主控侧路由）。

import 约定（断环）：agent.py 顶部 import 本模块的 generate_coa；route_to_coa
依赖 service.generate_and_dispatch，而 service 又依赖 agent.invoke_coa_agent
（tools→service→agent→tools 三角环）——route_to_coa 函数体内**延迟 import**
service，模块顶层不 import，环即断。
"""
from __future__ import annotations

import json
import logging

from langchain_core.tools import tool

from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.tool._shared.operators import af_coa_card

logger = logging.getLogger(__name__)

_BRIEF_KEYS = ("situation_id", "priority", "headline", "global_index", "targets")


def _render_coa(result: dict) -> str:
    """算子结果 → markdown（三段结构，与作答铁律同构）。"""
    lines = ["## 全局行动"]
    lines.extend(f"- {a}" for a in result.get("overall") or [])
    per = result.get("per_target") or []
    if per:
        lines.append("")
        lines.append("## 分目标处置")
        for p in per:
            lines.append(f"### {p.get('target_id')}")
            lines.extend(f"- {a}" for a in p.get("actions") or [])
            for c in p.get("constraints") or []:
                lines.append(f"- 约束：{c}")
    lines.append("")
    lines.append("## 处置约束")
    lines.extend(f"- {c}" for c in result.get("constraints") or [])
    return "\n".join(lines)


@tool
async def generate_coa(card_brief: str) -> str:
    """方案生成算子：按态势摘要（JSON 串）返回确定性处置方案（markdown）。

    card_brief 必须用消息中给出的「处置方案算子输入」JSON 原样传递，字段：
    situation_id / priority / headline / global_index / targets。

    Returns:
        三段结构 markdown（全局行动 / 分目标处置 / 处置约束），
        或 ⚠️ 开头的失败说明（算子不可达 / 输入不合法）。
    """
    try:
        brief = json.loads(card_brief)
        if not isinstance(brief, dict) or any(k not in brief for k in _BRIEF_KEYS):
            return "⚠️ 方案算子输入不合法：缺少必要字段（situation_id/priority/headline/global_index/targets）"
    except (json.JSONDecodeError, TypeError):
        return "⚠️ 方案算子输入不是合法 JSON，请原样传递消息中给出的算子输入"

    try:
        result = await af_coa_card(brief)
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.warning("[coa-tool] 方案算子不可达 sid=%s: %r", brief.get("situation_id"), e)
        return f"⚠️ 方案算子不可达（{type(e).__name__}），本次无法生成规则方案，请如实告知值班员"

    return _render_coa(result)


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
