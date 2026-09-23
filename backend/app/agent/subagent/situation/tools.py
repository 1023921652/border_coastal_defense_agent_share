"""route_to_situation 对外暴露的 @tool —— 主 agent 调用入口。

约束（与 intel_query/tools.py 一致）：
- docstring 写清"何时调 / 不调用 / 参数含义"（主 agent 据此做工具选择）
- 异常返回字符串（不抛），让 agent 可继续处理
- 入口/出口/INFO 日志，异常/WARN 日志
"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.tools import tool

from app.agent.subagent.situation.exceptions import SituationError
from app.agent.subagent.situation.service import ainvoke_situation

logger = logging.getLogger(__name__)


@tool
async def route_to_situation(
    query: str,
    context_hint: Optional[str] = None,
) -> str:
    """态势聚合查询：全域/分域/分防区目标总数 + 威胁分布 + 设备在线率 + 异常目标 + 周期对比。

    内层 agent 自主决定调哪个聚合工具（query_situation_summary 等 6 个），
    返回结构化 markdown 数据。

    适用场景（一次拿全量聚合，**不要**用此工具拉单条记录）：
    - 全域/分域/分防区态势：「全域态势概况」「海上目标多少」
      → query="全域态势概况" context_hint="domain=vessel" 或 "zone_code=SEA_CORE_01"
    - 三域对比：「海上空中陆地各多少目标」 → query="三域目标数量对比"
    - 异常目标：「最近 24 小时异常目标」
      → query="异常目标清单" context_hint="since_hours=24"
    - 威胁汇总：「今日预警统计」「高威胁目标多少」
      → query="近 24h 威胁汇总" context_hint="since_hours=24 level=high"
    - 设备状态：「设备在线率」「设备故障情况」 → query="设备状态汇总"
    - 周期对比：「今日 vs 昨天」「近期目标变化」
      → query="目标活动对比" context_hint="days=1"

    不适用场景：
    - 单目标/单防区/单设备详情查询（"目标 1 的详情"）→ 用 route_to_intel_query
    - 威胁评估（"评估目标 X 的威胁等级"）→ 用 route_to_threat_assessment
    - 应急响应（"目标 X 的应急预案"）→ 用 route_to_emergency_response
    - 文档检索（法规/预案/技术文档）→ 用 route_to_rag_search
    - 天气查询 → 用 route_to_weather

    参数：
        query: 自然语言查询内容（必填）
        context_hint: 主 agent 已识别的参数线索（可选，格式 "key1=val1 key2=val2"）
                      常见 key：domain（vessel/air/border） / zone_code / since_hours / level / days

    返回：Markdown 数据表格。如查询无结果，返回"暂无数据"。
    """
    logger.info(
        "route_to_situation called: query=%.100s hint=%s",
        query, context_hint,
    )
    try:
        result_md = await ainvoke_situation(query, context_hint)
    except SituationError as e:
        logger.warning(
            "situation failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return (
            f"⚠️ 态势聚合失败 [{e.error_code}]：{e.user_msg}"
            f"（{e.detail or '无详情'}）"
        )
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_situation query=%.100s",
            query,
        )
        return f"⚠️ 态势聚合失败 [SIT_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_situation done: query=%.100s (output len=%d)",
        query, len(result_md),
    )
    return result_md
