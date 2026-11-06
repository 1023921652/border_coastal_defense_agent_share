"""处置方案生成 HTTP 入口（POST /api/v1/agent/situation/coa-request + PUT override）。

激活方案生成智能体的入口之一（另一入口为主控对话 route_to_coa @tool）：
admin「指控平台仿真」页「生成方案」按钮确认后下发。结果经
``POST /api/v1/c2/coa-result`` 端点回流（c2 客户端推送入
/api/v1/c2/state，admin 轮询展示）。

指挥员编辑链路：``PUT /api/v1/agent/situation/{sid}/coa`` 回写修改后方案
（结构化，同行覆盖 coa_override_json）+ 推 coa_result 帧刷新大屏。

任务终结闭环：``GET /api/v1/agent/situation/task-complete?situation_id=`` 指控
通知任务执行完成（预校验后 fire-and-forget 激活文书与报告生成智能体，
简报经 report_result 帧回流 admin 模态框）；``POST
/api/v1/agent/situation/report-review`` 专家评审回传——针对该态势实际下发
的处置指令（override 优先）逐目标评合理性，不合理时给结构化调整意见
（建议战术/战术说明/装备执行建议），整包同行覆盖 expert_review 列；
``GET /api/v1/agent/situation/{sid}/coa`` 回读方案与已评审内容（评审弹窗
刷新/回看的数据源，MySQL 真相源）。响应统一信封见 app/api/envelope.py。

鉴权：coa-request / task-complete / report-review / GET coa 四端点免鉴权
（对接文档 docs/http-api-spec.md 认证预留，本期不实现）；PUT coa 保留
CurrentUser（指挥员内部操作，admin 携 token）。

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
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.auth.deps import CurrentUser
from app.c2.knowledge import get_tactics
from app.situation.repository import (
    get_coa_record,
    update_coa_override,
    update_expert_review,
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


@router.post("/api/v1/agent/situation/coa-request")
async def coa_request_http(payload: CoaRequestIn) -> dict:
    """处置方案生成请求（admin 仿真页「生成方案」按钮入口；免鉴权，认证预留）。

    create_task fire-and-forget 入 _COA_TASKS 防 GC；结果经 coa-result
    端点回流 coa_result 帧（admin 仿真页按帧消费弹方案模态框）。
    """
    sid = payload.situation_id.strip()
    if not sid:
        raise HTTPException(status_code=422, detail="situation_id 不能为空")
    suggestion = payload.suggestion.strip()[:_SUGGESTION_MAX_CHARS]
    constraints = payload.constraints.strip()[:_CONSTRAINTS_MAX_CHARS]
    logger.info(
        "[situation-http] coa_request sid=%s caller=anonymous "
        "suggestion=%d字 constraints=%d字",
        sid, len(suggestion), len(constraints),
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
    """单目标修改后处置指令（前端提交；与生成态 CoaStructuredOutput.targets
    同构但宽松校验——指挥员有最高决策权，backend 不强校验装备/弹药约束，
    仅透传存储；tactic_ids 战术关联为指令必含项，前端编辑器保证 ≥1）。

    展示类字段（name/policy_note 等）由前端原样回传，extra=allow 保留。
    """

    model_config = ConfigDict(extra="allow")

    tid: str = Field(min_length=1, max_length=64)
    tactic_ids: list[str] = Field(default_factory=list)
    tactics: str = ""
    soft_kills: Optional[list[dict[str, Any]]] = None
    intercept_layers: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)


class CoaOverrideIn(BaseModel):
    """指挥员修改后处置指令提交体（targets-only 下发载荷，同行覆盖
    coa_override_json；与生成态同构，无全局键）。"""

    model_config = ConfigDict(extra="allow")

    situation_id: str = Field(min_length=1, max_length=16)
    targets: list[CoaOverrideItem] = Field(default_factory=list)


@router.put("/api/v1/agent/situation/{sid}/coa")
async def coa_override_http(
    sid: str, payload: CoaOverrideIn, ctx: CurrentUser
) -> dict:
    """指挥员修改后处置指令回写（同行覆盖 coa_override_json）+ 推 coa_result 帧刷新大屏。

    写库成功即 200（推送失败仅 WARN——写库是真相源，大屏下一拍轮询自然刷新）；
    行不存在 404（态势可能已被顶替）；尚无生成方案 400（无 structured 的
    override 帧会被 CoaResultPush structured|error 校验拒收，且修改的前提
    是已有方案）；路径 sid 与 body 不一致 422。
    """
    if sid != payload.situation_id:
        raise HTTPException(status_code=422, detail="路径 sid 与 body.situation_id 不一致")

    record = await get_coa_record(sid)
    if record is None:
        raise HTTPException(status_code=404, detail="态势记录不存在或已过期")
    if not record.get("coa_structured_json"):
        raise HTTPException(status_code=400, detail="该态势尚无处置方案，不能修改")

    override = payload.model_dump()
    logger.info(
        "[situation-http] coa_override sid=%s eid=%s uid=%s targets=%d",
        sid, ctx.tenant_id, ctx.user_id, len(override.get("targets") or []),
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


@router.get("/api/v1/agent/situation/{sid}/coa")
async def coa_record_http(sid: str) -> dict:
    """处置方案与专家评审回读（评审弹窗刷新/回看数据源；免鉴权，认证预留）。

    MySQL 真相源直传四键：structured（智能体生成版）/ override（指挥员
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
        "situation_id": sid,
        "structured": record.get("coa_structured_json"),
        "override": record.get("coa_override_json"),
        "expert_review": record.get("expert_review"),
    }


