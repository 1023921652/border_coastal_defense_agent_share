"""任务简报生成服务核心：查态势 → 拉执行日志 → 取方案 → 智能体 → 回填 → 推帧。

入口（单一）：HTTP ``GET /api/v1/agent/situation/task-complete``（admin 仿真页
「任务终结」按钮）→ api 层预校验（卡片存在 + 已有结构化处置指令）后
create_task fire-and-forget 调本模块。

铁律：generate_and_dispatch **永不抛**——任何失败推送 report_result
error 帧（admin 简报模态框显示错误态），api 层早已返回 dispatched。

并发去重：同一态势简报生成中时，后续请求直接跳过——防指挥端连点
触发双 LLM（与 coa service 同款 in-flight 语义；调用方无同步回显诉求，
静默去重不产重复帧）。

链路数据源：
- 执行日志：c2 客户端 GET /api/v1/c2/task-log（模拟指控平台，
  失败/未知态势返 None → error 帧）
- 处置指令：MySQL situation_cards 同行结构化指令（真相源；override 优先，
  经 coa_agent/render.py 序列化注入智能体）
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.agent.subagent.coa_agent.render import format_structured_plan
from app.agent.subagent.report_agent.agent import ainvoke_report_agent
from app.agent.subagent.report_agent.exceptions import ReportAgentError
from app.c2 import client as c2
from app.situation.repository import get_coa_record, update_report
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

_in_flight: set[str] = set()
_in_flight_lock = asyncio.Lock()

# 关联态势卡摘要的目标字段（与 coa_result 帧摘要一致——前端零查找回显；
# 同值重复声明而非跨包 import coa 私有符号，保持 report 链独立可测）
_SUMMARY_TARGET_KEYS = ("tid", "name", "iff", "intent_label", "threat_index", "threat_level_label")


def _card_summary(card: dict) -> dict:
    """card_json → report_result 帧的关联态势卡摘要（priority/headline/
    generated_at/targets 四字段，与 coa 帧同构）。"""
    return {
        "priority": card.get("priority", "P2"),
        "headline": card.get("headline", ""),
        "generated_at": card.get("generated_at", ""),
        "targets": [
            {k: t.get(k) for k in _SUMMARY_TARGET_KEYS}
            for t in card.get("targets") or []
        ],
    }


async def _publish(envelope: dict) -> bool:
    """report_result 帧经 c2 客户端推送（零重试永不抛；成功 True/失败 False）。"""
    return await c2.push_report_result(envelope)


async def _try_publish_error(situation_id: str, error: str) -> None:
    """error 帧尽力而为（推送故障不能掩盖业务失败）。"""
    if not await _publish(
        {"type": "report_result", "situation_id": situation_id, "error": error}
    ):
        logger.warning("[report] error 帧推送失败 sid=%s", situation_id)


async def generate_and_dispatch(situation_id: str) -> None:
    """凭态势 id 生成任务简报：查卡 → 拉日志 → 取方案 → 智能体 → 回填 →
    推 report_result 帧。永不抛（调用方为 fire-and-forget task）。

    态势卡是系统级数据（租户恒 tracks_system_tenant_id，与 coa service 同）。
    """
    async with _in_flight_lock:
        if situation_id in _in_flight:
            logger.info("[report] 简报生成中去重跳过 sid=%s", situation_id)
            return
        _in_flight.add(situation_id)
    # trace 上下文在 task 运行期 set（阶段Ⅵ 任务终结链路锚点）：_generate 内
    # 的 c2 日志拉取 / 简报帧推送 span 自动挂本链路
    trace_id = trace_context.new_trace_id("report")
    token = trace_context.set_trace(trace_id)
    t0 = time.monotonic()
    try:
        md = await _generate(situation_id)
        recorder.record_span(
            interface="report_round", name="任务简报生成", agent="report", stage_no=6,
            trace_id=trace_id, ok=md is not None, task_id=situation_id,
            duration_ms=(time.monotonic() - t0) * 1000,
            input_summary=f"sid={situation_id}",
            output_summary=(f"简报 {len(md)} 字" if md else None),
            error=None if md else "生成失败（error 帧，原因见链路内 span）",
            request={"situation_id": situation_id},
        )
    finally:
        trace_context.reset_trace(token)
        async with _in_flight_lock:
            _in_flight.discard(situation_id)


async def _generate(situation_id: str) -> str | None:
    """生成简报；成功返 md 文本，失败（已推 error 帧）返 None——返回值仅供
    root span 记 ok 态，控制流与既有语义零改动。"""
    # 1. 查态势整行（get_coa_record 一次取全：card_json + 结构化指令同行；
    #    不存在/DB 故障统一走 error 帧）
    try:
        record = await get_coa_record(situation_id)
    except Exception:  # noqa: BLE001 —— 核心永不抛
        logger.exception("[report] 态势记录查询失败 sid=%s", situation_id)
        await _try_publish_error(situation_id, "态势记录查询失败，请稍后重试")
        return None
    if record is None:
        await _try_publish_error(situation_id, f"态势 {situation_id} 不存在或已过期")
        return None
    card = record.get("card_json") or {}
    # 处置指令读取：指挥员修改版优先（实际下发的是它），回落生成版
    plan = record.get("coa_override_json") or record.get("coa_structured_json")
    if not plan:
        # 无方案 → error 帧（api 层已预校验，生成期间槽位被顶替的双保险）
        await _try_publish_error(
            situation_id, f"态势 {situation_id} 尚无处置方案，无法生成简报"
        )
        return None

    # 2. 拉任务执行过程日志（c2 GET 回环；None=未知态势/指控故障 → error 帧）
    task_log = await c2.fetch_task_log(situation_id)
    if not task_log:
        logger.warning("[report] 任务执行日志拉取失败 sid=%s", situation_id)
        await _try_publish_error(situation_id, "任务执行日志获取失败，请稍后重试")
        return None

    # 3. 文书与报告生成智能体（日志 + 处置指令注入 HumanMessage → 简报 md）
    try:
        md = await ainvoke_report_agent(
            task_log, format_structured_plan(plan), card.get("headline", "")
        )
    except ReportAgentError as e:
        logger.warning("[report] 简报生成失败 sid=%s: %s", situation_id, e.detail)
        await _try_publish_error(situation_id, "任务简报生成失败，请稍后重试或联系运维")
        return None

    # 4. 回填 MySQL（同行 report_md；失败仅 WARN——简报已生成，推送不阻塞）
    try:
        if not await update_report(situation_id, md):
            logger.warning(
                "[report] 简报回填未命中行 sid=%s（记录可能已被清理）", situation_id
            )
    except Exception:  # noqa: BLE001
        logger.warning("[report] 简报回填失败 sid=%s（不影响下发）",
                       situation_id, exc_info=True)

    # 5. 推送 report_result 帧（source=generate：新生成帧 → 前端自动弹简报框）
    envelope = {
        "type": "report_result",
        "situation_id": situation_id,
        "md": md,
        "card": _card_summary(card),
        "source": "generate",
    }
    if not await _publish(envelope):
        logger.warning(
            "[report] 简报帧推送失败（简报已回填 MySQL）sid=%s", situation_id
        )
    else:
        logger.info("[report] 简报已生成下发 sid=%s len=%d", situation_id, len(md))
    return md
