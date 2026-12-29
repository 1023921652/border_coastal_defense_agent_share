"""指控平台仿真 HTTP 端点（/api/v1/c2/*，统一信封见 app/api/envelope.py）。

分两类消费方：
- admin 仿真页（用户消费）：``GET /state`` 1s 轮询全量快照 + events 增量
  （单端点合并防双请求状态撕裂），剧本启停走 POST——以上 CurrentUser 鉴权；
- 指控平台系统接口（系统间消费，免鉴权须部署层网络隔离）：``POST /situation``
  态势卡推送 / ``POST /coa-result`` 方案结果推送（真实指控系统按同契约对接，
  agent 侧客户端在 ``app/c2/client.py``）/ ``POST /report-result`` 任务简报
  推送 / ``GET /target-history`` 目标历史航迹拉取（任务终结简报取材）/
  ``GET /scenario|knowledge`` 想定与知识库分发（真相源 ``app/c2/knowledge.py``）。

薄包装约定：业务与状态在 ``app/simulation/``，本文件只做路由 + 参数钳位。
"""
from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, HTTPException, Query

from app.auth.deps import CurrentUser
from app.c2 import knowledge
from app.core.time import now_bj_naive
from app.simulation.schemas import (
    CoaResultPush,
    ReportResultPush,
    SituationCardPush,
)
from app.simulation.state import (
    SNAPSHOT_LIMIT_DEFAULT,
    SNAPSHOT_LIMIT_MAX,
    simulation_state,
)

logger = logging.getLogger(__name__)

# 响应统一信封由 app/api/envelope.py 的 EnvelopeMiddleware 按前缀包装（非 route_class）
router = APIRouter(prefix="/api/v1/c2", tags=["simulation"])


@router.get("/state")
async def get_simulation_state(
    ctx: CurrentUser,
    since: int = Query(default=-1, description="客户端已消费到的帧 seq，-1 取最近窗口"),
    limit: int = Query(default=SNAPSHOT_LIMIT_DEFAULT, ge=1, le=SNAPSHOT_LIMIT_MAX),
) -> dict:
    """单响应合并：剧本状态 + 航迹快照 + 最新卡片 + 方案字典 + events 增量。"""
    return simulation_state.snapshot(since=since, limit=limit)


@router.post("/script/start")
async def start_script(ctx: CurrentUser) -> dict:
    """启动/重启剧本（幂等：已运行返回现状不重复拉起；重开重置 tick=0）。"""
    already_running = simulation_state.running
    # 延迟 import：api → simulation.publisher → script/state，保持模块头轻加载
    from app.simulation.publisher import start_publisher
    from app.simulation.script import current_target_count

    if not already_running:
        start_publisher()
    return {
        "already_running": already_running,
        "running": simulation_state.running,
        "tick": simulation_state.tick,
        "started_at": simulation_state.started_at,
        "target_count": current_target_count(),
    }


@router.post("/script/stop")
async def stop_script(ctx: CurrentUser) -> dict:
    """置停剧本（publisher 循环在 ≤1s 内自然退出）。"""
    simulation_state.stop_script()
    return {
        "running": simulation_state.running,
        "tick": simulation_state.tick,
        "started_at": simulation_state.started_at,
    }


@router.post("/situation")
async def push_situation(payload: SituationCardPush) -> dict:
    """态势卡推送入口（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    归一化规则沿用历史 subscriber：裸 card 包装 ``{type:'card', data:…}``
    后入 state（state 分流逻辑不变）；422 走 FastAPI 默认（信封 40001）。
    """
    frame = {"type": "card", "data": payload.model_dump()}
    seq = await simulation_state.append_frame(frame)
    return {"ok": True, "seq": seq}


@router.post("/coa-result")
async def push_coa_result(payload: CoaResultPush) -> dict:
    """方案结果推送入口（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    归一化规则沿用历史 subscriber：``type='coa_result'`` 展平进帧后入
    state（situationId/planText/error 等由模型透传）。帧缺 createTime 时
    服务端盖收帧时刻（北京墙上时间表格格式，对齐 card createTime）——
    W5 方案推演条目的方案时间数据源；调用方自带（extra=allow）以其为准。
    """
    frame = {
        "type": "coa_result",
        "createTime": now_bj_naive().strftime("%Y-%m-%d %H:%M:%S"),
        **payload.model_dump(),
    }
    seq = await simulation_state.append_frame(frame)
    return {"ok": True, "seq": seq}


