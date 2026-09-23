"""和风天气 HTTP client + 业务函数。

设计要点：
- httpx.AsyncClient 模块级单例（HTTP/2 连接复用 + DNS 缓存）
- 鉴权走 X-QW-Api-Key header（比 query 参数安全，避免 access log 泄露）
- 重试：网络错 / 5xx / 429，指数退避；4xx 立即放弃
- 缓存：Redis str_redis_client，按 (endpoint, lon, lat) 截断到 .4f 精度（约 11m）
- 慢调用日志：> 80% timeout 阈值时 WARNING
- 关闭：lifespan 末尾调 close_qweather_client

location 参数顺序（重要）：和风要求 "经度,纬度"，本模块 _loc() 显式拼接。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

import httpx

from app.agent.tool._shared.exceptions import (
    QWeatherAuthError,
    QWeatherClientError,
    QWeatherNotFoundError,
    QWeatherQuotaError,
    QWeatherServerError,
    QWeatherTimeoutError,
)
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()


async def get_qweather_client() -> httpx.AsyncClient:
    """双检锁单例。event loop 绑定（与 AsyncMilvusClient 同性质）。"""
    global _client
    if _client is not None and not _client.is_closed:
        return _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            logger.info(
                "creating httpx.AsyncClient for qweather: %s",
                settings.qweather_base_url,
            )
            _client = httpx.AsyncClient(
                base_url=settings.qweather_base_url,
                timeout=httpx.Timeout(
                    connect=settings.qweather_connect_timeout_sec,
                    read=settings.qweather_request_timeout_sec,
                    write=settings.qweather_connect_timeout_sec,
                    pool=settings.qweather_connect_timeout_sec,
                ),
                headers={
                    "X-QW-Api-Key": settings.qweather_api_key or "",
                    "Accept": "application/json",
                },
            )
    return _client


async def close_qweather_client() -> None:
    """FastAPI lifespan 关闭时调用；幂等。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


# ============ 内部辅助 ============

