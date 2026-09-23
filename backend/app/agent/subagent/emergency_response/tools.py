"""应急响应子代理对外暴露的 @tool —— 主 agent 调用入口。

约束（与 threat_assessment/tools.py 一致）：
- docstring 写清"何时调 / 不调用 / 参数含义"（主 agent 据此做工具选择）
- 异常返回字符串（不抛），让 agent 可继续处理
"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.tools import tool

from app.agent.subagent.emergency_response.exceptions import (
    EmergencyResponseError,
)
from app.agent.subagent.emergency_response.service import (
    ainvoke_emergency_response,
)

logger = logging.getLogger(__name__)


@tool
async def route_to_emergency_response(
    target_ids: Optional[list[int]] = None,
    zone_codes: Optional[list[str]] = None,
    assessment_id: Optional[int] = None,
    scenario: Optional[str] = None,
) -> str:
    """应急响应：根据多种威胁上下文载体（目标/防区/评估任意组合）+ 场景，
    从应急预案知识库检索匹配预案，输出处置建议（态势研判/匹配条款/资源调配/上报路径）。

    内层 agent 会基于预注入的上下文 + 自主补查（可调主 agent 全部公共查询工具）
    + 多路 RAG 检索，输出综合方案。主 agent 收到后还需做合理性评估再输出。

    适用场景：
    - 单目标："目标 X 的应急响应" → target_ids=[X]
    - 多目标："目标 X 和 Y 的应急响应" / "目标群 ..." → target_ids=[X,Y]
    - 单防区："X 防区的应急响应" → zone_codes=[X]
    - 多防区："X、Y 防区协同应急响应" → zone_codes=[X,Y]
    - 评估记录："评估 #N 的应急响应" / "刚评估的目标 ..."（已知 assessment_id）→ assessment_id=N
    - 任意组合可叠加 scenario（"已突破核心区""高速抵近""低置信度"等场景描述）

    不适用场景：
    - 通用军事常识问答（不需要载体）→ 直接对话
    - 威胁等级研判 → 用 route_to_threat_assessment
    - 单纯情报查询（位置/类型）→ 用 query_target_by_id / query_targets_by_zone

    参数：
        target_ids: 目标 ID 列表（可选，如 [1] 或 [1,2,3]）
        zone_codes: 防区编码列表（可选，如 ["SEA_CORE_01"]）
        assessment_id: 威胁评估记录主键（可选）
        scenario: 场景描述（可选，叠加在任何载体上）

    约束：target_ids / zone_codes / assessment_id 至少一个非空。

    返回：Markdown 应急响应方案报告（评估前原始版本，主 agent 会做合理性评估）
    """
    logger.info(
        "route_to_emergency_response called: targets=%s zones=%s assessment=%s scenario=%s",
        target_ids, zone_codes, assessment_id, scenario,
    )
    try:
        report_md = await ainvoke_emergency_response(
            target_ids, zone_codes, assessment_id, scenario
        )
    except EmergencyResponseError as e:
        logger.warning(
            "emergency response failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return f"⚠️ 应急响应失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_emergency_response targets=%s zones=%s assessment=%s",
            target_ids, zone_codes, assessment_id,
        )
        return f"⚠️ 应急响应失败 [ER_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_emergency_response done: targets=%s zones=%s assessment=%s (output len=%d)",
        target_ids, zone_codes, assessment_id, len(report_md),
    )
    return report_md
