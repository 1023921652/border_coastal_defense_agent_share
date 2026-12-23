"""任务简报生成服务核心（6.4 修订版）：按 taskId 查卡 → 取航迹 → 取方案 →
智能体 → 回填卡行 → 推帧。

入口（单一）：HTTP ``GET /api/v1/agent/task-complete?taskId=``（指控通知
任务执行完成）→ api 层预校验（按 task_id 查卡存在，404 快速失败）后
create_task fire-and-forget 调本模块。

铁律：generate_and_dispatch **永不抛**——任何失败推送 report_result
error 帧（指挥端简报模态框显示错误态），api 层早已返回 {ok}。

并发去重：同一任务简报生成中时，后续请求直接跳过——防指控端连点
触发双 LLM（与 coa service 同款 in-flight 语义；调用方无同步回显诉求，
静默去重不产重复帧）。

链路数据源（agent_tasks 表已退役，任务链归一 situation_cards）：
- 任务定稿方案：卡行 coa_override_json ?? coa_structured_json（coa-post
  下发的 override 优先——指控定稿版；未改方案时 fallback 算子原方案）
- 目标历史航迹：c2 客户端 GET /api/v1/c2/target-history（按方案
  targetPlans[].uuid 逐目标取近 5 分钟；失败/超窗目标降级跳过，
  简报如实说明「数据不可得」）
- 关联态势 headline：卡行 card_json.headline（同一次查询取全）
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from app.agent.subagent.coa_agent.render import format_plan
from app.agent.subagent.report_agent.agent import ainvoke_report_agent
from app.agent.subagent.report_agent.exceptions import ReportAgentError
from app.c2 import client as c2
from app.situation.repository import (
    get_card_by_task_id,
    update_card_report,
)
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[str] = set()
_in_flight_lock = asyncio.Lock()

# 目标历史航迹回看窗口（任务执行期航迹；受窗口 TTL 300s 限制超窗返回存量）
_TRACK_LOOKBACK_MIN = 5


def _tracks_md(histories: dict[str, Optional[dict]]) -> str:
    """各目标航迹历史 → 注入智能体的材料 markdown。

    histories 值 None（拉取失败/未知目标）如实标注「数据不可得」——
    简报铁律禁编造，缺失信息本身是材料。
    """
    if not histories:
        return "（方案内无目标条目）"
    lines: list[str] = []
    for uuid, h in histories.items():
        if not h:
            lines.append(f"### 目标 {uuid}\n航迹数据不可得（目标已离开航迹窗口或拉取失败）。")
            continue
        pts = h.get("tracks") or []
        if not pts:
            lines.append(f"### 目标 {uuid}（{h.get('type', '?')}）\n航迹数据不可得（无历史点）。")
            continue
        segs = [f"### 目标 {uuid}（{h.get('type', '?')}·{h.get('iff', 'unknown')}）"]
        for p in pts:
            segs.append(
                f"- 经度 {p.get('longitude')} 纬度 {p.get('latitude')} "
                f"高度 {p.get('altitude')}m 速度 {p.get('speed')}m/s"
            )
        lines.append("\n".join(segs))
    return "\n\n".join(lines)


async def _publish(envelope: dict) -> bool:
    """report_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_report_result(envelope)


