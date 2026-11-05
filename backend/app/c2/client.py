"""指控平台（C2）接口客户端（httpx，永久资产，与 ``app.c2.knowledge`` 同包）。

当前指向本服务模拟的指控平台（app/simulation，base_url=c2_base_url）；
未来真实指控系统按同一 HTTP 契约对接时只改 c2_base_url，本模块与全部
调用点不动。

四个接口（系统间接口免鉴权，须部署层网络隔离）：
- POST /api/v3/simulation/card         态势卡推送（maritime 研判链每轮）
- POST /api/v3/simulation/coa-result   处置方案结果推送（coa_agent 成功帧/error 帧）
- POST /api/v3/simulation/report-result 任务简报推送（report_agent 成功帧/error 帧）
- GET  /api/v3/simulation/task-log     任务执行过程日志（任务终结闭环回调）
- GET  /api/v3/simulation/scenario     海防想定上下文
- GET  /api/v3/simulation/knowledge    防御知识库

推送零重试：服务端 append_frame 非幂等（重复帧会重复入 events 环形缓冲），
read-timeout 后宁丢一帧——态势卡下一拍（默认 30s）自然重推，方案结果的
真相源是 MySQL 回填。

拉取语义：
- scenario 进程级缓存（成功后常驻，重启刷新；想定相对静态，高频调用每轮
  N 目标并发拉，缓存防放大）；
- knowledge **实时拉取（无缓存，每次 GET 最新装备弹药量等）**——防御知识库
  数据需实时反映最新配置；
- 两者失败均回退 ``app.c2.knowledge`` 本地兜底（真实指控故障时降级数据源），
  永不抛：调用方（@tool / graph 节点）只 catch OperatorError/CoaAgentError。
"""
from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Optional

import httpx

from app.core.config import settings
from app.c2.knowledge import get_knowledge, get_scenario

logger = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()

# scenario GET 拉取缓存（None=未拉取/上次失败；成功后常驻，重启刷新）
_scenario_cache: Optional[dict] = None


async def get_c2_client() -> httpx.AsyncClient:
    """双检锁单例（镜像 tool/_shared/operators.py 范式，event loop 绑定）。"""
    global _client
    if _client is not None and not _client.is_closed:
        return _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            logger.info("creating httpx.AsyncClient for c2: %s", settings.c2_base_url)
            _client = httpx.AsyncClient(
                base_url=settings.c2_base_url,
                timeout=httpx.Timeout(
                    connect=settings.c2_connect_timeout_sec,
                    read=settings.c2_request_timeout_sec,
                    write=settings.c2_connect_timeout_sec,
                    pool=settings.c2_connect_timeout_sec,
                ),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
    return _client


async def close_c2_client() -> None:
    """lifespan 关闭时调用；幂等。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


async def _post_once(endpoint: str, payload: dict) -> bool:
    """单次 POST（零重试）：2xx 返 True；任何失败 WARN 返 False，永不抛。"""
    client = await get_c2_client()
    start = time.perf_counter()
    try:
        resp = await client.post(endpoint, json=payload)
    except httpx.HTTPError as e:
        logger.warning("[c2] %s 推送失败（不重试，防重复帧）：%r", endpoint, e)
        return False
    elapsed = time.perf_counter() - start
    if elapsed > settings.c2_request_timeout_sec * 0.8:
        logger.warning(
            "[c2] 慢调用 %s %.1fs（超过阈值 %.1fs 的 80%%）",
            endpoint,
            elapsed,
            settings.c2_request_timeout_sec,
        )
    if resp.status_code >= 400:
        logger.warning(
            "[c2] %s 返回 %d: %s", endpoint, resp.status_code, resp.text[:300]
        )
        return False
    return True


async def push_situation_card(card: dict) -> bool:
    """态势卡推送（maritime 研判链每轮）。失败 WARN 返 False——与旧 Redis
    publish 失败仅 WARN 语义等价，落库主链路不受影响。"""
    return await _post_once("/api/v3/simulation/card", card)


async def push_coa_result(envelope: dict) -> bool:
    """方案结果帧推送（成功帧/error 帧共用，envelope 含 type 键）。失败 WARN
    返 False——方案 md 已返回调用方并回填 MySQL，帧丢失只影响大屏弹窗。"""
    return await _post_once("/api/v3/simulation/coa-result", envelope)


async def push_report_result(envelope: dict) -> bool:
    """任务简报帧推送（成功帧/error 帧共用，envelope 含 type 键）。失败 WARN
    返 False——简报 md 已回填 MySQL（真相源），帧丢失只影响大屏弹窗。"""
    return await _post_once("/api/v3/simulation/report-result", envelope)


async def fetch_task_log(situation_id: str) -> Optional[dict]:
    """任务执行过程日志拉取（任务终结闭环回调）：GET 实时无缓存（范式同
    aget_knowledge）。失败/未知态势返 None（调用方 report service 转 error
    帧），永不抛。
    """
    try:
        client = await get_c2_client()
        resp = await client.get(
            "/api/v3/simulation/task-log", params={"situation_id": situation_id}
        )
        resp.raise_for_status()
        return resp.json().get("data")
    except Exception:  # noqa: BLE001 —— 永不抛：调用方走 error 帧
        logger.warning(
            "[c2] 任务执行日志拉取失败 sid=%s（转 error 帧）", situation_id,
            exc_info=True,
        )
        return None


async def aget_scenario() -> dict:
    """海防想定上下文：GET 拉取（成功缓存）→ 失败/未缓存回退本地兜底。

    想定相对静态、调用频率高（每轮 N 目标并发拉），故保留进程级缓存防放大；
    knowledge 走实时拉取（见 aget_knowledge）。"""
    global _scenario_cache
    if _scenario_cache is None:
        try:
            client = await get_c2_client()
            resp = await client.get("/api/v3/simulation/scenario")
            resp.raise_for_status()
            _scenario_cache = resp.json()["data"]
        except Exception:  # noqa: BLE001 —— 永不抛：调用方只 catch OperatorError
            logger.warning("[c2] 想定拉取失败，回退本地兜底", exc_info=True)
    if _scenario_cache is not None:
        return copy.deepcopy(_scenario_cache)
    # cache 仍 None（首次拉取失败）：回退本地兜底（同进程数据必然一致）
    return get_scenario()


async def aget_knowledge() -> dict:
    """防御知识库：实时 GET 拉取（无缓存，确保装备弹药量等最新数据）。
    失败回退 app.c2.knowledge 本地兜底（永不抛）。"""
    try:
        client = await get_c2_client()
        resp = await client.get("/api/v3/simulation/knowledge")
        resp.raise_for_status()
        return resp.json()["data"]
    except Exception:  # noqa: BLE001 —— 永不抛：调用方（@tool/graph 节点）只 catch OperatorError
        logger.warning("[c2] 知识库拉取失败，回退本地兜底", exc_info=True)
        return get_knowledge()
