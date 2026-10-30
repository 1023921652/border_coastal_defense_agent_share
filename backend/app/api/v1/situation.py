"""处置方案生成 HTTP 入口（POST /api/v3/situation/coa-request）。

激活方案生成智能体的入口之一（另一入口为主控对话 route_to_coa @tool）：
admin「指控平台仿真」页「生成方案」按钮确认后下发。结果经
``POST /api/v3/simulation/coa-result`` 端点回流（c2 客户端推送入
/api/v3/simulation/state，admin 轮询展示）。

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

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.auth.deps import CurrentUser

logger = logging.getLogger(__name__)

router = APIRouter(tags=["situation"])

# fire-and-forget 方案生成任务集（防 GC；结果经 coa-result 端点回流）
_COA_TASKS: set[asyncio.Task] = set()

# 值班员处置指令/约束上限（与前端输入 maxlength 对齐；服务端兜底防滥用）
_SUGGESTION_MAX_CHARS = 500
_CONSTRAINTS_MAX_CHARS = 300


def _on_coa_task_done(task: asyncio.Task) -> None:
    _COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[situation-http] coa task crashed", exc_info=task.exception())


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