@router.post("/report-result")
async def push_report_result(payload: ReportResultPush) -> dict:
    """任务简报推送入口（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    归一化规则同 coa-result：``type='report_result'`` 展平进帧后入 state
    （admin 轮询捕获后自动弹简报模态框）。
    """
    frame = {"type": "report_result", **payload.model_dump()}
    seq = await simulation_state.append_frame(frame)
    return {"ok": True, "seq": seq}


@router.get("/target-history")
async def get_target_history(
    uuid: str = Query(min_length=1, max_length=64),
    lastMinutes: str = Query(default="5", max_length=8),
) -> dict:
    """目标历史航迹拉取（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    任务终结简报的取材回调：文书与报告生成智能体经 c2 客户端 GET 本端点
    拉取目标近 lastMinutes 分钟航迹（数据源=track_registry 航迹窗口，受
    窗口 TTL 限制，超窗返回实际存量）。lastMinutes 容错解析 "5"/"5min"
    均收（strip 去 min 后缀取正整数），非法 422（信封 40001）。
    目标不在窗口 404（调用方 None 走降级）。
    """
    raw = lastMinutes.strip().lower().removesuffix("min").strip()
    if not raw.isdigit() or int(raw) < 1:
        raise HTTPException(status_code=422, detail=f"lastMinutes 非法：{lastMinutes!r}")
    minutes = int(raw)

    from app.agent.tracks.window import track_registry

    points = (await track_registry.snapshot([uuid])).get(uuid) or []
    if not points:
        raise HTTPException(status_code=404, detail=f"目标 {uuid} 不在航迹窗口内")
    cutoff = time.time() - minutes * 60
    tracks = [
        {
            "longitude": p["longitude"],
            "latitude": p["latitude"],
            "altitude": p["altitude"],
            "speed": p["speed"],
        }
        for p in points
        if p["t"] >= cutoff
    ] or tracks_fallback(points)
    last = points[-1]
    return {
        "uuid": uuid,
        "type": last["type"],
        "iff": last["iff"],
        "rcs": last["rcs"],
        "tracks": tracks,
        "domain": last["domain"],
    }


def tracks_fallback(points: list[dict]) -> list[dict]:
    """lastMinutes 全窗皆超时（时钟回拨等边界）：返回实际存量防空航迹。"""
    return [
        {
            "longitude": p["longitude"],
            "latitude": p["latitude"],
            "altitude": p["altitude"],
            "speed": p["speed"],
        }
        for p in points
    ]


def _stringify_polygons(data: dict) -> dict:
    """模拟件与真实指控数据结构同步：``border`` / ``assets[].assetsCoordinates``
    / ``zones[].zonesCoordinates`` 两层 list → 三层 JSON 字符串（多边形集合
    外包一层，如 ``"[[[lon,lat],...]]"``）；非 list 值不碰。

    agent 侧客户端 ``app/c2/client.py::_normalize_scenario_polygons`` 互为
    镜像解析（三层字符串 → 两层），两侧格式演进须同步改。
    """
    if isinstance(data.get("border"), list):
        data["border"] = json.dumps([data["border"]])
    for key in ("assets", "zones"):
        items = data.get(key)
        if isinstance(items, list):
            field = f"{key}Coordinates"  # assets→assetsCoordinates / zones→zonesCoordinates
            for item in items:
                if isinstance(item, dict) and isinstance(item.get(field), list):
                    item[field] = json.dumps([item[field]])
    return data


@router.get("/scenario")
async def get_scenario_endpoint() -> dict:
    """海防想定分发（指控平台系统接口：免鉴权；真相源 app/c2/knowledge.py）。

    响应 dict 深拷贝组装：调用方污染不影响真相源；agent 侧消费经
    ``app/c2/client.py`` 回环 GET（失败回退本地直读）。直接返回业务体
    （接口文档 V1.0 3.4.6：信封 data 下即 name/border/assets/zones…，
    无 version 包装层）。多边形字段序列化为真实指控同格式三层 JSON
    字符串（见 _stringify_polygons）。
    """
    return _stringify_polygons(knowledge.get_scenario())


@router.get("/knowledge")
async def get_knowledge_endpoint() -> dict:
    """防御知识库分发（指控平台系统接口：免鉴权），语义同 scenario 端点
    （接口文档 V1.0 3.5.6：信封 data 下即 units/capabilities/…）。"""
    return knowledge.get_knowledge()
