"""处置方案与任务链 HTTP 入口（接口文档 V1.0 6.3/6.4/6.5）。

方案生成入口之一（另一入口为主控对话 route_to_coa @tool，自动研判
威胁跃变为第三入口）：admin「指控平台仿真」页「生成方案」按钮确认后
下发 ``POST /api/v1/agent/coa-request``（目标 uuid 列表）。结果经
``POST /api/v1/c2/coa-result`` 端点回流（c2 客户端推送入
/api/v1/c2/state，admin 轮询展示）。

指挥员编辑链路：``PUT /api/v1/agent/situation/{sid}/coa`` 回写修改后
方案（与算子方案同构五键，同行覆盖 coa_override_json）+ 推 coa_result
帧刷新大屏。

任务链（V1.0 6.4/6.5）：
- ``POST /api/v1/agent/task`` 指控下发任务推送——**taskId 由指控载荷
  携带**（backend 校验后按 taskId upsert 落库回显，不取号；同 taskId
  重推覆盖 plan_json/create_time，report 列保留）。同步推送无人协同
  平台本期不实现（文档第 4 章空，转发点预留 no-op 注释）。
- ``GET /api/v1/agent/task-complete?taskId=`` 任务终结通知（预校验任务
  存在 404 快速失败后 fire-and-forget 激活文书与报告生成智能体，简报
  经 report_result 帧回流 admin 模态框）。
- ``POST /api/v1/agent/situation/report-review`` 专家评审回传——针对该
  态势实际下发的处置方案逐目标评合理性，整包同行覆盖 expert_review 列。
- ``GET /api/v1/agent/situation/{sid}/coa`` 回读方案与已评审内容（评审
  弹窗刷新/回看的数据源，MySQL 真相源）。响应统一信封见 app/api/envelope.py。

鉴权：coa-request / task / task-complete / report-review / GET coa 端点
免鉴权（系统间接口，须部署层网络隔离；认证预留本期不实现）；PUT coa
保留 CurrentUser（指挥员内部操作，admin 携 token）。

防御语义：targets 逐元素 strip（全空 422）；suggestions/constraints 由
pydantic 声明 str 类型兜底，strip + 截断 500/300 字；create_task
fire-and-forget 入 _COA_TASKS/_REPORT_TASKS 防 GC。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from app.auth.deps import CurrentUser
from app.situation.repository import (
    get_coa_record,
    get_task,
    update_coa_override,
    update_expert_review,
    upsert_task,
)

logger = logging.getLogger(__name__)

# 响应统一信封由 app/api/envelope.py 的 EnvelopeMiddleware 按前缀包装（非 route_class）
router = APIRouter(tags=["situation"])

# fire-and-forget 方案生成任务集（防 GC；结果经 coa-result 端点回流）
_COA_TASKS: set[asyncio.Task] = set()

# fire-and-forget 简报生成任务集（防 GC；结果经 report-result 端点回流）
_REPORT_TASKS: set[asyncio.Task] = set()

# 值班员处置指令/约束上限（与前端输入 maxlength 对齐；服务端兜底防滥用）
_SUGGESTION_MAX_CHARS = 500
_CONSTRAINTS_MAX_CHARS = 300

_DATETIME_FMT = "%Y-%m-%d %H:%M:%S"


def _on_coa_task_done(task: asyncio.Task) -> None:
    _COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] coa task crashed", exc_info=task.exception())


def _on_report_task_done(task: asyncio.Task) -> None:
    _REPORT_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] report task crashed", exc_info=task.exception())


class CoaRequestIn(BaseModel):
    """HTTP coa-request 请求体（admin 仿真页消费，接口文档 6.3）。

    targets 为目标 uuid 列表（研判卡片 targets[].uuid）；键名 suggestions/
    constraints 按文档（服务内部与算子追加段消费）。
    """

    targets: list[str] = Field(min_length=1, max_length=50)
    suggestions: str = ""
    constraints: str = ""

    @model_validator(mode="after")
    def _targets_non_blank(self) -> "CoaRequestIn":
        cleaned = [t.strip() for t in self.targets if t and t.strip()]
        if not cleaned:
            raise ValueError("targets 须含至少一个非空白目标 uuid")
        self.targets = cleaned
        return self


@router.post("/api/v1/agent/coa-request")
async def coa_request_http(payload: CoaRequestIn) -> dict:
    """处置方案生成请求（admin 仿真页「生成方案」按钮入口；免鉴权，须部署层网络隔离）。

    create_task fire-and-forget 入 _COA_TASKS 防 GC；结果经 coa-result
    端点回流 coa_result 帧（admin 仿真页按帧消费弹方案模态框）。
    """
    suggestions = payload.suggestions.strip()[:_SUGGESTION_MAX_CHARS]
    constraints = payload.constraints.strip()[:_CONSTRAINTS_MAX_CHARS]
    logger.info(
        "[situation-http] coa_request targets=%s caller=anonymous "
        "suggestions=%d字 constraints=%d字",
        payload.targets, len(suggestions), len(constraints),
    )

    # 延迟 import 断环：api 层 → service → 算子客户端
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    task = asyncio.create_task(
        generate_and_dispatch(payload.targets, suggestions, constraints),
        name=f"coa-http-{'-'.join(payload.targets)}",
    )
    _COA_TASKS.add(task)
    task.add_done_callback(_on_coa_task_done)
    return {"dispatched": True}


# ============ 任务推送（V1.0 6.4：指控下发任务） ============


class TaskPlanPush(BaseModel):
    """任务定稿方案（指控侧方案模态框「下发任务」提交的定稿版）。

    与算子方案六键同构；宽松校验透传落库（plan_json 原文是简报取材
    真相源），extra=allow 容忍字段演进。
    """

    model_config = ConfigDict(extra="allow")

    headline: Optional[str] = None
    summary: Optional[dict] = None
    targetPlans: Optional[list] = None
    timeline: Optional[list] = None
    resourceUsage: Optional[list] = None
    planText: Optional[str] = None


class TaskPush(BaseModel):
    """任务推送体（POST /api/v1/agent/task，接口文档 6.4）。

    taskId 由指控侧生成（admin 本地取号 1~9999 循环 / 真实指控系统
    自有编号体系），backend 只校验回显不取号。createTime 为北京时间
    表格格式字符串。
    """

    taskId: str = Field(min_length=1, max_length=64)
    situationId: str = Field(min_length=1, max_length=16)
    createTime: str
    plan: TaskPlanPush

    @model_validator(mode="after")
    def _check_create_time(self) -> "TaskPush":
        try:
            datetime.strptime(self.createTime, _DATETIME_FMT)
        except ValueError as e:
            raise ValueError(f"createTime 须为 {_DATETIME_FMT} 格式") from e
        return self


@router.post("/api/v1/agent/task")
async def task_push_http(payload: TaskPush) -> dict:
    """任务推送（指控下发任务时调用；免鉴权，须部署层网络隔离）。

    按 taskId upsert 落库（同 taskId 重推覆盖 situation_id/plan_json/
    create_time，report 列保留——简报对既往执行负责）+ 回显 taskId。
    无人协同平台转发本期不实现（文档第 4 章空；落地时在此追加转发调用）。
    """
    # 同步推送无人协同平台：接口文档第 4 章预留，本期 no-op
    logger.info(
        "[situation-http] task_push taskId=%s situationId=%s caller=anonymous",
        payload.taskId, payload.situationId,
    )
    try:
        await upsert_task(
            task_id=payload.taskId,
            situation_id=payload.situationId,
            plan_json=payload.plan.model_dump(),
            create_time=datetime.strptime(payload.createTime, _DATETIME_FMT),
        )
    except Exception:  # noqa: BLE001 —— 落库是本端点核心语义
        logger.exception("[situation-http] task_push 落库失败 taskId=%s", payload.taskId)
        raise HTTPException(status_code=500, detail="任务落库失败，请稍后重试")
    return {"ok": True, "taskId": payload.taskId}


# ============ 任务终结（V1.0 6.5：task-complete → 简报） ============


@router.get("/api/v1/agent/task-complete")
async def task_complete_http(taskId: str = Query(min_length=1, max_length=64)) -> dict:
    """任务终结通知（指控平台语义：GET 传送 taskId 通知任务执行完成；免鉴权）。

    admin 仿真页「任务终结」按钮入口。预校验（任务不存在 404 快速失败）
    后 create_task fire-and-forget 激活文书与报告生成智能体（取任务定稿
    方案 + 关联卡 + 各目标历史航迹 → 简报 md → 回填 → report_result 帧回流
    admin 简报模态框）。service 层 in-flight 去重，本端点对重复终结恒返 ok。
    """
    tid = taskId.strip()
    if not tid:
        raise HTTPException(status_code=422, detail="taskId 不能为空")

    try:
        task = await get_task(tid)
    except Exception:  # noqa: BLE001 —— 预校验查询故障走 500（快速失败）
        logger.exception("[situation-http] task-complete 预校验查询失败 taskId=%s", tid)
        raise HTTPException(status_code=500, detail="任务查询失败，请稍后重试")
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务 {tid} 不存在")

    logger.info("[situation-http] task_complete taskId=%s caller=anonymous", tid)
    # 延迟 import 断环（同 coa_request_http）：api → service → agent
    from app.agent.subagent.report_agent.service import generate_and_dispatch as report_dispatch

    task = asyncio.create_task(report_dispatch(tid), name=f"report-http-{tid}")
    _REPORT_TASKS.add(task)
    task.add_done_callback(_on_report_task_done)
    return {"ok": True}


# ============ 指挥员修改后方案回写（PUT override） ============


class CoaOverrideIn(BaseModel):
    """指挥员修改后方案提交体（与算子方案五键同构，同行覆盖
    coa_override_json）。

    extra=allow 宽松透传——指挥员有最高决策权，backend 不强校验装备/
    弹药约束；展示类字段由前端原样回传。定稿版作为 POST /agent/task 的
    plan 载荷下发。"""

    model_config = ConfigDict(extra="allow")

    situationId: str = Field(min_length=1, max_length=16)
    summary: Optional[dict] = None
    targetPlans: Optional[list] = None
    timeline: Optional[list] = None
    resourceUsage: Optional[list] = None
    planText: Optional[str] = None


@router.put("/api/v1/agent/situation/{sid}/coa")
async def coa_override_http(
    sid: str, payload: CoaOverrideIn, ctx: CurrentUser
) -> dict:
    """指挥员修改后方案回写（同行覆盖 coa_override_json）+ 推 coa_result 帧刷新大屏。

    写库成功即 200（推送失败仅 WARN——写库是真相源，大屏下一拍轮询自然刷新）；
    行不存在 404（态势可能已被顶替）；尚无生成方案 400（修改的前提是已有
    方案）；路径 sid 与 body 不一致 422。
    """
    if sid != payload.situationId:
        raise HTTPException(status_code=422, detail="路径 sid 与 body.situationId 不一致")

    record = await get_coa_record(sid)
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")
    if not record.get("coa_structured_json"):
        raise HTTPException(status_code=400, detail="该态势尚无处置方案，不能修改")

    override = payload.model_dump()
    logger.info(
        "[situation-http] coa_override sid=%s eid=%s uid=%s",
        sid, ctx.tenant_id, ctx.user_id,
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

    return {"dispatched": True, "situationId": sid}


@router.get("/api/v1/agent/situation/{sid}/coa")
async def coa_record_http(sid: str) -> dict:
    """处置方案与专家评审回读（评审弹窗刷新/回看数据源；免鉴权，认证预留）。

    MySQL 真相源直传四键：structured（算子生成版五键）/ override（指挥员
    修改版，None=未修改）/ expert_review（已评审内容，None=未评审）。
    卡片不存在 404（态势可能已被顶替）；查询故障 500。评审 UI 的方案
    展示取 override ?? structured（实际下发版）。
    """
    sid = sid.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")

    try:
        record = await get_coa_record(sid)
    except Exception:  # noqa: BLE001 —— 查询故障走 500（快速失败）
        logger.exception("[situation-http] coa 回读查询失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="态势记录查询失败，请稍后重试")
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")

    return {
        "situationId": sid,
        "structured": record.get("coa_structured_json"),
        "override": record.get("coa_override_json"),
        "expert_review": record.get("expert_review"),
    }


# ============ 专家评审回传 ============


class TargetReviewItem(BaseModel):
    """单目标评审：合理性判定 + 不合理时的结构化调整意见。

    extra=forbid 严格拒脏键（人工表单契约；override 模型的 allow 是
    编辑透传语义，两者刻意不同）。战术关联字段已随战术库退役删除。
    """

    model_config = ConfigDict(extra="forbid")

    uuid: str = Field(min_length=1, max_length=64)
    verdict: Literal["reasonable", "unreasonable"]
    tactic_note: str = Field(default="", max_length=500)
    equipment_note: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _unreasonable_needs_opinion(self) -> "TargetReviewItem":
        """判不合理必须至少一条调整意见（战术/装备说明），
        防止只打差评不给可执行意见。"""
        if self.verdict == "unreasonable" and not (
            self.tactic_note.strip() or self.equipment_note.strip()
        ):
            raise ValueError("verdict=unreasonable 须至少提供一条调整意见")
        return self


class ExpertReviewIn(BaseModel):
    """专家评审提交体（admin 简报模态框「提交评审」）。

    评审核心是**处置方案合理性**：target_reviews 逐目标判定（对应实际
    下发方案的 targetPlans，端点层交叉校验 uuid），score 1~5 为方案合理
    性总分，comment 为总评。整包落 expert_review 列。
    """

    model_config = ConfigDict(extra="forbid")

    situationId: str = Field(min_length=1, max_length=16)
    score: int = Field(ge=1, le=5)
    target_reviews: list[TargetReviewItem] = Field(default_factory=list)
    comment: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _no_duplicate_uuid(self) -> "ExpertReviewIn":
        uuids = [item.uuid for item in self.target_reviews]
        if len(uuids) != len(set(uuids)):
            raise ValueError("target_reviews 存在重复 uuid")
        return self


@router.post("/api/v1/agent/situation/report-review")
async def report_review_http(payload: ExpertReviewIn) -> dict:
    """专家评审回传（指挥端 → 智能体平台，同行覆盖 expert_review；免鉴权）。

    评审体全量落 situation_cards.expert_review（score/target_reviews 逐
    目标 verdict 与调整意见/comment + 提交者/时刻审计）。校验链：
    pydantic（score 范围/verdict 枚举/不合理须意见/uuid 去重）
    → 卡片不存在 404 → uuid 交叉校验（评审目标必须 ⊆ 实际下发方案的
    targetPlans（override 优先），未知 uuid 422 带明细）→ 无方案 400。
    写库失败 500（评审不可丢，不静默）。免鉴权期提交者审计字段
    （reviewer_tenant_id/reviewer_user_id）置 null，认证启用后回填。
    """
    sid = payload.situationId.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")

    try:
        record = await get_coa_record(sid)
    except Exception:  # noqa: BLE001 —— 预校验查询故障走 500（快速失败）
        logger.exception("[situation-http] report-review 预校验查询失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="态势记录查询失败，请稍后重试")
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")

    plan = record.get("coa_override_json") or record.get("coa_structured_json")
    if not plan:
        raise HTTPException(status_code=400, detail="该态势尚无处置方案，不能评审")
    plan_uuids = {
        tp.get("uuid") for tp in (plan.get("targetPlans") or []) if isinstance(tp, dict)
    }
    unknown = [item.uuid for item in payload.target_reviews if item.uuid not in plan_uuids]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"评审目标不在该态势处置方案中：{', '.join(unknown)}",
        )

    review: dict[str, Any] = payload.model_dump()
    review["situationId"] = sid
    review["reviewer_tenant_id"] = None
    review["reviewer_user_id"] = None
    logger.info(
        "[situation-http] report_review sid=%s caller=anonymous score=%d "
        "targets=%d unreasonable=%d",
        sid,
        payload.score,
        len(payload.target_reviews),
        sum(1 for i in payload.target_reviews if i.verdict == "unreasonable"),
    )

    try:
        ok = await update_expert_review(sid, review)
    except Exception:  # noqa: BLE001 —— 写库是本端点核心语义
        logger.exception("[situation-http] expert_review 写库失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="评审保存失败，请稍后重试")
    if not ok:
        raise HTTPException(status_code=500, detail="评审保存未命中行")

    return {"saved": True, "situationId": sid}