async def _try_publish_error(task_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败）；source 必填（3.2.4）。"""
    if not await _publish({"taskId": task_id, "error": error, "source": "generate"}):
        logger.warning("[report] error 帧推送失败 taskId=%s", task_id)


async def generate_and_dispatch(task_id: str) -> None:
    """凭任务 id 生成任务简报：按 taskId 查卡 → 取航迹 → 方案序列化 →
    智能体 → 回填卡行 → 推 report_result 帧。永不抛（调用方为
    fire-and-forget task）。

    任务是系统级数据（租户恒 tracks_system_tenant_id，与 situation_cards 同）。
    """
    async with _in_flight_lock:
        if task_id in _in_flight:
            logger.info("[report] 简报生成中去重跳过 taskId=%s", task_id)
            return
        _in_flight.add(task_id)
    # trace 上下文在 task 运行期 set（阶段Ⅵ 任务终结链路锚点）：_generate 内
    # 的航迹拉取 / 简报帧推送 span 自动挂本链路
    trace_id = trace_context.new_trace_id("report")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    try:
        md = await _generate(task_id)
        recorder.record_span(
            interface="report_round", name="任务简报生成", agent="report", stage_no=6,
            trace_id=trace_id, ok=md is not None, task_id=task_id,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=f"taskId={task_id}",
            output_summary=(f"简报 {len(md)} 字" if md else None),
            error=None if md else "生成失败（error 帧，原因见链路内 span）",
            request={"taskId": task_id},
        )
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(task_id)


async def _generate(task_id: str) -> str | None:
    """生成简报；成功返 md 文本，失败（已推 error 帧）返 None——返回值仅供
    root span 记 ok 态，控制流与既有语义零改动。"""
    # 1. 按 taskId 查卡整行（api 层已预校验存在；此处覆盖 DB 故障与生成
    #    期间槽位被顶替/换 taskId 清列）：一次查询取全 plan + headline 材料
    try:
        card = await get_card_by_task_id(task_id)
    except Exception:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[report] 任务记录查询失败 taskId=%s", task_id)
        await _try_publish_error(task_id, "任务查询失败，请稍后重试")
        return None
    if card is None:
        await _try_publish_error(task_id, f"任务 {task_id} 不存在")
        return None
    # 定稿方案：coa-post override 优先（指控定稿版），未改方案 fallback 算子原方案
    plan = card.get("coa_override_json") or card.get("coa_structured_json")
    if not plan:
        await _try_publish_error(task_id, f"任务 {task_id} 无定稿方案，无法生成简报")
        return None
    # headline 同行取材（card_json 畸形降级空标题，不阻断简报）
    card_json = card.get("card_json")
    headline = (
        (card_json or {}).get("headline", "") or "" if isinstance(card_json, dict) else ""
    )

    # 2. 各目标历史航迹（tasks 契约 targetUuids 展平；拉取失败 None 降级
    #    「数据不可得」，不阻断简报）
    histories: dict[str, Optional[dict]] = {}
    for tp in plan.get("targetPlans") or []:
        if not isinstance(tp, dict):
            continue
        for uuid in tp.get("targetUuids") or []:
            if uuid and uuid not in histories:
                histories[uuid] = await c2.aget_target_history(
                    uuid, last_minutes=_TRACK_LOOKBACK_MIN
                )
    if not histories:
        logger.info("[report] 方案无目标条目 taskId=%s（简报按无航迹材料生成）", task_id)

    # 3. 文书与报告生成智能体（航迹 + 方案定稿注入 HumanMessage → 简报 md）
    try:
        md = await ainvoke_report_agent(_tracks_md(histories), format_plan(plan), headline)
    except ReportAgentError as e:
        logger.warning("[report] 简报生成失败 taskId=%s: %s", task_id, e.detail)
        await _try_publish_error(task_id, "任务简报生成失败，请稍后重试或联系运维")
        return None

    # 4. 回填卡行（situation_cards.report_md 后写赢；失败仅 WARN——简报已
    #    生成，推送不阻塞）
    try:
        if not await update_card_report(task_id, md):
            logger.warning(
                "[report] 简报回填未命中行 taskId=%s（关联态势记录可能已被顶替）",
                task_id,
            )
    except Exception:  # noqa: BLE001
        logger.warning("[report] 简报回填失败 taskId=%s（不影响下发）",
                       task_id, exc_info=True)

    # 5. 推送 report_result 帧（source=generate：新生成帧 → 前端自动弹简报框）
    envelope = {
        "taskId": task_id,
        "md": md,
        "source": "generate",
    }
    if not await _publish(envelope):
        logger.warning(
            "[report] 简报帧推送失败（简报已回填态势卡）taskId=%s", task_id
        )
    else:
        logger.info("[report] 简报已生成下发 taskId=%s len=%d", task_id, len(md))
    return md
