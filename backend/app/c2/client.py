"""指控平台（C2）接口客户端（httpx，永久资产，与 ``app.c2.knowledge`` 同包）。

当前指向本服务模拟的指控平台（app/simulation，base_url=c2_base_url）；
未来真实指控系统按同一 HTTP 契约对接时只改 c2_base_url，本模块与全部
调用点不动。

六个接口（系统间接口免鉴权，须部署层网络隔离；响应为统一信封
``{"code":200,"msg":"success","data":...}``——成功码 200，见
_unwrap_envelope）：
- POST /api/v1/c2/situation      态势卡推送（maritime 研判链每轮）
- POST /api/v1/c2/coa-result     处置方案结果推送（coa_agent 成功帧/error 帧）
- POST /api/v1/c2/report-result  任务简报推送（report_agent 成功帧/error 帧）
- GET  /api/v1/c2/target-history 目标历史航迹拉取（任务终结简报取材）
- GET  /api/v1/c2/scenario       海防想定上下文
- GET  /api/v1/c2/knowledge      防御知识库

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
import json
import logging
import time
from typing import Optional

import httpx

from app.core.config import settings
from app.c2.knowledge import get_knowledge, get_scenario
from app.trace import recorder

logger = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()

# scenario GET 拉取缓存（None=未拉取/上次失败；成功后常驻，重启刷新）
_scenario_cache: Optional[dict] = None

# 推送端点 → (span interface, 人读名, 六阶段 stage_no)——阶段按六阶段叙事归属：
# 态势卡推送属Ⅲ态势综合（态势分析完成后推送指控）/ 方案结果属Ⅳ方案生成 /
# 简报属Ⅵ任务复盘；未知端点兜底（c2_post，Ⅲ）防未来新增漏记
_POST_INTERFACES: dict[str, tuple[str, str, int]] = {
    "/api/v1/c2/situation": ("c2_push_situation", "态势卡推送", 3),
    "/api/v1/c2/coa-result": ("c2_push_coa", "处置方案结果推送", 4),
    "/api/v1/c2/report-result": ("c2_push_report", "任务简报推送", 6),
}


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


def _parse_polygon_value(v):
    """真实指控多边形字段兼容归一：JSON 字符串 ``"[[[lon,lat],...]]"`` →
    剥集合外层成 ``[[lon,lat],...]``；null（显式 null 或字符串 ``"null"``）
    → ``[]``（与本地真相源必填两层格式对齐，防 null 打挂 operator 必填
    契约）；已是 list 幂等直传。

    剥层条件保守判定（len==1 且首元素是 list）——多元素集合不误剥原样返回。
    解析失败抛 JSONDecodeError（ValueError 子类），由调用方既有 except
    兜底回退本地真相源。
    """
    if v is None:
        return []
    if not isinstance(v, str):
        return v
    parsed = json.loads(v)
    if parsed is None:
        return []
    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], list):
        return parsed[0]
    return parsed


def _normalize_scenario_polygons(data: dict) -> dict:
    """按字段名定点归一真实指控多边形字段：顶层 ``border``、
    ``assets[].assetsCoordinates``、``zones[].zonesCoordinates``——
    三层 JSON 字符串 → 两层 list；显式 null → ``[]``（缺键不补，
    保留「指控端未声明该字段」语义）。

    其余键不碰；knowledge / target-history 响应含同名键时同口径受益，
    不含则零影响。原地修改并返回（data 来自 resp.json() 新解析对象）。
    """
    if "border" in data and (
        data["border"] is None or isinstance(data["border"], str)
    ):
        data["border"] = _parse_polygon_value(data["border"])
    for key in ("assets", "zones"):
        items = data.get(key)
        if isinstance(items, list):
            field = f"{key}Coordinates"  # assets→assetsCoordinates / zones→zonesCoordinates
            for item in items:
                if (
                    isinstance(item, dict)
                    and field in item
                    and (item[field] is None or isinstance(item[field], str))
                ):
                    item[field] = _parse_polygon_value(item[field])
    return data


def _unwrap_envelope(resp: httpx.Response) -> dict:
    """解 /api/v1/c2 统一信封：校验 code==200 后返回 data 字段（dict 形态）。

    信封成功码 200（模拟件 EnvelopeMiddleware 与真实指控同码）；
    code!=200 / 非信封结构抛 ValueError，由调用方现有
    except 兜底（fetch 转 None / scenario、knowledge 回退本地真相源）。
    data 内多边形字段同步归一（三层 JSON 字符串 → 两层 list，见
    _normalize_scenario_polygons）。
    """
    body = resp.json()
    if body.get("code") != 200 or not isinstance(body.get("data"), dict):
        raise ValueError(f"信封异常: code={body.get('code')!r}")
    return _normalize_scenario_polygons(body["data"])


async def _post_once(endpoint: str, payload: dict) -> bool:
    """推送埋点薄包装（指控推送，阶段按端点六阶段归属）：计时 + span 记录
    （失败/成功均入档，response 含 HTTP 状态与信封 ack——L1 树「推送结果」
    节点数据源）。"""
    interface, name, stage_no = _POST_INTERFACES.get(
        endpoint, ("c2_post", "指控推送", 3)
    )
    t0 = time.perf_counter()
    err: Optional[Exception] = None
    ok = False
    ack: dict = {}
    try:
        ok, ack = await _post_once_inner(endpoint, payload)
    except Exception as e:  # noqa: BLE001 —— inner 永不抛，防御兜底同记失败
        err = e
        ack = {"error": repr(e)}
    finally:
        summary = (
            f"sid={payload.get('situationId')}" if interface == "c2_push_situation"
            else f"type={payload.get('type')}"
        )
        recorder.record_span(
            interface=interface,
            name=name,
            agent="c2",
            stage_no=stage_no,
            ok=ok,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=summary,
            request=payload,
            response=ack,
            error=str(err) if err else None,
        )
    return ok


async def _post_once_inner(endpoint: str, payload: dict) -> tuple[bool, dict]:
    """单次 POST（零重试）：2xx 且信封 code==200 返 (True, ack)；任何失败 WARN
    返 (False, ack)，永不抛。ack = {"http_status", "body"(信封 json 或文本片段)}
    供推送 span response 入档（L1 推送结果透视）。"""
    client = await get_c2_client()
    start = time.perf_counter()
    try:
        resp = await client.post(endpoint, json=payload)
    except httpx.HTTPError as e:
        logger.warning("[c2] %s 推送失败（不重试，防重复帧）：%r", endpoint, e)
        return False, {"error": repr(e)}
    elapsed = time.perf_counter() - start
    if elapsed > settings.c2_request_timeout_sec * 0.8:
        logger.warning(
            "[c2] 慢调用 %s %.1fs（超过阈值 %.1fs 的 80%%）",
            endpoint,
            elapsed,
            settings.c2_request_timeout_sec,
        )
    # body 解析一次复用（非 JSON body 记 None，2xx 时以 2xx 为准——语义同旧版）
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code >= 400:
        logger.warning(
            "[c2] %s 返回 %d: %s", endpoint, resp.status_code, resp.text[:300]
        )
        return False, {"http_status": resp.status_code,
                       "body": body if body is not None else resp.text[:600]}
    # 信封业务码校验：防「HTTP 200 但业务失败」被误判成功（真实指控成功码 200）
    if body is not None and body.get("code") != 200:
        logger.warning(
            "[c2] %s 信封 code 非 200: %s", endpoint, resp.text[:300]
        )
        return False, {"http_status": resp.status_code, "body": body}
    return True, {"http_status": resp.status_code, "body": body}


async def push_situation(card: dict) -> bool:
    """态势卡推送（maritime 研判链每轮，V1.0 3.1.5 载荷）。失败 WARN 返
    False——与旧 Redis publish 失败仅 WARN 语义等价，落库主链路不受影响。"""
    return await _post_once("/api/v1/c2/situation", card)
    # return await _post_once("/defense/agent/situationCard", card)

async def push_coa_result(envelope: dict) -> bool:
    """方案结果帧推送（成功帧/error 帧共用，envelope 含 type 键）。失败 WARN
    返 False——方案 md 已返回调用方并回填 MySQL，帧丢失只影响大屏弹窗。"""
    return await _post_once("/api/v1/c2/coa-result", envelope)
    # return await _post_once("/defense/agent/coa-result", envelope)



async def push_report_result(envelope: dict) -> bool:
    """任务简报帧推送（成功帧/error 帧共用，envelope 含 type 键）。失败 WARN
    返 False——简报 md 已回填 MySQL（真相源），帧丢失只影响大屏弹窗。"""
    return await _post_once("/api/v1/c2/report-result", envelope)


async def aget_target_history(uuid: str, last_minutes: int = 5) -> Optional[dict]:
    """目标历史航迹拉取（任务终结简报取材）：GET /api/v1/c2/target-history，
    实时无缓存（范式同 aget_knowledge）。

    返回 {uuid,type,iff,rcs,tracks[{longitude,latitude,altitude,speed}],domain}
    （受窗口 TTL 限制，超窗返回实际存量）；失败/未知目标返 None（调用方
    report service 降级处理），永不抛。
    """
    t0 = time.perf_counter()
    try:
        client = await get_c2_client()
        resp = await client.get(
            "/api/v1/c2/target-history",
            params={"uuid": uuid, "lastMinutes": last_minutes},
        )
        resp.raise_for_status()
        data = _unwrap_envelope(resp)
        recorder.record_span(
            interface="c2_get_target_history", name="目标历史航迹拉取", agent="c2",
            stage_no=6, target_id=uuid, ok=True,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"uuid={uuid} lastMinutes={last_minutes}", response=data,
        )
        return data
    except Exception as e:  # noqa: BLE001 —— 永不抛：调用方降级处理
        logger.warning(
            "[c2] 目标历史航迹拉取失败 uuid=%s（降级）", uuid, exc_info=True,
        )
        recorder.record_span(
            interface="c2_get_target_history", name="目标历史航迹拉取", agent="c2",
            stage_no=6, target_id=uuid, ok=False,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"uuid={uuid} lastMinutes={last_minutes}", error=str(e),
        )
        return None


async def aget_scenario() -> dict:
    """海防想定上下文：GET 拉取（成功缓存）→ 失败/未缓存回退本地兜底。

    想定相对静态、调用频率高（每轮 N 目标并发拉），故保留进程级缓存防放大
    （缓存命中非接口调用，不记 span）；knowledge 走实时拉取（见 aget_knowledge）。"""
    global _scenario_cache
    if _scenario_cache is None:
        t0 = time.perf_counter()
        try:
            client = await get_c2_client()
            resp = await client.get("/api/v1/c2/scenario")
            # resp = await client.get("/defense/agent/scenario")
            resp.raise_for_status()
            _scenario_cache = _unwrap_envelope(resp)
            recorder.record_span(
                interface="c2_get_scenario", name="海防想定拉取", agent="c2",
                stage_no=4, ok=True,
                duration_ms=(time.perf_counter() - t0) * 1000,
                response=_scenario_cache,
            )
        except Exception as e:  # noqa: BLE001 —— 永不抛：调用方只 catch OperatorError
            logger.warning("[c2] 想定拉取失败，回退本地兜底", exc_info=True)
            recorder.record_span(
                interface="c2_get_scenario", name="海防想定拉取", agent="c2",
                stage_no=4, ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000,
                error=str(e), output_summary="回退本地兜底",
            )
    if _scenario_cache is not None:
        return copy.deepcopy(_scenario_cache)
    # cache 仍 None（首次拉取失败）：回退本地兜底（同进程数据必然一致）
    return get_scenario()


async def aget_knowledge() -> dict:
    """防御知识库：实时 GET 拉取（无缓存，确保装备弹药量等最新数据）。
    失败回退 app.c2.knowledge 本地兜底（永不抛）。"""
    t0 = time.perf_counter()
    try:
        client = await get_c2_client()
        resp = await client.get("/api/v1/c2/knowledge")
        # resp = await client.get("/defense/agent/knowledge")
        resp.raise_for_status()
        data = _unwrap_envelope(resp)
        recorder.record_span(
            interface="c2_get_knowledge", name="防御知识库拉取", agent="c2",
            stage_no=4, ok=True,
            duration_ms=(time.perf_counter() - t0) * 1000,
            response=data,
        )
        return data
    except Exception as e:  # noqa: BLE001 —— 永不抛：调用方（@tool/graph 节点）只 catch OperatorError
        logger.warning("[c2] 知识库拉取失败，回退本地兜底", exc_info=True)
        recorder.record_span(
            interface="c2_get_knowledge", name="防御知识库拉取", agent="c2",
            stage_no=4, ok=False,
            duration_ms=(time.perf_counter() - t0) * 1000,
            error=str(e), output_summary="回退本地兜底",
        )
        return get_knowledge()
