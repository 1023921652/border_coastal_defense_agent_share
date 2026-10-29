"""算子服务 HTTP 客户端（operator :8005，独立 FastAPI 项目）。

设计（抄 _shared/weather.py 范式）：
- httpx.AsyncClient 双检锁单例（event loop 绑定），lifespan 关闭时 aclose
- 分项 Timeout：connect 短（3s，算子挂了快速失败）/ read 长（30s，LLM 慢）
- 重试：仅网络错 / 5xx / 429，指数退避；4xx 立即放弃（语义错误重试无意义）
- 慢调用告警：read 耗时 > 80% 超时阈值打 WARN
- 最终失败 areport_service_error("operator", ...) 运维通知

服务层（build_target_schema + af_assess_intent / af_evaluate_threat /
af_assess_situation / af_plan_generation / afetch_scenario / afetch_knowledge）供：
- 海防研判子图节点直接调用（绕过 @tool 序列化开销）
- tool/operators.py 的 op_* @tool 包装
- 方案智能体（plan_generation）调用
- tracks/scenario.py 拉取想定/知识库（GET 分发端点，缓存与降级在那边）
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


async def _acall(endpoint: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """统一调用：网络错/5xx/429 重试（指数退避）→ 状态码映射 → JSON 解析 → 运维通知。

    - payload=None 走 GET（想定/知识库分发端点），否则 POST（四算子）；
      重试/慢调用告警/运维通知两条路径共用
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
            if payload is None:
                resp = await client.get(endpoint)
            else:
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


def schema_from_points(target_id: str, points: list[dict]) -> Optional[dict]:
    """时间窗增量点列 → operator TargetSchema dict（track ≥2 点才可组）。

    name/type/iff/rcs 取最新增量点；track 点 = {t, x, y, alt, speed}。
    点数不足（刚出现/窗口过期）返回 None，调用方跳过该目标。
    """
    if len(points) < 2:
        return None
    last = points[-1]
    return {
        "id": target_id,
        "name": last["name"],
        "type": last["type"],
        "iff": last["iff"],
        "rcs": last["rcs"],
        "track": [
            {
                "t": p["timestamp"],
                "x": p["position"]["x"],
                "y": p["position"]["y"],
                "alt": p["position"]["alt"],
                "speed": p["motion"]["speed"],
            }
            for p in points
        ],
    }


async def build_target_schema(target_id: str) -> Optional[dict]:
    """按目标从时间窗取点列组装 TargetSchema（schema_from_points 的查窗版）。"""
    from app.agent.tracks.window import track_registry

    points = (await track_registry.snapshot([target_id])).get(target_id) or []
    return schema_from_points(target_id, points)


async def af_assess_intent(target: dict, scenario: dict) -> dict:
    """意图研判算子（D-S 证据融合）。"""
    return await _acall(
        "/v1/operators/assess-intent", {"target": target, "scenario": scenario}
    )


async def af_evaluate_threat(
    target: dict, scenario: dict, intent_result: Optional[dict] = None
) -> dict:
    """威胁评估算子（C1-C4 准则）。intent_result 传入可免除内部重算。"""
    payload: dict[str, Any] = {"target": target, "scenario": scenario}
    if intent_result is not None:
        payload["intent_result"] = intent_result
    return await _acall("/v1/operators/evaluate-threat", payload)


async def af_assess_situation(
    targets: list[dict],
    scenario: dict,
    intent_results: Optional[dict[str, dict]] = None,
    threat_results: Optional[dict[str, dict]] = None,
) -> dict:
    """态势生成算子（多目标聚合）。预计算映射可选传入。"""
    payload: dict[str, Any] = {"targets": targets, "scenario": scenario}
    if intent_results is not None:
        payload["intent_results"] = intent_results
    if threat_results is not None:
        payload["threat_results"] = threat_results
    return await _acall("/v1/operators/assess-situation", payload)


async def af_plan_generation(
    targets: list[dict],
    scenario: dict,
    knowledge: dict,
    intent_results: Optional[dict[str, dict]] = None,
    threat_results: Optional[dict[str, dict]] = None,
) -> dict:
    """防御筹划算子（知识图谱梯次方案）。knowledge 由 backend 定义传入。"""
    payload: dict[str, Any] = {
        "targets": targets,
        "scenario": scenario,
        "knowledge": knowledge,
    }
    if intent_results is not None:
        payload["intent_results"] = intent_results
    if threat_results is not None:
        payload["threat_results"] = threat_results
    return await _acall("/v1/operators/plan-generation", payload)


async def afetch_scenario() -> dict:
    """拉取海防想定（GET /v1/operators/scenario，真相源在 operator 侧）。

    返回响应内层 data（裸 Scenario dict）；缓存/降级在 tracks/scenario.py。
    """
    resp = await _acall("/v1/operators/scenario")
    if not isinstance(resp.get("data"), dict) or not isinstance(resp.get("version"), str):
        raise OperatorParseError(
            f"/v1/operators/scenario 响应结构非法（须含 version/data）: {str(resp)[:200]}"
        )
    return resp["data"]


async def afetch_knowledge() -> dict:
    """拉取防御知识库（GET /v1/operators/knowledge），语义同 afetch_scenario。"""
    resp = await _acall("/v1/operators/knowledge")
    if not isinstance(resp.get("data"), dict) or not isinstance(resp.get("version"), str):
        raise OperatorParseError(
            f"/v1/operators/knowledge 响应结构非法（须含 version/data）: {str(resp)[:200]}"
        )
    return resp["data"]
