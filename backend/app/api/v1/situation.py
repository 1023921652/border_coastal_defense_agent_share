"""处置方案生成 HTTP 入口（POST /api/v3/situation/coa-request + PUT override）。

激活方案生成智能体的入口之一（另一入口为主控对话 route_to_coa @tool）：
admin「指控平台仿真」页「生成方案」按钮确认后下发。结果经
``POST /api/v3/simulation/coa-result`` 端点回流（c2 客户端推送入
/api/v3/simulation/state，admin 轮询展示）。

指挥员编辑链路：``PUT /api/v3/situation/{sid}/coa`` 回写修改后方案
（结构化，同行覆盖 coa_override_json）+ 推 coa_result 帧刷新大屏。

任务终结闭环：``GET /api/v3/situation/task-complete?situation_id=`` 指控
通知任务执行完成（预校验后 fire-and-forget 激活文书与报告生成智能体，
简报经 report_result 帧回流 admin 模态框）；``POST
/api/v3/situation/report-review`` 专家打分与纠错标注回传（同行覆盖
expert_review 列）。

防御语义：situation_id strip（空串 422）；suggestion/constraints 由
pydantic 声明 str 类型兜底（LLM 误传类型在进函数体前被拦），strip +
截断 500/300 字；create_task fire-and-forget 入 _COA_TASKS 防 GC。

历史：曾有配套 WS 端点 /api/v3/situation/stream（下行 card/coa_result 帧
+ 上行 coa_request），随宿主大屏下线整体移除；原 situation:cards Redis
发布订阅链路已改 HTTP 推送。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.auth.deps import CurrentUser
from app.situation.repository import (
    get_coa_record,
    update_coa_override,
    update_expert_review,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["situation"])

# fire-and-forget 方案生成任务集（防 GC；结果经 coa-result 端点回流）
_COA_TASKS: set[asyncio.Task] = set()

# fire-and-forget 简报生成任务集（防 GC；结果经 report-result 端点回流）
_REPORT_TASKS: set[asyncio.Task] = set()

# 值班员处置指令/约束上限（与前端输入 maxlength 对齐；服务端兜底防滥用）
_SUGGESTION_MAX_CHARS = 500
_CONSTRAINTS_MAX_CHARS = 300


def _on_coa_task_done(task: asyncio.Task) -> None:
    _COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] coa task crashed", exc_info=task.exception())


def _on_report_task_done(task: asyncio.Task) -> None:
    _REPORT_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] report task crashed", exc_info=task.exception())


class CoaRequestIn(BaseModel):
    """HTTP coa-request 请求体（admin 仿真页消费；situation_id 为 1~999 纯数字
    字符串，原样透传给方案智能体，勿转 int）。"""

    situation_id: str = Field(min_length=1, max_length=16)
    suggestion: str = ""
    constraints: str = ""


@router.post("/api/v3/situation/coa-request")
async def coa_request_http(payload: CoaRequestIn, ctx: CurrentUser) -> dict:
    """处置方案生成请求（admin 仿真页「生成方案」按钮入口）。

    create_task fire-and-forget 入 _COA_TASKS 防 GC；结果经 coa-result
    端点回流 coa_result 帧（admin 仿真页按帧消费弹方案模态框）。
    """
    sid = payload.situation_id.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")
    suggestion = payload.suggestion.strip()[:_SUGGESTION_MAX_CHARS]
    constraints = payload.constraints.strip()[:_CONSTRAINTS_MAX_CHARS]
    logger.info(
        "[situation-http] coa_request sid=%s eid=%s uid=%s "
        "suggestion=%d字 constraints=%d字",
        sid, ctx.tenant_id, ctx.user_id, len(suggestion), len(constraints),
    )

    # 延迟 import 断环：api 层 → service → agent → tools
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    task = asyncio.create_task(
        generate_and_dispatch(sid, suggestion, constraints), name=f"coa-http-{sid}"
    )
    _COA_TASKS.add(task)
    task.add_done_callback(_on_coa_task_done)
    return {"dispatched": True, "situation_id": sid}


# ============ 指挥员修改后方案回写（PUT override） ============


class CoaOverrideItem(BaseModel):
    """单目标修改后方案（前端提交；字段对齐 operator TargetPlanItem 但宽松校验——
    指挥员有最高决策权，backend 不强校验装备/弹药约束，仅透传存储）。

    展示类字段（name/intent_label/threat_* 等）由前端原样回传，extra=allow 保留。
    """

    model_config = ConfigDict(extra="allow")

    tid: str = Field(min_length=1, max_length=64)
    # operator 原方案单条（structured 语义）；指挥员编辑多条走 soft_kills
    soft_kill: Optional[dict[str, Any]] = None
    soft_kills: Optional[list[dict[str, Any]]] = None
    intercept_layers: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)


class CoaOverrideIn(BaseModel):
    """指挥员修改后方案提交体（关联 situation_id，同行覆盖 coa_override_json）。"""

    model_config = ConfigDict(extra="allow")

    situation_id: str = Field(min_length=1, max_length=16)
    target_plans: list[CoaOverrideItem] = Field(default_factory=list)
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    resource_usage: list[dict[str, Any]] = Field(default_factory=list)
    summary: Optional[dict[str, Any]] = None


@router.put("/api/v3/situation/{sid}/coa")
async def coa_override_http(
    sid: str, payload: CoaOverrideIn, ctx: CurrentUser
) -> dict:
    """指挥员修改后方案回写（同行覆盖 coa_override_json）+ 推 coa_result 帧刷新大屏。

    写库成功即 200（推送失败仅 WARN——写库是真相源，大屏下一拍轮询自然刷新）；
    行不存在 404（态势可能已被顶替）；路径 sid 与 body 不一致 422。
    """
    if sid != payload.situation_id:
        raise HTTPException(status_code=422, detail="路径 sid 与 body.situation_id 不一致")

    record = await get_coa_record(sid)
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")

    override = payload.model_dump()
    logger.info(
        "[situation-http] coa_override sid=%s eid=%s uid=%s targets=%d",
        sid, ctx.tenant_id, ctx.user_id, len(override.get("target_plans") or []),
    )

    try:
        ok = await update_coa_override(sid, override)
    except Exception:  # noqa: BLE001 —— SQL 故障走 500（写库是本端点核心语义）
        logger.exception("[situation-http] override 写库失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="回写数据库失败，请稍后重试")
    if not ok:
        raise HTTPException(status_code=500, detail="回写未命中行")

    # 延迟 import 断环（同 coa_request_http）：推帧刷新大屏（失败仅 WARN）
    from app.agent.subagent.coa_agent.service import refresh_override_and_publish

    if not await refresh_override_and_publish(sid):
        logger.warning("[situation-http] override 帧推送失败 sid=%s（写库已成功）", sid)

    return {"dispatched": True, "situation_id": sid}


# ============ 任务终结闭环（简报生成 + 专家评审） ============


@router.get("/api/v3/situation/task-complete")
async def task_complete_http(
    ctx: CurrentUser, situation_id: str = Query(min_length=1, max_length=16)
) -> dict:
    """任务终结通知（指控平台语义：GET 传送态势 id 通知该态势关联任务执行完成）。

    admin 仿真页「任务终结」按钮入口。预校验（卡片不存在 404 / 尚无处置
    方案 400——无方案的任务无可复盘内容）后 create_task fire-and-forget
    激活文书与报告生成智能体（拉执行日志 + 读方案 → 简报 md → 回填 →
    report_result 帧回流 admin 简报模态框）。service 层 in-flight 去重，
    本端点对重复终结恒返 dispatched（语义同 coa-request）。
    """
    sid = situation_id.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")

    try:
        record = await get_coa_record(sid)
    except Exception:  # noqa: BLE001 —— 预校验查询故障走 500（快速失败）
        logger.exception("[situation-http] task-complete 预校验查询失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="态势记录查询失败，请稍后重试")
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")
    if not record.get("coa_md"):
        raise HTTPException(status_code=400, detail="该态势尚无处置方案，不能终结")

    logger.info(
        "[situation-http] task_complete sid=%s eid=%s uid=%s", sid, ctx.tenant_id, ctx.user_id
    )
    # 延迟 import 断环（同 coa_request_http）：api → service → agent
    from app.agent.subagent.report_agent.service import generate_and_dispatch as report_dispatch

    task = asyncio.create_task(report_dispatch(sid), name=f"report-http-{sid}")
    _REPORT_TASKS.add(task)
    task.add_done_callback(_on_report_task_done)
    return {"dispatched": True, "situation_id": sid}


class ReportReviewIn(BaseModel):
    """专家评审提交体（admin 简报模态框「提交评审」）。

    score 为 1~5 整数分；annotations 为纠错标注条目（自由文本，可空）；
    comment 为总评。extra=allow 容忍前端字段演进，整包落 expert_review 列。
    """

    model_config = ConfigDict(extra="allow")

    situation_id: str = Field(min_length=1, max_length=16)
    score: int = Field(ge=1, le=5)
    annotations: list[str] = Field(default_factory=list)
    comment: str = ""


@router.post("/api/v3/situation/report-review")
async def report_review_http(payload: ReportReviewIn, ctx: CurrentUser) -> dict:
    """专家打分与纠错标注回传（指挥端 → 智能体平台，同行覆盖 expert_review）。

    评审体全量落 situation_cards.expert_review（score/annotations/comment
    + 提交者/时刻审计），供后续知识增强智能体消费。卡片不存在 404（态势
    可能已被顶替）；写库失败 500（评审不可丢，不静默）。
    """
    sid = payload.situation_id.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")

    record = await get_coa_record(sid)
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")

    review = payload.model_dump()
    review["situation_id"] = sid
    review["reviewer_tenant_id"] = ctx.tenant_id
    review["reviewer_user_id"] = ctx.user_id
    logger.info(
        "[situation-http] report_review sid=%s eid=%s uid=%s score=%d annotations=%d",
        sid, ctx.tenant_id, ctx.user_id, payload.score, len(payload.annotations),
    )

    try:
        ok = await update_expert_review(sid, review)
    except Exception:  # noqa: BLE001 —— 写库是本端点核心语义
        logger.exception("[situation-http] expert_review 写库失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="评审保存失败，请稍后重试")
    if not ok:
        raise HTTPException(status_code=500, detail="评审保存未命中行")

    return {"saved": True, "situation_id": sid}

