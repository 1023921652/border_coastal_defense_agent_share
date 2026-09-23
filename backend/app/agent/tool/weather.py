"""天气查询 @tool。

主 agent 通过 system_prompt 识别意图：
- 显式问天气 → 选 query_weather_by_latlon / _by_zone / _forecast / _alerts
- 问任何防区相关问题（目标 / 设备 / 威胁 / 态势 / 应急） → 主动并行调 query_weather_by_zone

异常降级：所有 QWeatherError 在 @tool 内吞为字符串「⚠️ ...」，
agent 收到字符串时知道天气段缺失，但可继续基于业务 tool 回复。
TenantContextMissingError 系统 bug，re-raise 不吞（在 with_tenant_context 包裹后不应触发）。
"""
from __future__ import annotations

import logging
from typing import Literal, Optional

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import (
    NotFoundError,
    QWeatherError,
    TenantContextMissingError,
)
from app.agent.tool._shared.weather import (
    afetch_weather_alerts,
    afetch_weather_by_zone,
    afetch_weather_forecast,
    afetch_weather_now,
)

logger = logging.getLogger(__name__)


# ============ 格式化（@tool 返 markdown 字符串给 LLM） ============

def _format_now(d: dict) -> str:
    """格式化实时天气 payload。"""
    now = d.get("now", {}) or {}
    return (
        f"**实时天气**（更新于 {d.get('updateTime', 'N/A')}）\n"
        f"- 温度：{now.get('temp', 'N/A')}°C（体感 {now.get('feelsLike', 'N/A')}°C）\n"
        f"- 天气：{now.get('text', 'N/A')}\n"
        f"- 湿度：{now.get('humidity', 'N/A')}%\n"
        f"- 风：{now.get('windDir', 'N/A')} {now.get('windScale', 'N/A')}级 "
        f"（{now.get('windSpeed', 'N/A')}km/h）\n"
        f"- 能见度：{now.get('vis', 'N/A')}km\n"
        f"- 降水：{now.get('precip', 'N/A')}mm\n"
        f"- 气压：{now.get('pressure', 'N/A')}hPa"
    )


def _format_forecast(d: dict, kind: str) -> str:
    """格式化预报 payload（minutely / hourly / daily）。"""
    if kind == "minutely":
        minutely = d.get("minutely", []) or []
        summary = d.get("summary", "N/A")
        lines = [f"**分钟级降水预报**（{d.get('updateTime', 'N/A')}）", f"- 概述：{summary}"]
        for m in minutely[:30]:  # 前 30 分钟
            lines.append(f"  {m.get('fxTime', 'N/A')}: {m.get('text', '?')} {m.get('precip', '?')}mm")
        return "\n".join(lines)
    if kind == "hourly":
        hourly = d.get("hourly", []) or []
        lines = [f"**24 小时预报**（{d.get('updateTime', 'N/A')}）"]
        for h in hourly[:12]:
            lines.append(
                f"- {h.get('fxTime', 'N/A')}: "
                f"{h.get('text', 'N/A')} "
                f"温度 {h.get('temp', 'N/A')}°C "
                f"风 {h.get('windDir', 'N/A')} {h.get('windScale', 'N/A')}级 "
                f"能见度 {h.get('vis', 'N/A')}km "
                f"降水概率 {h.get('pop', 'N/A')}%"
            )
        return "\n".join(lines)
    # daily
    daily = d.get("daily", []) or []
    lines = [f"**7 天每日预报**（{d.get('updateTime', 'N/A')}）"]
    for day in daily:
        lines.append(
            f"- {day.get('fxDate', 'N/A')}: "
            f"{day.get('textDay', 'N/A')}/{day.get('textNight', 'N/A')} "
            f"{day.get('tempMin', 'N/A')}~{day.get('tempMax', 'N/A')}°C "
            f"风 {day.get('windDirDay', 'N/A')} {day.get('windScaleDay', 'N/A')}级 "
            f"降水量 {day.get('precip', 'N/A')}mm"
        )
    return "\n".join(lines)


def _format_alerts(d: dict) -> str:
    """格式化灾害预警。"""
    warnings = d.get("warning", []) or []
    if not warnings:
        return "**当前无气象灾害预警**"
    lines = [f"**气象灾害预警**（共 {len(warnings)} 条，更新于 {d.get('updateTime', 'N/A')}）"]
    for w in warnings:
        lines.append(
            f"- [{w.get('typeName', 'N/A')}] {w.get('title', 'N/A')}\n"
            f"  等级：{w.get('level', 'N/A')}（{w.get('severity', 'N/A')}）\n"
            f"  时间：{w.get('startTime', 'N/A')} ~ {w.get('endTime', 'N/A')}\n"
            f"  详情：{w.get('text', 'N/A')[:300]}"
        )
    return "\n".join(lines)


# ============ 4 个 @tool ============