def _should_retry(exc: Exception, status: Optional[int]) -> bool:
    """仅重试网络错 / 5xx / 429；4xx 立即放弃。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout)):
        return True
    if status is not None and (status >= 500 or status == 429):
        return True
    return False


def _check_qweather_code(payload: dict) -> None:
    """和风顶层 code 字段非 '200' 时映射到对应异常。

    和风的成功标识是顶层 `code` 字段 == "200"（字符串），不是 HTTP 状态。
    HTTP 200 但 code != 200 的场景在此映射为业务异常。
    """
    code = str(payload.get("code", ""))
    if code == "200":
        return
    mapping = {
        "401": QWeatherAuthError,
        "403": QWeatherAuthError,
        "402": QWeatherQuotaError,
        "429": QWeatherQuotaError,
        "404": QWeatherNotFoundError,
    }
    exc_cls = mapping.get(code, QWeatherClientError)
    raise exc_cls(f"qweather code={code} body={str(payload)[:200]}")


def _raise_for_status(status: int, body: str) -> None:
    """HTTP 状态码 → 异常映射（4xx/5xx）。"""
    if status in (401, 403):
        raise QWeatherAuthError(f"http {status}: {body[:200]}")
    if status in (402, 429):
        raise QWeatherQuotaError(f"http {status}: {body[:200]}")
    if status == 404:
        raise QWeatherNotFoundError(f"http 404: {body[:200]}")
    if status >= 500:
        raise QWeatherServerError(f"http {status}: {body[:200]}")
    raise QWeatherClientError(f"http {status}: {body[:200]}")


async def _acall(
    endpoint: str,
    params: dict,
    *,
    cache_key: Optional[str] = None,
    cache_ttl: int = 0,
) -> dict:
    """统一调用：缓存查询 → httpx → 重试 → 错误码映射 → 缓存写回。

    params 不含 key（key 走 header）。
    """
    # 缓存查询（best-effort）
    if cache_key and cache_ttl > 0:
        try:
            cached = await str_redis_client.get(cache_key)
            if cached:
                try:
                    return json.loads(cached)
                except (json.JSONDecodeError, TypeError):
                    pass  # 损坏数据回源
        except Exception:
            logger.warning("[qweather] cache lookup failed", exc_info=True)

    client = await get_qweather_client()
    last_exc: Optional[Exception] = None
    last_status: Optional[int] = None

    for attempt in range(settings.qweather_max_retries + 1):
        start = time.perf_counter()
        status: Optional[int] = None
        try:
            resp = await client.get(endpoint, params=params)
            status = resp.status_code
            resp.raise_for_status()
            payload = resp.json()
            _check_qweather_code(payload)
            # 写缓存（best-effort）
            if cache_key and cache_ttl > 0:
                try:
                    await str_redis_client.setex(
                        cache_key,
                        cache_ttl,
                        json.dumps(payload, ensure_ascii=False),
                    )
                except Exception:
                    logger.warning("[qweather] cache write failed", exc_info=True)
            elapsed = time.perf_counter() - start
            if elapsed > settings.qweather_request_timeout_sec * 0.8:
                logger.warning(
                    "[qweather] slow call: %s elapsed=%.2fs", endpoint, elapsed
                )
            return payload
        except httpx.HTTPStatusError as e:
            last_exc = e
            last_status = status
            if not _should_retry(e, status):
                _raise_for_status(status or e.response.status_code, e.response.text)
            logger.warning(
                "[qweather] %s on %s attempt=%d/%d",
                status,
                endpoint,
                attempt + 1,
                settings.qweather_max_retries + 1,
            )
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout) as e:
            last_exc = e
            if not _should_retry(e, None):
                raise QWeatherTimeoutError(
                    f"network {type(e).__name__}: {e}"
                ) from e
            logger.warning(
                "[qweather] %s on %s attempt=%d/%d",
                type(e).__name__,
                endpoint,
                attempt + 1,
                settings.qweather_max_retries + 1,
            )
        # 指数退避
        if attempt < settings.qweather_max_retries:
            await asyncio.sleep(
                settings.qweather_backoff_initial_sec * (2 ** attempt)
            )

    # 重试耗尽
    if isinstance(
        last_exc, (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout)
    ):
        raise QWeatherTimeoutError(f"retries exhausted: {last_exc}") from last_exc
    if last_status is not None:
        _raise_for_status(
            last_status,
            getattr(getattr(last_exc, "response", None), "text", "")[:200],
        )
    raise QWeatherServerError(f"retries exhausted: {last_exc}") from last_exc


# ============ 业务函数（@tool 与 REST 共用） ============

def _loc(lon: float, lat: float) -> str:
    """和风 location 参数：经度在前，截断到 2 位小数。

    缓存键更精细 (.4f) 是为了命中；请求参数粗粒度 (.2f) 是为了符合 API 文档示例。
    """
    return f"{round(lon, 2)},{round(lat, 2)}"


def _common_params(lon: float, lat: float) -> dict:
    return {
        "location": _loc(lon, lat),
        "lang": settings.qweather_default_lang,
        "unit": settings.qweather_default_unit,
    }


async def afetch_weather_now(lon: float, lat: float) -> dict:
    """实时天气 /v7/weather/now。缓存 10min。"""
    key = f"weather:now:{lon:.4f},{lat:.4f}"
    return await _acall(
        "/v7/weather/now",
        params=_common_params(lon, lat),
        cache_key=key,
        cache_ttl=settings.qweather_cache_ttl_now_sec,
    )


async def afetch_weather_forecast(lon: float, lat: float, kind: str) -> dict:
    """范围预报：minutely / hourly / daily。"""
    if kind == "minutely":
        endpoint, ttl = "/v7/minutely/5m", settings.qweather_cache_ttl_minutely_sec
    elif kind == "hourly":
        endpoint, ttl = "/v7/weather/24h", settings.qweather_cache_ttl_hourly_sec
    elif kind == "daily":
        endpoint, ttl = "/v7/weather/7d", settings.qweather_cache_ttl_daily_sec
    else:
        raise ValueError(f"unsupported forecast kind: {kind}")
    key = f"weather:{kind}:{lon:.4f},{lat:.4f}"
    return await _acall(
        endpoint,
        params=_common_params(lon, lat),
        cache_key=key,
        cache_ttl=ttl,
    )


async def afetch_weather_alerts(lon: float, lat: float) -> dict:
    """灾害预警 /v7/warning/now。缓存 5min（高时效短 TTL）。"""
    key = f"weather:alerts:{lon:.4f},{lat:.4f}"
    return await _acall(
        "/v7/warning/now",
        params=_common_params(lon, lat),
        cache_key=key,
        cache_ttl=settings.qweather_cache_ttl_alerts_sec,
    )


async def afetch_weather_by_zone(zone_code: str) -> dict:
    """按防区编码查实时天气（核心场景）。

    流程：
    1. afetch_zone_by_code(zone_code)（复用 _shared/repository，带 tenant 过滤）
    2. zone.center_lon / center_lat 取坐标
    3. afetch_weather_now(lon, lat) 拿实时天气
    4. 返回 {"zone": zone_dict, "weather": weather_dict}（@tool 格式化用）

    异常：
    - zone 不存在 → NotFoundError（与业务 tool 一致行为）
    - contextvar 缺失 → TenantContextMissingError（系统级 bug，透传）
    - 天气上游错误 → QWeatherError 子类（@tool 层降级为字符串）
    """
    # 局部 import 避免循环（repository 不依赖 weather，但保持局部 import 解耦）
    from app.agent.tool._shared.repository import afetch_zone_by_code

    zone = await afetch_zone_by_code(zone_code)  # 不存在抛 NotFoundError
    weather = await afetch_weather_now(
        float(zone.center_lon), float(zone.center_lat)
    )
    return {"zone": zone, "weather": weather}


async def afetch_qweather_health() -> bool:
    """探活：调北京坐标 /v7/weather/now。不缓存、不重试。

    用于 REST /v1/weather/health 与 lifespan 启动期诊断。
    """
    try:
        # 单次调用，不走重试：直接拿 client.get
        client = await get_qweather_client()
        resp = await client.get(
            "/v7/weather/now",
            params={"location": "116.41,39.92", "lang": "zh-hans", "unit": "m"},
        )
        if resp.status_code != 200:
            logger.warning("[qweather] health http status=%d", resp.status_code)
            return False
        payload = resp.json()
        return str(payload.get("code")) == "200"
    except Exception:
        logger.warning("[qweather] health check failed", exc_info=True)
        return False
