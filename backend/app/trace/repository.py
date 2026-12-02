"""trace_spans async SQL DAO（无业务逻辑）。

风格参照 app/situation/repository.py：SQL 错误抛原异常由 caller 决策
（recorder flusher WARN 续跑 / insight 端点独立 try/except 置空态）。

租户语义（写入方决定，镜像 situation 铁律）：span 由后台链路产出，
读写一律固定 tracks_system_tenant_id，不取调用方 contextvar。

查询路径：
- W7 接口流水：idx_agent_id（agent IN operator/c2 + ORDER BY id DESC）
- L1 trace 列表：GROUP BY trace_id（先聚合取最近 trace，再取每链路
  首 span 作根摘要，两次查询 Python 拼装——避免窗口函数依赖）
- L1 span 列表 / 详情：idx_trace（trace_id, id）
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from sqlalchemy import delete, func, insert, or_, select, text

from app.core.config import settings
from app.db.mysql.session import async_session_factory
from app.trace.models import TraceSpan

logger = logging.getLogger(__name__)

# W7「智能体数据访问监控」数据面：接口调用类 agent（root/分析类 span 不进 W7）
_INTERFACE_AGENTS = ("operator", "c2")

# L1 根摘要优先 span（元组顺序即优先级）：轮次根承载链路结论（研判 sid /
# 方案 / 简报摘要 / 主控咨询问答）；轮首叙事 span（supervisor_dispatch）与
# 内部环节 span 不进列表——它们会抢走 first_id 但不能代表链路结论，miss 时
# 仍走 first_id 兜底。supervisor_consult 放最前：consult 轮内值班员调
# route_to_coa 会产 coa_round span（落同 trace），根摘要须取轮根而非被它
# 内嵌的子链路根
_ROOT_INTERFACES: tuple[str, ...] = (
    "supervisor_consult", "maritime_round", "coa_round", "report_round",
)

# 详情 payload 对话面键序（= 前端 JsonTreeView 显示序）。MySQL JSON 列按
# 「键长升序、同长字典序」重排对象成员——写侧 dict 构造序读出必乱，读侧
# 统一按此序恢复：命中键依序在前、其余键（error/request/response/
# attributes 等）按读出序在后；非对话面 span 零命中 → 原序不动天然兼容
_DETAIL_KEY_ORDER: tuple[str, ...] = (
    "SystemMessage", "HumanMessage", "AIMessageToolCall",
    "ToolMessage", "AIMessage", "trigger", "thread_id",
)


def _reorder_detail_payload(payload: Optional[dict]) -> Optional[dict]:
    """按 _DETAIL_KEY_ORDER 重排 payload 键（新 dict，不污染读出行对象）。"""
    if not isinstance(payload, dict):
        return payload
    ordered = {k: payload[k] for k in _DETAIL_KEY_ORDER if k in payload}
    ordered.update({k: v for k, v in payload.items() if k not in ordered})
    return ordered


async def abatch_insert(rows: list[dict]) -> None:
    """批量写入 span（单事务 add_all；失败抛原异常由 flusher 回滚重试）。"""
    if not rows:
        return
    async with async_session_factory() as s:
        await s.execute(insert(TraceSpan), rows)
        await s.commit()


async def adelete_expired(retention_days: int, *, limit: int = 5000) -> int:
    """删除超保留期的 span（分批；返回本批删除条数）。

    两步范式（先 SELECT id LIMIT 再按 id 删，同 chat history GC）：
    DELETE ... LIMIT 是 MySQL 方言扩展，通用 delete 构造无 .limit()
    （GC 曾因此每周期 AttributeError）。
    """
    async with async_session_factory() as s:
        ids = (
            (
                await s.execute(
                    select(TraceSpan.id)
                    .where(
                        TraceSpan.ts < func.date_sub(func.now(), text(f"INTERVAL {int(retention_days)} DAY")),
                        TraceSpan.enterprise_id == settings.tracks_system_tenant_id,
                    )
                    .order_by(TraceSpan.id.asc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        if not ids:
            return 0
        result = await s.execute(delete(TraceSpan).where(TraceSpan.id.in_(ids)))
        await s.commit()
    return int(result.rowcount or 0)


async def a_interface_items(limit: int = 50) -> list[dict]:
    """W7 接口流水：接口调用类 span 摘要倒序（前端 OperatorLogItem 兼容结构）。"""
    async with async_session_factory() as s:
        rows = await s.execute(
            select(
                TraceSpan.id,
                TraceSpan.ts,
                TraceSpan.interface,
                TraceSpan.target_id,
                TraceSpan.duration_ms,
                TraceSpan.ok,
                TraceSpan.error_text,
            )
            .where(
                TraceSpan.agent.in_(_INTERFACE_AGENTS),
                TraceSpan.enterprise_id == settings.tracks_system_tenant_id,
            )
            .order_by(TraceSpan.id.desc())
            .limit(limit)
        )
    return [
        {
            "seq": r.id,
            "ts": r.ts.isoformat(),
            "operator": r.interface,
            "tid": r.target_id,
            "duration_ms": r.duration_ms,
            "ok": bool(r.ok),
            "error": r.error_text,
        }
        for r in rows
    ]


async def atraces(limit: int = 20) -> list[dict]:
    """L1 trace 列表：每链路聚合（span 数/起止/阶段覆盖/失败数）+ 根摘要
    （轮次根 span 优先命中——研判结论/方案/简报摘要所在；first_id 兜底）。"""
    eid = settings.tracks_system_tenant_id
    async with async_session_factory() as s:
        agg_rows = await s.execute(
            select(
                TraceSpan.trace_id,
                func.count(TraceSpan.id).label("span_count"),
                func.min(TraceSpan.id).label("first_id"),
                func.min(TraceSpan.ts).label("started_at"),
                func.max(TraceSpan.ts).label("ended_at"),
                func.sum(
                    # MySQL 布尔求和（ok=0 计 1）；text 表达式避免方言渲染差异
                    text("CASE WHEN ok = 0 THEN 1 ELSE 0 END")
                ).label("fail_count"),
                func.group_concat(func.distinct(TraceSpan.stage_no)).label("stages"),
            )
            .where(
                TraceSpan.trace_id.is_not(None),
                TraceSpan.enterprise_id == eid,
            )
            .group_by(TraceSpan.trace_id)
            .order_by(func.max(TraceSpan.id).desc())
            .limit(limit)
        )
        aggs = agg_rows.all()
        if not aggs:
            return []
        first_ids = [a.first_id for a in aggs]
        trace_ids = [a.trace_id for a in aggs]
        root_rows = await s.execute(
            select(
                TraceSpan.id,
                TraceSpan.trace_id,
                TraceSpan.interface,
                TraceSpan.name,
                TraceSpan.input_summary,
                TraceSpan.output_summary,
                TraceSpan.ok,
                TraceSpan.task_id,
            )
            .where(
                # 左支 first_id 兜底行（主键命中）；右支轮次根行
                # （idx_trace(trace_id,id) 命中，限定本轮 limit 个链路防全表扫）
                or_(
                    TraceSpan.id.in_(first_ids),
                    TraceSpan.trace_id.in_(trace_ids)
                    & TraceSpan.interface.in_(_ROOT_INTERFACES),
                )
            )
        )
    # 每链路选根：_ROOT_INTERFACES 优先级取最高命中；miss 回退 first_id 行
    roots: dict[str, Any] = {}
    fallbacks: dict[str, Any] = {}
    for r in root_rows:
        if r.interface in _ROOT_INTERFACES:
            cur = roots.get(r.trace_id)
            if cur is None or _ROOT_INTERFACES.index(r.interface) < _ROOT_INTERFACES.index(
                cur.interface
            ):
                roots[r.trace_id] = r
        else:
            fallbacks.setdefault(r.trace_id, r)
    traces: list[dict] = []
    for a in aggs:
        root = roots.get(a.trace_id) or fallbacks.get(a.trace_id)
        traces.append(
            {
                "trace_id": a.trace_id,
                "span_count": int(a.span_count or 0),
                "fail_count": int(a.fail_count or 0),
                "stages": sorted(int(x) for x in str(a.stages or "").split(",") if x.strip().isdigit()),
                "started_at": a.started_at.isoformat() if a.started_at else None,
                "ended_at": a.ended_at.isoformat() if a.ended_at else None,
                "root_interface": root.interface if root else None,
                "root_name": root.name if root else None,
                "input_summary": root.input_summary if root else None,
                "output_summary": root.output_summary if root else None,
                "ok": bool(root.ok) if root else True,
                "task_id": root.task_id if root else None,
            }
        )
    return traces


async def aspans_by_trace(trace_id: str) -> list[dict]:
    """L1 单链路 span 列表（除 payload_json 控体积；详情按 id 单查）。"""
    async with async_session_factory() as s:
        rows = await s.execute(
            select(
                TraceSpan.id,
                TraceSpan.stage_no,
                TraceSpan.agent,
                TraceSpan.interface,
                TraceSpan.name,
                TraceSpan.target_id,
                TraceSpan.task_id,
                TraceSpan.ok,
                TraceSpan.duration_ms,
                TraceSpan.input_summary,
                TraceSpan.output_summary,
                TraceSpan.error_text,
                TraceSpan.ts,
            )
            .where(
                TraceSpan.trace_id == trace_id,
                TraceSpan.enterprise_id == settings.tracks_system_tenant_id,
            )
            .order_by(TraceSpan.id.asc())
        )
    return [
        {
            "id": r.id,
            "stage_no": r.stage_no,
            "agent": r.agent,
            "interface": r.interface,
            "name": r.name,
            "target_id": r.target_id,
            "task_id": r.task_id,
            "ok": bool(r.ok),
            "duration_ms": r.duration_ms,
            "input_summary": r.input_summary,
            "output_summary": r.output_summary,
            "error": r.error_text,
            "ts": r.ts.isoformat(),
        }
        for r in rows
    ]


async def alatest_round_outputs() -> Optional[dict]:
    """最新一轮研判全景（HUD W2/W3/威胁矩阵/W1 调度矩阵共用数据源）。

    step1 最新 trace_id：锚点=轮首叙事 span，两段式（存量兼容）：优先
          interface='supervisor_activation_start'（激活开工叙事 span，LLM
          调用前落库——请求期即切新轮，W1 Ⅰ 显「LLM 请求中」脉冲、Ⅱ
          graph 未开工恒灰，主控 LLM 秒级延迟真实可见）；查不到（存量旧轮
          无 start span）回退 interface='supervisor_dispatch'（图执行前
          落库且显式带 trace_id 必非空）。均 agent='supervisor' 且显式带
          trace_id 必非空——idx_agent_id(agent,id) 反序扫数行命中；轮首
          锚点让 W1 在轮开始 ~1s（flush 0.2s 去抖 + 缓存/轮询）即切新轮、
          后续 span 逐个到达逐个点亮（旧锚 maritime_round 轮尾落库，整轮
          span 一次性到达无法逐任务实时渲染）；
    step2 同轮全 span：idx_trace(trace_id,id) 命中。含 payload_json——
          一轮 ~2N+5 条中仅 intent/threat span payload 大（~10KB/条），
          ≈200KB/查询局域网可接受，保持查询简单不拆 SQL JSON_EXTRACT。
    Python 拆装（按 trace_id 整体取 = 同轮原子，轮切换瞬间不出现半新半旧）：
      intents/threats：{tid: response}——ok 且 payload.response 有值的 span；
      失败目标 span 无 response 键 → 跳过该 tid（前端空态语义自然保留）；
      agent_card：situation_agent span response（headline+synthesis_text）；
      spans：全轮流水摘要（W1 任务列表/矩阵/统计条数据源，无 payload）。
    空窗轮（M_NO_DATA 提前抛、dispatch 不打）：start span 仍落库（激活已
    开工）→ 锚点切到近空轮（仅 start+activation），W1 重置为待研判态
    （Ⅰ LLM 请求中脉冲 / Ⅱ Ⅲ 门控 idle）——空轮叙事=激活即开工，预期
    行为。无数据返 None（端点转空态）；SQL 错误抛原异常由 caller
    try/except。
    """
    eid = settings.tracks_system_tenant_id
    async with async_session_factory() as s:
        # 锚点两段式：优先激活开工 span（请求期即切新轮），存量旧轮无 start
        # span 回退 dispatch（旧 trace 链路显示不退化）
        trace_id = await s.scalar(
            select(TraceSpan.trace_id)
            .where(
                TraceSpan.agent == "supervisor",
                TraceSpan.interface == "supervisor_activation_start",
                TraceSpan.enterprise_id == eid,
            )
            .order_by(TraceSpan.id.desc())
            .limit(1)
        ) or await s.scalar(
            select(TraceSpan.trace_id)
            .where(
                TraceSpan.agent == "supervisor",
                TraceSpan.interface == "supervisor_dispatch",
                TraceSpan.enterprise_id == eid,
            )
            .order_by(TraceSpan.id.desc())
            .limit(1)
        )
        if trace_id is None:
            return None
        rows = (
            await s.execute(
                select(TraceSpan)
                .where(
                    TraceSpan.trace_id == trace_id,
                    TraceSpan.enterprise_id == eid,
                )
                .order_by(TraceSpan.id.asc())
            )
        ).scalars().all()
    intents: dict[str, Any] = {}
    threats: dict[str, Any] = {}
    agent_card: Optional[dict] = None
    spans: list[dict] = []
    round_ts: Optional[Any] = None
    for r in rows:
        response = (r.payload_json or {}).get("response")
        if r.ok and isinstance(response, dict):
            if r.interface == "assess_intent" and r.target_id:
                intents[r.target_id] = response
            elif r.interface == "evaluate_threat" and r.target_id:
                threats[r.target_id] = response
            elif r.interface == "situation_agent":
                agent_card = response
        spans.append(
            {
                "interface": r.interface,
                "name": r.name,
                "stage_no": r.stage_no,
                "agent": r.agent,
                "target_id": r.target_id,
                "ok": bool(r.ok),
                "duration_ms": r.duration_ms,
                "output_summary": r.output_summary,
                "ts": r.ts.isoformat(),
            }
        )
        if round_ts is None or r.ts > round_ts:
            round_ts = r.ts
    return {
        "trace_id": trace_id,
        "round_ts": round_ts.isoformat() if round_ts else None,
        "intents": intents,
        "threats": threats,
        "agent_card": agent_card,
        "spans": spans,
    }


async def arecent_summaries(
    agents: Sequence[str], interfaces: Sequence[str], limit: int
) -> list[dict]:
    """按 agent+interface 取最近 span 摘要（不含 payload；W1 按需任务流水）。

    idx_agent_id(agent,id) 反序扫即命中（谓词带 agent 走索引）；返回倒序
    [{interface,ts,ok,duration_ms,output_summary}]——现消费方：
    (['plan','report'],['coa_round','report_round'],6) 按需任务流水。
    """
    async with async_session_factory() as s:
        rows = await s.execute(
            select(
                TraceSpan.interface,
                TraceSpan.ts,
                TraceSpan.ok,
                TraceSpan.duration_ms,
                TraceSpan.output_summary,
            )
            .where(
                TraceSpan.agent.in_(list(agents)),
                TraceSpan.interface.in_(list(interfaces)),
                TraceSpan.enterprise_id == settings.tracks_system_tenant_id,
            )
            .order_by(TraceSpan.id.desc())
            .limit(limit)
        )
    return [
        {
            "interface": r.interface,
            "ts": r.ts.isoformat(),
            "ok": bool(r.ok),
            "duration_ms": r.duration_ms,
            "output_summary": r.output_summary,
        }
        for r in rows
    ]


async def aspan_detail(span_id: int) -> dict | None:
    """L1 单 span 详情（含 payload_json 原文；对话面键按 _DETAIL_KEY_ORDER
    重排——MySQL JSON 列按键长重排，写侧 dict 序读出必乱）；不存在返 None。"""
    async with async_session_factory() as s:
        row = await s.scalar(
            select(TraceSpan).where(
                TraceSpan.id == span_id,
                TraceSpan.enterprise_id == settings.tracks_system_tenant_id,
            )
        )
    if not row:
        return None
    return {
        "id": row.id,
        "trace_id": row.trace_id,
        "stage_no": row.stage_no,
        "agent": row.agent,
        "interface": row.interface,
        "name": row.name,
        "target_id": row.target_id,
        "task_id": row.task_id,
        "ok": bool(row.ok),
        "duration_ms": row.duration_ms,
        "error": row.error_text,
        "payload": _reorder_detail_payload(row.payload_json),
        "ts": row.ts.isoformat(),
    }
