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
from datetime import datetime, timedelta
from typing import Any, Optional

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


async def asearch_spans(
    interfaces: list[str],
    target_id: Optional[str] = None,
    ts: Optional[datetime] = None,
    *,
    limit: int = 3,
    window_sec: int = 300,
) -> list[dict]:
    """跨链路 span 检索（W2/W3 历史条目「查看」定位的后端路径）。

    不受 /traces 列表窗口限制——目标研判轮 trace 被 consult/coa 轮挤出
    列表窗口后，前端启发式（root_interface 匹配 + started_at 邻近）全落
    空，由此处按 interface + ts 直查 DB 命中。候选接口列表语义：优先级
    序逐个放宽（assess_intent 旧链单目标 → assess_situation 现行综合算子
    多目标 span）。

    ts 给定时 SQL 预过滤 ±window_sec（W2/W3 历史 ts=卡片生成时刻=研判轮
    轮末，与轮中段 span 完成时刻差为轮后半段耗时秒级——300s 宽窗覆盖；
    ts 需 naive 北京墙上时间，与 DB 列一致）。排序 Python 侧承担（免 SQL
    窗口函数依赖）：目标精确命中（target_id 相等——单目标算子 span）优先
    → |Δts| 升序 → id 倒序（ts 缺失时自然退化为最新在前）。捞取上限
    500 行防大表全捞（idx_interface/idx_ts 命中，实际远小于此）。
    """
    if not interfaces:
        return []
    eid = settings.tracks_system_tenant_id
    conditions = [
        TraceSpan.interface.in_(interfaces),
        TraceSpan.trace_id.is_not(None),
        TraceSpan.enterprise_id == eid,
    ]
    if ts is not None:
        conditions.append(
            TraceSpan.ts.between(
                ts - timedelta(seconds=window_sec),
                ts + timedelta(seconds=window_sec),
            )
        )
    async with async_session_factory() as s:
        rows = await s.execute(
            select(
                TraceSpan.id,
                TraceSpan.ts,
                TraceSpan.interface,
                TraceSpan.name,
                TraceSpan.target_id,
                TraceSpan.ok,
                TraceSpan.duration_ms,
                TraceSpan.trace_id,
            )
            .where(*conditions)
            .order_by(TraceSpan.id.desc())
            .limit(500)
        )
        items = rows.all()

    def _sort_key(r: Any) -> tuple[int, float, int]:
        target_rank = 0 if (target_id and r.target_id == target_id) else 1
        delta = (
            abs((r.ts - ts).total_seconds())
            if ts is not None and r.ts is not None
            else 0.0
        )
        return (target_rank, delta, -r.id)

    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat() if r.ts else None,
            "interface": r.interface,
            "name": r.name,
            "target_id": r.target_id,
            "ok": bool(r.ok),
            "duration_ms": r.duration_ms,
            "trace_id": r.trace_id,
        }
        for r in sorted(items, key=_sort_key)[: max(1, limit)]
    ]