@tool
async def query_weather_by_latlon(lon: float, lat: float) -> str:
    """按经纬度查实时天气（温度 / 湿度 / 风 / 能见度 / 降水）。

    适用：用户给出明确经纬度，或某坐标点的实时气象查询。
    参数：
      lon: 经度 [-180, 180]
      lat: 纬度 [-90, 90]
    """
    logger.info("query_weather_by_latlon: lon=%s lat=%s", lon, lat)
    if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        return f"⚠️ 坐标越界：lon={lon} lat={lat}"
    try:
        data = await afetch_weather_now(lon, lat)
    except TenantContextMissingError:
        raise  # 系统 bug，透传
    except QWeatherError as e:
        logger.warning("[weather] now(latlon) failed: %s", e)
        return f"⚠️ 天气查询失败 [{e.code}]"
    except Exception:
        logger.exception("[weather] now(latlon) unexpected")
        return "⚠️ 天气查询异常"
    return _format_now(data)


@tool
async def query_weather_by_zone(zone_code: str) -> str:
    """按防区编码查实时天气（核心工具）。

    何时调用（重要）：
    1. 用户显式问某防区天气时
    2. 用户问任何防区相关问题（目标 / 设备 / 威胁 / 态势 / 应急）时，**主动并行**调用此工具
       拿气象上下文（能见度影响光电识别、风速影响船只航行等）
    3. zone_code 未知时先调 query_all_zones 查

    参数：
      zone_code: 防区编码，如 SEA_CORE_01 / AIR_CORE_02 / BORDER_WARN_03
    """
    logger.info("query_weather_by_zone: zone_code=%s", zone_code)
    try:
        data = await afetch_weather_by_zone(zone_code)
    except TenantContextMissingError:
        raise  # 系统 bug，透传
    except NotFoundError:
        return f"⚠️ 防区 {zone_code} 不存在"
    except QWeatherError as e:
        logger.warning("[weather] now(zone) failed: %s", e)
        return f"⚠️ 防区 {zone_code} 天气查询失败 [{e.code}]"
    except Exception:
        logger.exception("[weather] now(zone) unexpected")
        return f"⚠️ 防区 {zone_code} 天气查询异常"
    weather = data.get("weather", {}) or {}
    return f"**防区 {zone_code} 实时天气**\n\n" + _format_now(weather)


@tool
async def query_weather_forecast(
    lon: float,
    lat: float,
    kind: Literal["minutely", "hourly", "daily"] = "daily",
) -> str:
    """范围预报。

    参数：
      lon, lat: 经纬度
      kind: minutely=分钟级降水（未来 2h）/ hourly=24 小时 / daily=7 天（默认）
    """
    logger.info("query_weather_forecast: lon=%s lat=%s kind=%s", lon, lat, kind)
    if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        return f"⚠️ 坐标越界：lon={lon} lat={lat}"
    try:
        data = await afetch_weather_forecast(lon, lat, kind)
    except TenantContextMissingError:
        raise
    except QWeatherError as e:
        logger.warning("[weather] forecast failed: %s", e)
        return f"⚠️ 预报查询失败 [{e.code}]"
    except Exception:
        logger.exception("[weather] forecast unexpected")
        return "⚠️ 预报查询异常"
    return _format_forecast(data, kind)


@tool
async def query_weather_alerts(
    zone_code: Optional[str] = None,
    lon: Optional[float] = None,
    lat: Optional[float] = None,
) -> str:
    """查询气象灾害预警（台风 / 暴雨 / 大风 / 雷电等）。

    参数（二选一，zone_code 优先）：
      zone_code: 防区编码（推荐，自动取中心坐标）
      lon, lat: 经纬度
    """
    logger.info(
        "query_weather_alerts: zone_code=%s lon=%s lat=%s", zone_code, lon, lat
    )
    try:
        if zone_code:
            # 复用 zone → 坐标 → alerts 路径（带 tenant 过滤 + 缓存）
            from app.agent.tool._shared.repository import afetch_zone_by_code

            zone = await afetch_zone_by_code(zone_code)  # NotFoundError 透传到下面 except
            alerts = await afetch_weather_alerts(
                float(zone.center_lon), float(zone.center_lat)
            )
        elif lon is not None and lat is not None:
            if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
                return f"⚠️ 坐标越界：lon={lon} lat={lat}"
            alerts = await afetch_weather_alerts(lon, lat)
        else:
            return "⚠️ 必须提供 zone_code 或 lon+lat"
    except TenantContextMissingError:
        raise
    except NotFoundError:
        return f"⚠️ 防区 {zone_code} 不存在"
    except QWeatherError as e:
        logger.warning("[weather] alerts failed: %s", e)
        return f"⚠️ 预警查询失败 [{e.code}]"
    except Exception:
        logger.exception("[weather] alerts unexpected")
        return "⚠️ 预警查询异常"
    return _format_alerts(alerts)
