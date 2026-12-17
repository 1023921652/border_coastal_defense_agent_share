"""处置方案与任务链 HTTP 入口（接口文档 6.2/6.4/6.5）。

方案生成入口之一（另一入口为主控对话 route_to_coa @tool，自动研判
威胁跃变为第三入口）：admin「指控平台仿真」页「生成方案」按钮确认后
下发 ``POST /api/v1/agent/coa-request``（targets 目标/目标组异构列表
+ suggestions）。结果经 ``POST /api/v1/c2/coa-result`` 端点回流（c2
客户端推送入 /api/v1/c2/state，admin 轮询展示）。

任务链（6.4/6.5）：
- ``POST /api/v1/agent/coa-post`` 方案任务下发——指控员下发任务时调用
  （无论是否调整过 3.3 推送的方案）。**taskId 由指控侧生成**（admin
  本地取号 1~9999 循环 / 真实指控系统自有编号体系），backend 按 taskId
  upsert 落库（同 taskId 重推覆盖，report 列保留）+ override 落库（含
  taskId 审计）+ c2 客户端回环推三键帧刷新大屏（失败仅 WARN——DB 是
  真相源）。
- ``GET /api/v1/agent/task-complete?taskId=`` 任务终结通知（预校验任务
  存在 404 快速失败后 fire-and-forget 激活文书与报告生成智能体，简报
  经 report_result 帧回流 admin 模态框）。
- ``POST /api/v1/agent/situation/report-review`` 专家评审回传——针对该
  态势实际下发的处置方案逐目标评合理性，整包同行覆盖 expert_review 列。
- ``GET /api/v1/agent/situation/{sid}/coa`` 回读方案与已评审内容（评审
  弹窗刷新/回看的数据源，MySQL 真相源）。响应统一信封见 app/api/envelope.py。

鉴权：本文件端点全部免鉴权（系统间接口，须部署层网络隔离；认证预留
本期不实现）。

防御语义：targets 异构元素逐层 strip（空白/空组/跨组重复 422→40001）；
suggestions 由 pydantic 声明 str 类型兜底，strip + 截断 500 字；
create_task fire-and-forget 入 _COA_TASKS/_REPORT_TASKS 防 GC。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.core.time import now_bj_naive
from app.simulation.schemas import TargetPlanPush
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

# 值班员处置指令上限（与前端输入 maxlength 对齐；服务端兜底防滥用）
_SUGGESTION_MAX_CHARS = 500


def _on_coa_task_done(task: asyncio.Task) -> None:
    _COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] coa task crashed", exc_info=task.exception())


def _on_report_task_done(task: asyncio.Task) -> None:
    _REPORT_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] report task crashed", exc_info=task.exception())


class CoaRequestIn(BaseModel):
    """HTTP coa-request 请求体（admin 仿真页消费，接口文档 6.2）。

    targets 为目标/目标组异构列表：元素 str=单目标 uuid（研判卡片
    targets[].uuid），list[str]=目标组（组内单次算子调用共享弹药额度）。
    """

    targets: list[str | list[str]] = Field(min_length=1, max_length=50)
    suggestions: str = ""

    @model_validator(mode="after")
    def _targets_non_blank(self) -> "CoaRequestIn":
        """逐元素清洗：str strip 非空；组非空且内部 strip 非空；跨元素
        uuid 全局去重（同一目标不得重复出现在单目标/组之间）。"""
        cleaned: list[str | list[str]] = []
        seen: set[str] = set()
        for item in self.targets:
            group = [item] if isinstance(item, str) else item
            stripped = [str(g).strip() for g in group]
            if not stripped or any(not g for g in stripped):
                raise ValueError("targets 元素与组内 uuid 均须非空白")
            for g in stripped:
                if g in seen:
                    raise ValueError(f"目标 uuid 跨元素重复：{g}")
                seen.add(g)
            cleaned.append(stripped[0] if isinstance(item, str) else stripped)
        self.targets = cleaned
        return self


@router.post("/api/v1/agent/coa-request")
async def coa_request_http(payload: CoaRequestIn) -> dict:
    """处置方案生成请求（admin 仿真页「生成方案」按钮入口；免鉴权，须部署层网络隔离）。

    create_task fire-and-forget 入 _COA_TASKS 防 GC；结果经 coa-result
    端点回流 coa_result 帧（admin 仿真页按帧消费弹方案模态框）。
    """
    suggestions = payload.suggestions.strip()[:_SUGGESTION_MAX_CHARS]
    flat = [g if isinstance(g, str) else "-".join(g) for g in payload.targets]
    logger.info(
        "[situation-http] coa_request targets=%s caller=anonymous suggestions=%d字",
        flat, len(suggestions),
    )

    # 延迟 import 断环：api 层 → service → 算子客户端
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    task = asyncio.create_task(
        generate_and_dispatch(payload.targets, suggestions),
        name=f"coa-http-{'-'.join(flat)}",
    )
    _COA_TASKS.add(task)
    task.add_done_callback(_on_coa_task_done)
    return {"dispatched": True}


# ============ 任务下发（coa-post，接口 6.4：指控员下发任务） ============


class CoaPostIn(BaseModel):
    """方案任务下发体（接口文档 6.4：无论指控员是否调整过 3.3 推送的
    方案，下发任务时都调本端点）。

    targetPlans 与算子输出/coa-result 帧/override 落库四处同构
    （TargetPlanPush 逐项校验，不合规 422→信封 40001）。幂等：同 taskId
    重推覆盖，简报表列保留。
    """

    taskId: str = Field(min_length=1, max_length=64)
    situationId: str = Field(min_length=1, max_length=4, pattern=r"^[0-9]+$")
    headline: str = Field(min_length=1, max_length=60)
    targetPlans: list[TargetPlanPush] = Field(min_length=1)

    @field_validator("taskId")
    @classmethod
    def _task_id_not_blank(cls, v: str) -> str:
        # 纯空白 taskId 落库后永远无法终结（task-complete 侧 strip 即拒），
        # 入口统一 strip 拒绝 + 归一（与 task-complete 语义对齐）
        v = v.strip()
        if not v:
            raise ValueError("taskId 不能为空白")
        return v

    @model_validator(mode="after")
    def _check_sid(self) -> "CoaPostIn":
        """situationId 1~9999 循环取号口径（同态势卡/coa-result）。"""
        if not 1 <= int(self.situationId) <= 9999:
            raise ValueError("situationId 须为 1~9999 纯数字")
        return self


@router.post("/api/v1/agent/coa-post")
async def coa_post_http(payload: CoaPostIn) -> dict:
    """方案任务下发（免鉴权，须部署层网络隔离）。

    三步（落库失败 500 不静默，对齐任务链铁律）：
    ① override 落库（含 taskId 审计；卡片行不存在 404——态势可能已被
       顶替）；
    ② agent_tasks 按 taskId upsert（plan_json 三键，简报取材真相源；
       同 taskId 重推覆盖 plan_json/create_time，report_md/report_at
       保留——简报对既往执行负责）；
    ③ c2 客户端回环推 coa-result 三键帧入 state（大屏刷新；复用端点
       归一化/createTime 盖章/幂等短路；失败仅 WARN——DB 是真相源，
       下一拍轮询自然刷新）。
    """
    sid = payload.situationId
    try:
        record = await get_coa_record(sid)
    except Exception:  # noqa: BLE001 —— 预校验查询故障走 500（快速失败）
        logger.exception("[situation-http] coa-post 预校验查询失败 sid=%s", sid)
        raise HTTPException(status_code=500, detail="态势记录查询失败，请稍后重试")
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")

    target_plans = [tp.model_dump() for tp in payload.targetPlans]
    override = {
        "taskId": payload.taskId,
        "situationId": sid,
        "headline": payload.headline,
        "targetPlans": target_plans,
    }
    plan_json = {
        "situationId": sid,
        "headline": payload.headline,
        "targetPlans": target_plans,
    }
    try:
        ok = await update_coa_override(sid, override)
        if not ok:
            raise RuntimeError("override 写入未命中行")
        await upsert_task(
            task_id=payload.taskId,
            situation_id=sid,
            plan_json=plan_json,
            create_time=now_bj_naive(),
        )
    except Exception:  # noqa: BLE001 —— 落库是本端点核心语义
        logger.exception("[situation-http] coa_post 落库失败 taskId=%s sid=%s",
                         payload.taskId, sid)
        raise HTTPException(status_code=500, detail="任务落库失败，请稍后重试")

    logger.info(
        "[situation-http] coa_post taskId=%s sid=%s headline=%s tasks=%d caller=anonymous",
        payload.taskId, sid, payload.headline, len(target_plans),
    )

    # 延迟 import 断环（同 coa_request_http）：回环推帧刷新大屏（失败仅 WARN）
    from app.c2 import client as c2

    frame = {"situationId": sid, "headline": payload.headline,
             "targetPlans": target_plans}
    if not await c2.push_coa_result(frame):
        logger.warning(
            "[situation-http] coa-post 帧推送失败（写库已成功）taskId=%s sid=%s",
            payload.taskId, sid,
        )
    return {"ok": True}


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


# ============ 方案回读 ============


@router.get("/api/v1/agent/situation/{sid}/coa")
async def coa_record_http(sid: str) -> dict:
    """处置方案与专家评审回读（评审弹窗刷新/回看数据源；免鉴权，认证预留）。

    MySQL 真相源直传四键：structured（算子生成版 {situationId, headline,
    targetPlans}）/ override（coa-post 下发版，含 taskId 审计，
    None=未下发）/ expert_review（已评审内容，None=未评审）。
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
    plan_uuids: set[str] = set()
    for tp in (plan.get("targetPlans") or []):
        if isinstance(tp, dict):
            plan_uuids.update(tp.get("targetUuids") or ())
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
