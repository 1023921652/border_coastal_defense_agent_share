"""指控平台仿真 HTTP 端点（/api/v1/c2/*，统一信封见 app/api/envelope.py）。

分两类消费方：
- admin 仿真页（用户消费）：``GET /state`` 1s 轮询全量快照 + events 增量
  （单端点合并防双请求状态撕裂），剧本启停走 POST——以上 CurrentUser 鉴权；
- 指控平台系统接口（系统间消费，免鉴权须部署层网络隔离）：``POST /card``
  态势卡推送 / ``POST /coa-result`` 方案结果推送（真实指控系统按同契约对接，
  agent 侧客户端在 ``app/c2/client.py``）/ ``POST /report-result`` 任务简报
  推送 / ``GET /task-log`` 任务执行日志获取（任务终结闭环回调）/
  ``GET /scenario|knowledge`` 想定与知识库分发（真相源 ``app/c2/knowledge.py``）。

薄包装约定：业务与状态在 ``app/simulation/``，本文件只做路由 + 参数钳位。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from app.auth.deps import CurrentUser
from app.c2 import knowledge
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
    if not already_running:
        # 延迟 import：api → simulation.publisher → script/state，保持模块头轻加载
        from app.simulation.publisher import start_publisher

        start_publisher()
    return {
        "already_running": already_running,
        "running": simulation_state.running,
        "tick": simulation_state.tick,
        "started_at": simulation_state.started_at,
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


@router.post("/card")
async def push_situation_card(payload: SituationCardPush) -> dict:
    """态势卡推送入口（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    归一化规则沿用历史 subscriber：裸 card 包装 ``{type:'card', data:…}``
    后入 state（state 分流逻辑不变）；422 走 FastAPI 默认。
    """
    frame = {"type": "card", "data": payload.model_dump()}
    seq = await simulation_state.append_frame(frame)
    return {"ok": True, "seq": seq}


@router.post("/coa-result")
async def push_coa_result(payload: CoaResultPush) -> dict:
    """方案结果推送入口（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    归一化规则沿用历史 subscriber：``type='coa_result'`` 展平进帧后入
    state（situation_id/md/error/card 摘要由模型透传）。
    """
    frame = {"type": "coa_result", **payload.model_dump()}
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


@router.get("/task-log")
async def get_task_log(
    situation_id: str = Query(min_length=1, max_length=16),
) -> dict:
    """任务执行过程日志获取（指控平台模拟接口：免鉴权，须部署层网络隔离）。

    任务终结闭环的回调查用：文书与报告生成智能体经 c2 客户端 GET 本端点
    拉取该态势关联任务的执行日志（app/simulation/task_log.py 纯函数确定性
    生成，富字段模拟数据）。卡片查找优先进程内存（state.latest_card），miss
    回源 MySQL（admin 重启剧本/长周期态势场景）；无卡片 data=null 返 200
    （GET 语义不抛，调用方 None 走 error 帧）。
    """
    sid = situation_id.strip()
    card = None
    if simulation_state.latest_card and str(
        simulation_state.latest_card.get("situation_id")
    ) == sid:
        card = simulation_state.latest_card
    else:
        from app.situation.repository import get_card_by_uuid

        try:
            card = await get_card_by_uuid(sid)
        except Exception:  # noqa: BLE001 —— 模拟接口：查询故障视同无日志
            logger.warning("[simulation] task-log 卡片回源失败 sid=%s", sid, exc_info=True)
            card = None
    if card is None:
        logger.info("[simulation] task-log 未知态势 sid=%s（data=null）", sid)
        return {"data": None}

    from app.simulation.task_log import build_task_log

    return {"data": build_task_log(sid, card)}


@router.get("/scenario")
async def get_scenario_endpoint() -> dict:
    """海防想定分发（指控平台系统接口：免鉴权；真相源 app/simulation/knowledge.py）。

    响应 dict 深拷贝组装：调用方污染不影响真相源；agent 侧消费经
    ``tool/_shared/c2.py`` 回环 GET（失败回退本地直读）。
    """
    return {"version": knowledge.SCENARIO_VERSION, "data": knowledge.get_scenario()}


@router.get("/knowledge")
async def get_knowledge_endpoint() -> dict:
    """防御知识库分发（指控平台系统接口：免鉴权），语义同 scenario 端点。"""
    return {"version": knowledge.KNOWLEDGE_VERSION, "data": knowledge.get_knowledge()}


@router.get("/tactics")
async def get_tactics_endpoint() -> dict:
    """战术库分发（指控平台系统接口：免鉴权）。

    独立端点而非并入 knowledge：知识库字典随请求直传 operator
    generate_defense_plan（extra=forbid），战术目录混入会被算子 422 拒绝。
    """
    return {"version": knowledge.TACTICS_VERSION, "data": knowledge.get_tactics()}
