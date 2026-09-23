"""route_to_weather 对外暴露的 @tool —— 主 agent 调用入口。"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.tools import tool

from app.agent.subagent.weather.exceptions import WeatherError
from app.agent.subagent.weather.service import ainvoke_weather

logger = logging.getLogger(__name__)


@tool
async def route_to_weather(
    request: str,
    kind: Optional[str] = None,
) -> str:
    """天气查询：实时天气 / 范围预报 / 气象灾害预警。

    内层 agent 自主决定调哪个具体工具（query_weather_by_latlon 等 4 个），
    返回 markdown 数据 + 业务影响评估。

    适用场景：
    - 防区当前天气："SEA_CORE_01 当前天气" → request="SEA_CORE_01 当前天气" kind="current"
    - 经纬度实时天气："经度 120 纬度 30 天气" → request="经度 120 纬度 30 天气" kind="current"
    - 范围预报："SEA_CORE_01 未来 24 小时预报" → request="未来 24 小时预报" kind="forecast"
    - 分钟级降水："SEA_CORE_01 分钟级降水" → request="分钟级降水" kind="forecast"
    - 气象灾害预警："SEA_CORE_01 台风预警" → request="台风预警" kind="alerts"
    - 任意"天气/预报/预警/温度/风速/能见度"等天气相关问题

    不适用场景：
    - 情报查询（目标/防区/设备）→ route_to_intel_query
    - 文档检索 → route_to_rag_search
    - 兜底对话（身份询问/闲聊/开发中功能）→ 主 agent 自处理，不走本工具
    - 城市名查询（"北京天气"）→ inner agent 会反问用户提供防区编码或经纬度

    参数：
        request: 自然语言天气查询请求（必填）
        kind: 查询类型提示（可选，"current" / "forecast" / "alerts" / None）
              None 时 inner agent 自主判断

    返回：Markdown 天气数据 + 业务影响评估（≤3 行）。
    """
    logger.info(
        "route_to_weather called: request=%.100s kind=%s",
        request, kind,
    )
    try:
        result_md = await ainvoke_weather(request, kind)
    except WeatherError as e:
        logger.warning(
            "weather query failed: code=%s detail=%s",
            e.error_code, e.detail,
        )
        return f"⚠️ 天气查询失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:
        logger.exception(
            "unexpected error in route_to_weather request=%.100s",
            request,
        )
        return f"⚠️ 天气查询失败 [W_UNKNOWN]：{type(e).__name__}: {e}"

    logger.info(
        "route_to_weather done: request=%.100s (output len=%d)",
        request, len(result_md),
    )
    return result_md
