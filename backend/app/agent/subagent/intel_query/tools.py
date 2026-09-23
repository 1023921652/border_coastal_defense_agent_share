"""route_to_intel_query 对外暴露的 @tool —— 主 agent 调用入口。

约束（与 emergency_response/tools.py 一致）：
- docstring 写清"何时调 / 不调用 / 参数含义"（主 agent 据此做工具选择）
- 异常返回字符串（不抛），让 agent 可继续处理
- 入口/出口/INFO 日志，异常/WARN 日志
"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.tools import tool

from app.agent.subagent.intel_query.exceptions import IntelQueryError
from app.agent.subagent.intel_query.service import ainvoke_intel_query

logger = logging.getLogger(__name__)


@tool
async def route_to_intel_query(
    query: str,
    context_hint: Optional[str] = None,
) -> str:
    """情报查询：目标 / 防区 / 设备 / 航迹 / 历史评估的只读数据查询。

    内层 agent 自主决定调哪个具体工具（query_target_by_id 等 12 个），
    返回结构化 markdown 数据。

    适用场景：
    - 按 ID 查目标："目标 1 的详情" → query="目标 1 详情" context_hint="target_id=1"
    - 按防区查目标："SEA_CORE_01 当前目标列表" → query="当前目标列表" context_hint="zone_code=SEA_CORE_01"
    - 按域/等级查："所有 high 威胁目标" → query="所有 high 威胁目标"
    - 航迹回放："T001 近 24 小时航迹" → query="近 24 小时航迹" context_hint="track_id=T001 time_iso=<ISO>"
    - 圆范围查："经度 120 纬度 30 半径 50km 内目标" → query="圆范围查询" context_hint="lon=120 lat=30 radius_km=50"
    - 防区/设备查询、设备状态历史、历史评估查询 等所有 B/C/D 段需求

    不适用场景：
    - 威胁评估（"评估目标 X 的威胁等级"）→ 用 route_to_threat_assessment
    - 应急响应（"目标 X 的应急预案"）→ 用 route_to_emergency_response
    - 文档检索（法规/预案/技术文档）→ 用 route_to_rag_search
    - 天气查询 → 用 route_to_weather

    参数：
        query: 自然语言查询内容（必填，描述要查什么）
        context_hint: 主 agent 已识别的参数线索（可选，格式 "key1=val1 key2=val2"）
                      常见 key：target_id / zone_code / track_id / domain / threat_level /
                                lon / lat / radius_km / time_iso

    返回：Markdown 数据表格。如查询无结果，返回"未发现相关数据"。
    """
    logger.info(
        "route_to_intel_query called: query=%.100s hint=%s",
        query, context_hint,
    )
    try:
        result_md = await ainvoke_intel_query(query, context_hint)
    except IntelQueryError as e:
        logger.warning(
            "intel query failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return f"⚠️ 情报查询失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_intel_query query=%.100s",
            query,
        )
        return f"⚠️ 情报查询失败 [IQ_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_intel_query done: query=%.100s (output len=%d)",
        query, len(result_md),
    )
    return result_md
