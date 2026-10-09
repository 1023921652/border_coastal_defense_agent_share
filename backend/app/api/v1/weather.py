"""和风天气 REST 接口。

挂载：/v1/weather/*
鉴权：CurrentUser（与 /v1/chat/completions 一致）
限流：rate_limit_qweather_per_min（默认 30/min）
缓存：Redis（10min 实时 / 5min 预警 / 30min 小时 / 1h 每日）

v3 defense 下线后 zone_code 查询路径（查 defense_zones 表取中心坐标）已删除，
全部端点仅支持经纬度直查，无 tenant 依赖。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query, Request

from app.agent.tool._shared.exceptions import (
    QWeatherError,
    TenantContextMissingError,
)
from app.agent.tool._shared.weather import (
    afetch_qweather_health,
    afetch_weather_alerts,
    afetch_weather_forecast,
    afetch_weather_now,
)
from app.auth.deps import CurrentUser
from app.core.config import settings
from app.core.rate_limit import limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/weather", tags=["weather"])

_RATE = f"{settings.rate_limit_qweather_per_min}/minute"


def _raise_qw(e: QWeatherError) -> None:
    raise HTTPException(
        status_code=e.status,
        detail={"code": e.code, "message": str(e)},
    )


def _check_coords(lon: float, lat: float) -> None:
    if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "bad_request",
                "message": f"coords out of range: lon={lon} lat={lat}",
            },
        )


@router.get("/health")
async def weather_health(ctx: CurrentUser):
    """探活：调北京坐标验证 API key + 网络。不缓存不重试。"""
    ok = await afetch_qweather_health()
    return {"healthy": ok, "base_url": settings.qweather_base_url}


@router.get("/now")
@limiter.limit(_RATE)
async def weather_now(
    request: Request,
    ctx: CurrentUser,
    lon: float = Query(..., description="经度 -180~180"),
    lat: float = Query(..., description="纬度 -90~90"),
):
    """实时天气（按经纬度）。"""
    _check_coords(lon, lat)
    try:
        data = await afetch_weather_now(lon, lat)
    except TenantContextMissingError as e:
        logger.exception("[weather/now] tenant ctx missing: %s", e)
        raise HTTPException(
            status_code=500, detail={"code": e.code, "message": str(e)}
        )
    except QWeatherError as e:
        _raise_qw(e)
    return data


@router.get("/forecast")
@limiter.limit(_RATE)
async def weather_forecast(
    request: Request,
    ctx: CurrentUser,
    lon: float = Query(..., description="经度 -180~180"),
    lat: float = Query(..., description="纬度 -90~90"),
    kind: str = Query("daily", pattern="^(minutely|hourly|daily)$"),
):
    """范围预报。"""
    _check_coords(lon, lat)
    try:
        data = await afetch_weather_forecast(lon, lat, kind)
    except TenantContextMissingError as e:
        raise HTTPException(
            status_code=500, detail={"code": e.code, "message": str(e)}
        )
    except QWeatherError as e:
        _raise_qw(e)
    return data


@router.get("/alerts")
@limiter.limit(_RATE)
async def weather_alerts(
    request: Request,
    ctx: CurrentUser,
    lon: float = Query(..., description="经度 -180~180"),
    lat: float = Query(..., description="纬度 -90~90"),
):
    """气象灾害预警（按经纬度）。"""
    _check_coords(lon, lat)
    try:
        data = await afetch_weather_alerts(lon, lat)
    except TenantContextMissingError as e:
        raise HTTPException(
            status_code=500, detail={"code": e.code, "message": str(e)}
        )
    except QWeatherError as e:
        _raise_qw(e)
    return data
