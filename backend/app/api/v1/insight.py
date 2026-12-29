"""智能体分析透视大屏聚合端点（GET /api/v1/agent/insight/*）。

admin「智能体透视」大屏（views/home/）的**唯一数据入口**：

- ``GET /overview``：态势快照 + 智能体接口调用流水（W7），admin 1s 周期
  轮询这一个接口——接口返回哪些字段前端就显示哪些（字段缺席即空态）。
- ``GET /traces`` / ``GET /traces/{trace_id}/spans`` / ``GET /spans/{id}``：
  L1 Trace 全链路透视（TraceOverlay 打开时 5s 轻量轮询消费）。

数据源：
- ``simulation_state.snapshot(since=-1, limit=1)``：latest_card 态势卡 /
  剧本心跳（events 窗口恒 1 条最小化体积，本端点不消费 events 增量；
  tracks 已切航迹窗口——仿真 state 后期整体退役）
- ``track_registry.snapshot()``：航迹窗口（**含友方**——态势显示需要；
  研判链入口统一过滤）→ window_targets 每目标最新点（W1 矩阵行/目标
  队列身份基座）+ tracks 每目标最近 60 点（海图尾迹；与研判链同源，
  纯内存零 IO 每拍直调，停推后随窗口 TTL 自然消失）
- ``app/trace``：span 落库后的读路径——overview 消费 a_interface_items
  （agent IN operator/c2 的接口调用类流水），L1 三端点消费链路聚合查询。
  曾有 alatest_round_outputs / arecent_summaries（研判轮全景与 W1 调度
  摘要）——直连研判链无 supervisor 锚点 span 且 W1 已改为态势卡 AI 研判，
  两函数随之退役删除（2026-12-24）
- ``app/situation``：situation_cards 历轮卡 → arecent_target_history
  （W2 意图 / W3 威胁研判历史，TTL 缓存——历史变化节拍=卡片落库 30~120s）；
  W1 态势 AI 研判面板消费 latest_card（card.synthesis.aiAssess + 结构化字段）

各节独立 try/except——任一数据源故障只置该节空态（流水故障不拖垮态势
数据，反之亦然），日志 WARN 不抛。

鉴权 CurrentUser（admin 大屏为登录用户消费，区别于 /api/v1/c2/* 系统
间免鉴权接口）；响应统一信封由 EnvelopeMiddleware 按前缀自动包装。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Path, Query

from app.agent.tracks.window import track_registry
from app.auth.deps import CurrentUser
from app.core.time import now_bj_naive
from app.simulation.state import simulation_state
from app.situation import repository as situation_repository
from app.trace import repository as trace_repository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/agent/insight", tags=["insight"])

# W2 意图 / W3 威胁研判历史共用 TTL 缓存：卡片 30~120s 落库一张，历史变化
# 慢于研判轮——10s 足够新鲜且把 DB 查询压缩到 1/10 轮询频次
_HISTORY_CARD_LIMIT = 20
_HISTORY_TTL_SEC = 10.0
_history_cache: tuple[float, dict[str, Any]] | None = None

# 海图尾迹每目标点数上限：前端 TRAIL_MAX=40 + 轮询余量（60 点 × N 目标
# ≈ 数十 KB/拍，兼顾 1s 轮询体积）
_TRAIL_POINTS_PER_TARGET = 60


def _point_dict(tid: str, p: dict) -> dict:
    """窗口点 → 前端 TrackPoint/WindowTarget 同构 dict（camel 平铺全字段）。"""
    return {
        "uuid": tid,
        "type": p.get("type"),
        "iff": p.get("iff"),
        "domain": p.get("domain"),
        "rcs": p.get("rcs"),
        "longitude": p.get("longitude"),
        "latitude": p.get("latitude"),
        "altitude": p.get("altitude"),
        "speed": p.get("speed"),
        "t": p.get("t"),
    }


async def _target_history() -> dict[str, Any]:
    """目标研判历史节（W2 意图 + W3 威胁；TTL 内直返缓存值；查询失败抛原异常由端点降级）。"""
    global _history_cache
    now = time.monotonic()
    if _history_cache is not None and now < _history_cache[0]:
        return _history_cache[1]
    history = await situation_repository.arecent_target_history(_HISTORY_CARD_LIMIT)
    _history_cache = (now + _HISTORY_TTL_SEC, history)
    return history


@router.get("/overview")
async def get_insight_overview(ctx: CurrentUser) -> dict:
    """大屏聚合快照（admin 唯一轮询端点）：五节各独立降级。"""
    data: dict[str, Any] = {
        "ts": now_bj_naive().isoformat(),
        "running": False,
        "tick": 0,
        "tracks": [],
        "card": None,
        "coa": {"items": []},
        "operator_log": {"items": []},
        "window_targets": [],
        "target_history": {},
    }

    try:
        snap = simulation_state.snapshot(since=-1, limit=1)
        data["running"] = snap["running"]
        data["tick"] = snap["tick"]
        data["card"] = snap["latest_card"]
        # W5 行动方案并行推演：coa_by_sid 保插入序（同 sid 重写不挪位），
        # 尾部切片取最近 8 帧——与 latest_card 同款读 state 模式（真实
        # 指控对接后此节随之改造，与 latest_card 同命运）
        data["coa"] = {
            "items": list((snap.get("coa_by_sid") or {}).values())[-8:]
        }
    except Exception:  # noqa: BLE001 —— 态势节故障不拖垮其余节
        logger.warning("[insight] 态势快照聚合失败", exc_info=True)

    try:
        data["operator_log"] = {"items": await trace_repository.a_interface_items(50)}
    except Exception:  # noqa: BLE001 —— 流水节故障不拖垮态势节
        logger.warning("[insight] 接口流水聚合失败", exc_info=True)

    try:
        # 航迹窗口（含友方——态势显示需要，研判链入口统一过滤）：
        # - window_targets：每 uuid 最新点（队列/矩阵/W1 身份基座；
        #   新目标秒级出现不等研判）
        # - tracks：每 uuid 最近 60 点升序（海图尾迹，前端每拍整段替换式
        #   消费；停推后随 300s 窗口 TTL 过期，与队列消失节奏对齐）
        snap = await track_registry.snapshot()
        data["window_targets"] = [
            _point_dict(tid, p)
            for tid, pts in snap.items()
            if pts and (p := pts[-1])
        ]
        data["tracks"] = [
            _point_dict(tid, p)
            for tid, pts in snap.items()
            for p in pts[-_TRAIL_POINTS_PER_TARGET:]
        ]
    except Exception:  # noqa: BLE001 —— 窗口节故障不拖垮其余节
        logger.warning("[insight] 航迹窗口快照聚合失败", exc_info=True)

    try:
        data["target_history"] = await _target_history()
    except Exception:  # noqa: BLE001 —— 历史节故障不拖垮其余节（空态降级）
        logger.warning("[insight] 目标研判历史聚合失败", exc_info=True)

    return data


@router.get("/traces")
async def list_traces(
    ctx: CurrentUser,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    """L1 最近链路列表（trace_id / span 数 / 阶段覆盖 / 起止 / 根摘要）。"""
    try:
        return {"items": await trace_repository.atraces(limit)}
    except Exception:  # noqa: BLE001 —— 查询故障空态降级，不炸 overlay
        logger.warning("[insight] traces 查询失败", exc_info=True)
        return {"items": []}


@router.get("/traces/{trace_id}/spans")
async def list_trace_spans(
    ctx: CurrentUser,
    trace_id: str = Path(max_length=64),
) -> dict:
    """L1 单链路全部 span（除 payload_json 控体积；详情走 /spans/{id}）。"""
    try:
        return {"trace_id": trace_id, "items": await trace_repository.aspans_by_trace(trace_id)}
    except Exception:  # noqa: BLE001
        logger.warning("[insight] spans 查询失败 trace_id=%s", trace_id, exc_info=True)
        return {"trace_id": trace_id, "items": []}


@router.get("/spans/search")
async def search_spans(
    ctx: CurrentUser,
    interfaces: str = Query(default="", max_length=200),
    target_id: str | None = Query(default=None, max_length=64),
    ts: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=3, ge=1, le=10),
) -> dict:
    """L1 跨链路 span 检索（W2/W3 历史条目「查看」定位后端路径）。

    直查 DB 按 interface+ts 命中 span 所在链路——不受 /traces 列表窗口
    限制（目标研判轮 trace 被 consult/coa 轮挤出窗口后，前端列表内启发式
    全落空）。**本路由必须声明在 ``/spans/{span_id}`` 之前**：FastAPI 按声
    明序匹配，后声明会被路径参数吞掉 "search" 字面量转 int 失败 422。

    - ``interfaces``：逗号分隔候选接口（优先级序，如
      "assess_intent,assess_situation"——链路演进接口名漂移的跨代匹配）
    - ``ts``：北京 naive ISO（卡片生成时刻）；带时区后缀自动转北京剥
      tzinfo，非法值容错按缺失处理
    - ts 窗口全落空时回退无条件最新（免前端二次往返）
    """
    iface_list = [x.strip() for x in interfaces.split(",") if x.strip()][:8]
    if not iface_list:
        return {"items": []}
    parsed_ts: datetime | None = None
    if ts:
        try:
            parsed = datetime.fromisoformat(ts)
            parsed_ts = (
                parsed.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
                if parsed.tzinfo is not None
                else parsed
            )
        except ValueError:
            parsed_ts = None
    try:
        items = await trace_repository.asearch_spans(
            iface_list, target_id, parsed_ts, limit=limit
        )
        if not items and parsed_ts is not None:
            items = await trace_repository.asearch_spans(
                iface_list, target_id, None, limit=limit
            )
        return {"items": items}
    except Exception:  # noqa: BLE001 —— 检索故障空态降级，前端走启发式兜底
        logger.warning("[insight] span 检索失败", exc_info=True)
        return {"items": []}


@router.get("/spans/{span_id}")
async def get_span_detail(ctx: CurrentUser, span_id: int) -> dict:
    """L1 单 span 详情（含 payload_json：request/response/attributes 原文）。"""
    try:
        span = await trace_repository.aspan_detail(span_id)
    except Exception:  # noqa: BLE001
        logger.warning("[insight] span 详情查询失败 id=%s", span_id, exc_info=True)
        raise HTTPException(status_code=500, detail="span 详情查询失败")
    if span is None:
        raise HTTPException(status_code=404, detail="span 不存在或已过期")
    return span
