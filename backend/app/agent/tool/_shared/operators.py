"""算子服务 HTTP 客户端（operator :8005，独立 FastAPI 项目）。

设计（抄 _shared/weather.py 范式）：
- httpx.AsyncClient 双检锁单例（event loop 绑定），lifespan 关闭时 aclose
- 分项 Timeout：connect 短（3s，算子挂了快速失败）/ read 长（30s，LLM 慢）
- 重试：仅网络错 / 5xx / 429，指数退避；4xx 立即放弃（语义错误重试无意义）
- 慢调用告警：read 耗时 > 80% 超时阈值打 WARN
- 最终失败 areport_service_error("operator", ...) 运维通知

服务层四个函数（af_intent / af_threat / af_synthesis / af_coa）供：
- 海防研判子图节点直接调用（绕过 @tool 序列化开销）
- tool/operators.py 的 op_* @tool 包装
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

import httpx

from app.agent.tool._shared.exceptions import (
    OperatorHTTPError,
    OperatorParseError,
    OperatorTimeoutError,
)
from app.core.config import settings
from app.notifications.ops_alert import areport_service_error

logger = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()


async def get_operator_client() -> httpx.AsyncClient:
    """双检锁单例。event loop 绑定（与 qweather client 同性质）。"""
    global _client
    if _client is not None and not _client.is_closed:
        return _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            logger.info("creating httpx.AsyncClient for operator: %s", settings.operator_base_url)
            _client = httpx.AsyncClient(
                base_url=settings.operator_base_url,
                timeout=httpx.Timeout(
                    connect=settings.operator_connect_timeout_sec,
                    read=settings.operator_request_timeout_sec,
                    write=settings.operator_connect_timeout_sec,
                    pool=settings.operator_connect_timeout_sec,
                ),
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
    return _client


async def close_operator_client() -> None:
    """lifespan 关闭时调用；幂等。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _should_retry(exc: Exception, status: Optional[int]) -> bool:
    """仅重试网络错 / 5xx / 429；4xx 立即放弃。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout)):
        return True
    if status is not None and (status >= 500 or status == 429):
        return True
    return False


async def _acall(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    """统一调用：网络错/5xx/429 重试（指数退避）→ 状态码映射 → JSON 解析 → 运维通知。

    - 4xx 语义错误立即失败（payload 契约问题，重试无意义）
    - 5xx（含 operator 透传的 502 LLM 失败）与 429 走重试
    - 响应到手但非 JSON：OperatorParseError 不重试
    - 重试耗尽：areport_service_error 运维通知 + 超时/HTTP 异常
    """
    client = await get_operator_client()
    max_attempts = settings.operator_max_retries + 1
    last_exc: Optional[Exception] = None

    for attempt in range(max_attempts):
        start = time.perf_counter()
        try:
            resp = await client.post(endpoint, json=payload)
        except httpx.HTTPError as e:
            if not _should_retry(e, None):
                last_exc = e
                break
            last_exc = e
            if attempt + 1 < max_attempts:
                backoff = settings.operator_backoff_initial_sec * (2**attempt)
                logger.warning(
                    "[operator] %s 第 %d 次网络失败（%r），%.1fs 后重试",
                    endpoint, attempt + 1, e, backoff,
                )
                await asyncio.sleep(backoff)
                continue
            break

        elapsed = time.perf_counter() - start
        if elapsed > settings.operator_request_timeout_sec * 0.8:
            logger.warning(
                "[operator] 慢调用 %s %.1fs（超过阈值 %.1fs 的 80%%）",
                endpoint, elapsed, settings.operator_request_timeout_sec,
            )

        if resp.status_code >= 400:
            last_exc = OperatorHTTPError(
                f"http {resp.status_code} {endpoint}: {resp.text[:300]}",
                status_code=resp.status_code,
            )
            if attempt + 1 < max_attempts and _should_retry(None, resp.status_code):
                backoff = settings.operator_backoff_initial_sec * (2**attempt)
                logger.warning(
                    "[operator] %s 返回 %d，%.1fs 后重试（第 %d 次）",
                    endpoint, resp.status_code, backoff, attempt + 1,
                )
                await asyncio.sleep(backoff)
                continue
            break

        try:
            return resp.json()
        except ValueError as e:
            raise OperatorParseError(f"{endpoint} 响应非 JSON: {resp.text[:200]}") from e

    # 重试耗尽 / 不可重试错误 → 异常映射
    if isinstance(last_exc, OperatorHTTPError):
        # 仅 5xx/429（算子侧故障）上报运维；4xx 是我方 payload 契约错误，上报即误报
        if last_exc.status_code >= 500 or last_exc.status_code == 429:
            await areport_service_error("operator", endpoint, last_exc)
        raise last_exc
    await areport_service_error("operator", endpoint, last_exc or OperatorTimeoutError())
    raise OperatorTimeoutError(f"{endpoint} 重试耗尽: {last_exc!r}") from last_exc


# ============ 服务层（子图节点 / @tool 共用） ============


async def af_intent(
    target_id: str,
    track_window: list[dict],
    context_hint: str = "",
) -> dict:
    """意图识别算子 → {intent, confidence, triggers, reason}。"""
    return await _acall(
        "/v1/operators/intent",
        {"target_id": target_id, "track_window": track_window, "context_hint": context_hint},
    )


async def af_threat(
    target_id: str,
    track_window: list[dict],
    intent_result: dict,
    zone_relation: str = "",
) -> dict:
    """威胁评估算子 → {threat_score, threat_level, factors, reason}。"""
    return await _acall(
        "/v1/operators/threat",
        {
            "target_id": target_id,
            "track_window": track_window,
            "intent_result": intent_result,
            "zone_relation": zone_relation,
        },
    )


async def af_synthesis(targets: list[dict]) -> dict:
    """态势综合算子 → {global_index, summary, focus_order}。"""
    return await _acall("/v1/operators/situation-synthesis", {"targets": targets})


async def af_coa(target_id: str, threat_level: str, zone: str = "") -> dict:
    """方案生成算子（规则模板）→ {actions, constraints}。"""
    return await _acall(
        "/v1/operators/coa",
        {"target_id": target_id, "threat_level": threat_level, "zone": zone},
    )


async def af_coa_card(card_brief: dict) -> dict:
    """态势级方案生成算子 → {overall, per_target, constraints}。

    card_brief 由方案智能体组装（situation_id / priority / headline /
    targets 摘要 / global_index），契约对齐 operator CoaCardRequest。
    """
    return await _acall("/v1/operators/coa-card", card_brief)
