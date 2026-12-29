"""算子服务 HTTP 客户端（operator :8005，独立 FastAPI 项目）。

设计（抄 _shared/weather.py 范式）：
- httpx.AsyncClient 双检锁单例（event loop 绑定），lifespan 关闭时 aclose
- 分项 Timeout：connect 短（3s，算子挂了快速失败）/ read 长（30s，LLM 慢）
- 重试：仅网络错 / 5xx / 429，指数退避；4xx 立即放弃（语义错误重试无意义）
- 慢调用告警：read 耗时 > 80% 超时阈值打 WARN
- 最终失败 areport_service_error("operator", ...) 运维通知

服务层（build_target_schema + af_assess_intent / af_evaluate_threat /
af_assess_situation / af_plan_generation）供：
- 海防研判子图节点直接调用（绕过 @tool 序列化开销）
- tool/operators.py 的 op_* @tool 包装
- 方案智能体（plan_generation）调用

想定/知识库真相源已迁入 backend（app/c2/knowledge.py，本地直读），
本客户端只承担四算子调用。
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
from app.trace import recorder
from app.notifications.ops_alert import areport_service_error

logger = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()

# 算子端点名 → 六阶段叙事 stage（Ⅱ目标研判：意图/威胁双算子；Ⅲ态势综合；
# Ⅳ方案生成）；未知名兜底 3（未来新增算子不崩，归Ⅲ态势综合）
_OPERATOR_STAGE: dict[str, int] = {
    "assess_intent": 2,
    "evaluate_threat": 2,
    "assess_situation": 3,
    "generate_defense_plan": 4,
}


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


def _error_detail(resp: httpx.Response) -> str:
    """解析 operator 统一错误体 {"error":{code,message}}；非该结构回退原文截断。"""
    try:
        body = resp.json()
        err = body.get("error") or {}
        if isinstance(err, dict) and err.get("code"):
            op = err.get("operator")
            return f"[{err['code']}] {err.get('message', '')}" + (f" (operator={op})" if op else "")
    except ValueError:
        pass
    return resp.text[:300]


async def _acall(endpoint: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """统一调用：网络错/5xx/429 重试（指数退避）→ 状态码映射 → JSON 解析 → 运维通知。

    - payload=None 走 GET（想定/知识库分发端点，无调用方仅测试触达，不埋点），
      否则 POST（四算子，进 trace span 持久化——智能体透视大屏 W7 流水与
      L1 Trace 全链路视图数据源；一次业务调用一条，含重试总耗时）；
      重试/慢调用告警/运维通知两条路径共用
    - 4xx 语义错误立即失败（payload 契约问题，重试无意义）
    - 5xx（含 operator 透传的 502 LLM 失败）与 429 走重试
    - 响应到手但非 JSON：OperatorParseError 不重试
    - 重试耗尽：areport_service_error 运维通知 + 超时/HTTP 异常
    """
    client = await get_operator_client()
    max_attempts = settings.operator_max_retries + 1
    last_exc: Optional[Exception] = None

    # 审计元数据（仅 POST 算子调用）：业务级计时含重试；tid 取单目标算子
    # 请求体（多目标算子 assess_situation/generate_defense_plan 恒 None）
    audit_operator = endpoint.rsplit("/", 1)[-1] if payload is not None else None
    audit_tid: Optional[str] = None
    if audit_operator is not None and isinstance(payload, dict):
        target = payload.get("target")
        if isinstance(target, dict):
            audit_tid = target.get("uuid")
    audit_t0 = time.perf_counter()

    def _audit(ok: bool, response: Optional[dict] = None, error: Optional[Exception] = None) -> None:
        """span 埋点（阶段按算子归属六阶段叙事；纯内存永不抛，失败/成功调用均入档）。"""
        if audit_operator is None:
            return
        recorder.record_span(
            interface=audit_operator,
            name=f"算子 {audit_operator}",
            agent="operator",
            stage_no=_OPERATOR_STAGE.get(audit_operator, 3),
            target_id=audit_tid,
            ok=ok,
            duration_ms=(time.perf_counter() - audit_t0) * 1000,
            input_summary=(
                f"target={audit_tid}" if audit_tid else "多目标"
            ),
            request=payload or {},
            response=response,
            error=str(error) if error else None,
        )

    for attempt in range(max_attempts):
        start = time.perf_counter()
        try:
            if payload is None:
                resp = await client.get(endpoint)
            else:
                resp = await client.post(endpoint, json=payload)
        except httpx.HTTPError as e:
            # 第一段：传输层——网络异常（请求未完成）
            #
            #   except httpx.HTTPError as e:
            #       if not _should_retry(e, None):   # ← 过滤点 1：异常类型
            #
            #   走的条件（_should_retry 第一分支）：ConnectError（连不上）/ ReadTimeout（读超时）/ PoolTimeout（连接池耗尽）——都是瞬态故障，下一秒可能就好了，值得重试。
            #
            #   不在这个白名单里的 httpx 异常（如 WriteTimeout 等其它传输错误）→ break 立即放弃。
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

        # 第二段：应用层——HTTP 状态码（响应到手了）
        #
        #   if resp.status_code >= 400:
        #       ...status_code=resp.status_code,
        #       if ... and _should_retry(None, resp.status_code):  # ← 过滤点 2：状态码
        #
        #   重走的条件（_should_retry 第二分支）：status >= 500（算子服务端故障，可能自愈）或 status == 429（限流，退避后再来）。
        #
        #   4xx 直接放弃（400/422 这类）——语义是我方 payload 契约错误，同样的请求原样再发 N 次还是 4xx，重试纯浪费——这正是模块 docstring 里那句“4xx 语义错误立即失败，重试无意义”。
        if resp.status_code >= 400:
            last_exc = OperatorHTTPError(
                f"http {resp.status_code} {endpoint}: {_error_detail(resp)}",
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
            data = resp.json()
        except ValueError as e:
            _audit(False, error=e)
            raise OperatorParseError(f"{endpoint} 响应非 JSON: {resp.text[:200]}") from e
        _audit(True, response=data)
        return data

    #   路径一：HTTPError（拿到响应了）— 按状态码再分流
    #
    #   if isinstance(last_exc, OperatorHTTPError):
    #       if last_exc.status_code >= 500 or last_exc.status_code == 429:
    #           await areport_service_error(...)   # ← 上报运维
    #       raise last_exc                          # 原样抛
    #
    #   - 5xx / 429：算子服务侧的故障（500 内部错误 / 502 上游 LLM 失败 / 429 限流）→ 上报运维（这些运维要么修要么知情）+ 审计 span + 原样抛 OperatorHTTPError
    #   - 4xx（含 400/404/422 等）：我方 payload 契约错误——故意不上报。上报就是误报：运维看到告警冲过去一查，结果是代码里把字段名拼错了，运维帮不上忙、白白打扰。审计 span 仍记（trace
    #   里留痕），原样抛
    if isinstance(last_exc, OperatorHTTPError):
        # 仅 5xx/429（算子侧故障）上报运维；4xx 是我方 payload 契约错误，上报即误报
        if last_exc.status_code >= 500 or last_exc.status_code == 429:
            # 上报运维
            await areport_service_error("operator", endpoint, last_exc)
        _audit(False, error=last_exc)
        raise last_exc
    # httpx.ConnectError / ReadTimeout / PoolTimeout 之一（或重试耗尽时的最后一次网络异常），统一翻译成 OperatorTimeoutError 抛出。
    #   - 永远上报运维：算子服务连不上/读超时——这是可用性问题，运维必须知道（和 5xx 同性质，但走另一条上报因为异常类型不同）
    #   - _final = last_exc or OperatorTimeoutError() 的 or 兜底：理论上 break 时 last_exc 必有值，防御性写法防 None
    _final = last_exc or OperatorTimeoutError()
    await areport_service_error("operator", endpoint, _final)
    _audit(False, error=_final)
    raise OperatorTimeoutError(f"{endpoint} 重试耗尽: {last_exc!r}") from last_exc


# ============ 服务层（子图节点 / @tool 共用） ============


def schema_from_points(target_id: str, points: list[dict]) -> Optional[dict]:
    """时间窗增量点列 → operator TargetSchema dict（track ≥2 点才可组）。

    type/iff/rcs 取最新增量点；坐标/单位直传（算子规范 V1.0 契约与 operator
    入口投影一致——经纬度度 + altitude m + speed m/s，backend 不做任何换算）：
    - t 相对化：t − 首点 t（算子只消费差值，避免绝对秒大数精度损失）
    点数不足（刚出现/窗口过期）返回 None，调用方跳过该目标。
    """
    if len(points) < 2:
        return None
    last = points[-1]
    t0 = points[0]["t"]
    return {
        "uuid": target_id,
        "type": last["type"],
        "iff": last["iff"],
        "rcs": last["rcs"],
        "track": [
            {
                "t": p["t"] - t0,
                "longitude": p["longitude"],
                "latitude": p["latitude"],
                "altitude": p["altitude"],
                "speed": p["speed"],
            }
            for p in points
        ],
    }


async def build_target_schema(target_id: str) -> Optional[dict]:
    """按目标从时间窗取点列组装 TargetSchema（schema_from_points 的查窗版）。"""
    from app.agent.tracks.window import track_registry

    points = (await track_registry.snapshot([target_id])).get(target_id) or []
    return schema_from_points(target_id, points)


def research_targets_from_snap(snap: dict[str, list[dict]]) -> list[dict]:
    """研判目标构造（graph.prepare / refresh_maritime
    / route_to_situation_agent / maritime.service 共用单一真相源）：逐目标组
    {uuid, schema, latest}，跳过 <2 点与友方目标。

    友方（iff=friendly）入窗参与态势显示（目标队列/海图尾迹），但不参与
    研判链（意图/威胁/态势/方案）——过滤集中在此，研判入口不各自散滤防漏。
    """
    targets = []
    for tid, pts in snap.items():
        schema = schema_from_points(tid, pts)
        if schema is None or schema.get("iff") == "friendly":
            continue
        targets.append({"uuid": tid, "schema": schema, "latest": pts[-1]})
    return targets


async def af_assess_intent(target: dict, scenario: dict) -> dict:
    """意图研判算子（E1~E6 BPA + D-S 融合 + BetP）。"""
    return await _acall(
        "/api/v1/operators/assess_intent", {"target": target, "scenario": scenario}
    )


async def af_evaluate_threat(
    target: dict, scenario: dict, intent_result: Optional[dict] = None
) -> dict:
    """威胁评估算子（AHP + 模糊综合评判）。intentResult 传入可免除内部重算。"""
    payload: dict[str, Any] = {"target": target, "scenario": scenario}
    if intent_result is not None:
        payload["intentResult"] = intent_result
    return await _acall("/api/v1/operators/evaluate_threat", payload)


async def af_assess_situation(
    targets: list[dict],
    scenario: dict,
    intent_results: Optional[dict[str, dict]] = None,
    threat_results: Optional[dict[str, dict]] = None,
) -> dict:
    """态势生成算子（多目标聚合）。预计算映射可选传入（camel 回灌键）。"""
    payload: dict[str, Any] = {"targets": targets, "scenario": scenario}
    if intent_results is not None:
        payload["intentResults"] = intent_results
    if threat_results is not None:
        payload["threatResults"] = threat_results
    return await _acall("/api/v1/operators/assess_situation", payload)


async def af_plan_generation(
    targets: list[dict],
    scenario: dict,
    knowledge: dict,
    intent_results: Optional[dict[str, dict]] = None,
    threat_results: Optional[dict[str, dict]] = None,
) -> dict:
    """防御方案生成算子（包线时序 + 软硬杀伤分层梯次）。knowledge 由 backend 定义传入。

    函数名保留 plan_generation（backend 内部命名/调用点稳定）；远端端点已是
    generate_defense_plan（算子规范 V1.0）。"""
    payload: dict[str, Any] = {
        "targets": targets,
        "scenario": scenario,
        "knowledge": knowledge,
    }
    if intent_results is not None:
        payload["intentResults"] = intent_results
    if threat_results is not None:
        payload["threatResults"] = threat_results
    return await _acall("/api/v1/operators/generate_defense_plan", payload)

