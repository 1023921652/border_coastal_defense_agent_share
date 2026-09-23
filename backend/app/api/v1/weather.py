"""和风天气 REST 接口。

挂载：/v1/weather/*
鉴权：CurrentUser（与 /v1/chat/completions 一致）
限流：rate_limit_qweather_per_min（默认 30/min）
缓存：Redis（10min 实时 / 5min 预警 / 30min 小时 / 1h 每日）

注意：本路由的 tenant 隔离体现在「按 zone_code 查询」路径——afetch_zone_by_code
内部强制读 tenant_id_ctx_var。本路由入口通过 Depends(get_current_user) 拿 ctx 后，
需要把 tenant_id 注入 contextvar 才能调 afetch_weather_by_zone。这里用
with_tenant_context 包裹；其余 lon/lat 直查路径无 tenant 依赖。
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from app.agent.tool._shared.exceptions import (
    NotFoundError,
    QWeatherError,
    TenantContextMissingError,
)
from app.agent.tool._shared.repository import afetch_zone_by_code
from app.agent.tool._shared.weather import (
    afetch_qweather_health,
    afetch_weather_alerts,
    afetch_weather_by_zone,
    afetch_weather_forecast,
    afetch_weather_now,
)
from app.auth.deps import CurrentUser
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.tenant import with_tenant_context

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/weather", tags=["weather"])

_RATE = f"{settings.rate_limit_qweather_per_min}/minute"


def _raise_qw(e: QWeatherError) -> None:
    raise HTTPException(
        status_code=e.status,
        detail={"code": e.code, "message": str(e)},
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
    lon: Optional[float] = Query(None, description="经度 -180~180"),
    lat: Optional[float] = Query(None, description="纬度 -90~90"),
    zone_code: Optional[str] = Query(
        None, description="防区编码（与 lon/lat 二选一，zone_code 优先）"
    ),
):
    """实时天气。zone_code 优先于 lon/lat。"""
    try:
        if zone_code:
            async with with_tenant_context(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                scopes=list(ctx.scopes),
            ):
                data = await afetch_weather_by_zone(zone_code)
        elif lon is not None and lat is not None:
            if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "bad_request",
                        "message": f"coords out of range: lon={lon} lat={lat}",
                    },
                )
            data = await afetch_weather_now(lon, lat)
        else:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "bad_request",
                    "message": "must provide zone_code or lon+lat",
                },
            )
    except TenantContextMissingError as e:
        logger.exception("[weather/now] tenant ctx missing: %s", e)
        raise HTTPException(
            status_code=500, detail={"code": e.code, "message": str(e)}
        )
    except NotFoundError as e:
        raise HTTPException(
            status_code=404,
            detail={"code": "zone_not_found", "message": str(e)},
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
    if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "bad_request",
                "message": f"coords out of range: lon={lon} lat={lat}",
            },
        )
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
    lon: Optional[float] = None,
    lat: Optional[float] = None,
    zone_code: Optional[str] = Query(
        None, description="防区编码（与 lon/lat 二选一，zone_code 优先）"
    ),
):
    """气象灾害预警。zone_code 优先。"""
    try:
        if zone_code:
            async with with_tenant_context(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                scopes=list(ctx.scopes),
            ):
                zone = await afetch_zone_by_code(zone_code)  # NotFound 透传
                data = await afetch_weather_alerts(
                    float(zone.center_lon), float(zone.center_lat)
                )
        elif lon is not None and lat is not None:
            if not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "bad_request",
                        "message": f"coords out of range: lon={lon} lat={lat}",
                    },
                )
            data = await afetch_weather_alerts(lon, lat)
        else:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "bad_request",
                    "message": "must provide zone_code or lon+lat",
                },
            )
    except TenantContextMissingError as e:
        raise HTTPException(
            status_code=500, detail={"code": e.code, "message": str(e)}
        )
    except NotFoundError as e:
        raise HTTPException(
            status_code=404,
            detail={"code": "zone_not_found", "message": str(e)},
        )
    except QWeatherError as e:
        _raise_qw(e)
    return data