# ============ 任务终结闭环（简报生成 + 专家评审） ============


@router.get("/api/v1/agent/situation/task-complete")
async def task_complete_http(
    situation_id: str = Query(min_length=1, max_length=16),
) -> dict:
    """任务终结通知（指控平台语义：GET 传送态势 id 通知任务执行完成；免鉴权，认证预留）。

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
    if not record.get("coa_structured_json"):
        raise HTTPException(status_code=400, detail="该态势尚无处置方案，不能终结")

    logger.info(
        "[situation-http] task_complete sid=%s caller=anonymous", sid
    )
    # 延迟 import 断环（同 coa_request_http）：api → service → agent
    from app.agent.subagent.report_agent.service import generate_and_dispatch as report_dispatch

    task = asyncio.create_task(report_dispatch(sid), name=f"report-http-{sid}")
    _REPORT_TASKS.add(task)
    task.add_done_callback(_on_report_task_done)
    return {"dispatched": True, "situation_id": sid}


class TargetReviewItem(BaseModel):
    """单目标评审：合理性判定 + 不合理时的结构化调整意见。

    extra=forbid 严格拒脏键（人工表单契约；override 模型的 allow 是
    LLM/编辑透传语义，两者刻意不同）。
    """

    model_config = ConfigDict(extra="forbid")

    tid: str = Field(min_length=1, max_length=64)
    verdict: Literal["reasonable", "unreasonable"]
    tactic_suggestion_ids: list[str] = Field(default_factory=list)
    tactic_note: str = Field(default="", max_length=500)
    equipment_note: str = Field(default="", max_length=500)

    @field_validator("tactic_suggestion_ids")
    @classmethod
    def _suggestions_in_library(cls, v: list[str]) -> list[str]:
        """建议战术必须在战术库（get_tactics 纯内存常量深拷贝，零 IO，
        校验器内查询合规且与代码同版本部署口径一致）。"""
        valid = {t["tactic_id"] for t in get_tactics()}
        cleaned: list[str] = []
        for raw in v:
            tid_ = (raw or "").strip()
            if not tid_ or tid_ in cleaned:
                continue
            if tid_ not in valid:
                raise ValueError(f"建议战术 {tid_} 不在战术库（T01~T12）")
            cleaned.append(tid_)
        return cleaned

    @model_validator(mode="after")
    def _unreasonable_needs_opinion(self) -> "TargetReviewItem":
        """判不合理必须至少一条调整意见（建议战术/战术说明/装备建议），
        防止只打差评不给可执行意见。"""
        if self.verdict == "unreasonable" and not (
            self.tactic_suggestion_ids
            or self.tactic_note.strip()
            or self.equipment_note.strip()
        ):
            raise ValueError("verdict=unreasonable 须至少提供一条调整意见")
        return self


class ExpertReviewIn(BaseModel):
    """专家评审提交体（admin 简报模态框「提交评审」）。

    评审核心是**处置方案合理性**：target_reviews 逐目标判定（对应实际
    下发方案的 targets，端点层交叉校验 tid），score 1~5 为方案合理性
    总分，comment 为总评。整包落 expert_review 列。
    """

    model_config = ConfigDict(extra="forbid")

    situation_id: str = Field(min_length=1, max_length=16)
    score: int = Field(ge=1, le=5)
    target_reviews: list[TargetReviewItem] = Field(default_factory=list)
    comment: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _no_duplicate_tid(self) -> "ExpertReviewIn":
        tids = [item.tid for item in self.target_reviews]
        if len(tids) != len(set(tids)):
            raise ValueError("target_reviews 存在重复 tid")
        return self


@router.post("/api/v1/agent/situation/report-review")
async def report_review_http(payload: ExpertReviewIn) -> dict:
    """专家评审回传（指挥端 → 智能体平台，同行覆盖 expert_review；
    免鉴权，认证预留）。

    评审体全量落 situation_cards.expert_review（score/target_reviews 逐
    目标 verdict 与调整意见/comment + 提交者/时刻审计）。校验链：
    pydantic（score 范围/verdict 枚举/建议战术在库/不合理须意见/tid 去重）
    → 卡片不存在 404 → tid 交叉校验（评审目标必须 ⊆ 实际下发方案的
    targets（override 优先），未知 tid 422 带明细）→ 无方案 400（理论
    不可达：task-complete 前置保证，防御性保留）。写库失败 500（评审
    不可丢，不静默）。免鉴权期提交者审计字段（reviewer_tenant_id/
    reviewer_user_id）置 null，认证启用后回填。
    """
    sid = payload.situation_id.strip()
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
    plan_tids = {
        tp.get("tid") for tp in (plan.get("targets") or []) if isinstance(tp, dict)
    }
    unknown = [item.tid for item in payload.target_reviews if item.tid not in plan_tids]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"评审目标不在该态势处置方案中：{', '.join(unknown)}",
        )

    review = payload.model_dump()
    review["situation_id"] = sid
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

    return {"saved": True, "situation_id": sid}

