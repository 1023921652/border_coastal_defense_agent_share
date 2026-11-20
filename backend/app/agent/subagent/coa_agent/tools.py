"""coa_agent 工具层：route_to_coa（主控侧路由）。

import 约定（断环）：route_to_coa 依赖 service.generate_and_dispatch，
函数体内**延迟 import** service，模块顶层不 import，环即断。

generate_coa @tool 已随 V1.0 契约退役（LLM 润色链删除——coa-request
直推算子方案原文，无智能体环节）；算子调用链在 service._generate。
"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.subagent.coa_agent.exceptions import CoaAgentError

logger = logging.getLogger(__name__)


@tool
async def route_to_coa(
    targets: list[str], suggestion: str = "", constraints: str = ""
) -> str:
    """处置方案生成：凭目标 uuid 列表调方案生成算子，生成处置方案并推送指挥端。

    适用场景：值班员要求生成处置方案——「给 T-17 出方案」「对这几个目标
    生成处置方案」。目标 uuid 见研判卡片目标列表、研判流水条目或对话
    历史中的 [海防研判] 记录。

    Args:
        targets: 目标 uuid 列表（如 ["T-17", "T-21"]，至少一个）。
        suggestion: 值班员口头处置指令（可选，如「派艇前出查证，保持 500 米安全距离」）；
            以纯文本追加段并入方案文本。值班员未给出具体指令则不传。
        constraints: 值班员口头处置约束（可选，如「夜间不开探照灯」）；同样以
            纯文本追加段并入方案文本。值班员未给出约束则不传。

    返回：处置方案生成结果短摘要（同时指挥端会弹出方案框），或 ⚠️ 失败说明。
    """
    # 延迟 import 断环（见模块 docstring）
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    cleaned = [t.strip() for t in targets if t and t.strip()]
    if not cleaned:
        return "⚠️ 未给出目标 uuid，无法生成处置方案（目标见研判卡片目标列表）"

    logger.info(
        "route_to_coa called: targets=%s suggestion=%d字 constraints=%d字",
        cleaned, len(suggestion), len(constraints),
    )
    try:
        result = await generate_and_dispatch(cleaned, suggestion, constraints)
    except CoaAgentError as e:
        logger.warning("coa failed: code=%s detail=%s", e.error_code, e.detail)
        return f"⚠️ 处置方案生成失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in route_to_coa")
        return f"⚠️ 处置方案生成失败 [C_UNKNOWN]：{type(e).__name__}: {e}"
    if result.startswith("⚠️"):
        return result
    return f"[处置方案已生成 · 目标 {','.join(cleaned)}] {result}"
