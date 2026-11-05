"""算子 @tool 层：把 operator 服务四算子封装成 agent 工具（HTTP 调用）。

消费方：
- 主控 agent（值班员在大屏助手人工询问：T-17 什么意图 / 给出处置建议）
- 海防研判子图**不经过这里**——子图节点直接调 _shared/operators.py 服务层
  （绕过 @tool 序列化开销，既有惯例：service 层裸函数，@tool 只给 LLM）

异常降级：OperatorError 在 @tool 内吞为「⚠️ ...」字符串（@tool 永不抛铁律）；
TenantContextMissingError 系统 bug，re-raise 不吞。
航迹窗口数据从 TrackWindowRegistry 取（主控的态势记忆），LLM 不传航迹原始数据；
想定与防御知识库真相源在 operator（GET 分发），tracks/scenario.py 拉取层带
TTL 缓存与本地常量降级，operator 算子仍纯无状态（数据参数化下发）。
"""
from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import (
    OperatorError,
    TenantContextMissingError,
)
from app.c2.client import aget_knowledge, aget_scenario
from app.agent.tool._shared.operators import (
    af_assess_intent,
    af_assess_situation,
    af_evaluate_threat,
    af_plan_generation,
    build_target_schema,
)
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)


async def _schema_of(target_id: str) -> dict:
    """从 Registry 组目标 TargetSchema；无在窗数据抛 OperatorError。"""
    schema = await build_target_schema(target_id)
    if schema is None:
        raise OperatorError(
            f"目标 {target_id} 无在窗航迹（时间窗 {settings.tracks_window_sec}s 内不足 2 个点）"
        )
    return schema


@tool
async def op_intent(target_id: str) -> str:
    """对指定目标调用「意图研判算子」（E1~E6 证据 D-S 融合），判断其当前意图（正常通行/巡察巡逻/观察侦察/接近进入/跟踪监视/规避逃逸/可疑活动/对抗活动 8 类）。

    Args:
        target_id: 目标编号（如 T-17）
    """
    try:
        schema = await _schema_of(target_id)
        r = await af_assess_intent(schema, await aget_scenario())
        intent = r.get("intent") or {}
        feat = r.get("features_summary") or {}
        pa = feat.get("primary_asset") or {}
        betp = intent.get("betp") or {}
        betp_text = "、".join(
            f"{k} {v:.2f}" for k, v in sorted(betp.items(), key=lambda kv: -kv[1])
        )
        return (
            f"**{target_id} {r.get('name', '')} 意图研判**\n"
            f"- 意图：{intent.get('primary_label')}（置信度 {intent.get('confidence', 0):.2f}）\n"
            f"- 概率分布：{betp_text or '无'}\n"
            f"- 运动特征：{feat.get('maneuver_label')}，位于{feat.get('zone')}，"
            f"CPA {pa.get('cpa_km', 0)}km / TCPA {pa.get('tcpa_s', 0)}s"
        )
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_intent] %s 失败：%s", target_id, e)
        return f"⚠️ 意图研判失败：{e}"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("[op_intent] 未知异常")
        return f"⚠️ 意图研判异常：{e!r}"


@tool
async def op_threat(target_id: str) -> str:
    """对指定目标调用「威胁评估算子」（AHP 准则权重 + 模糊综合评判），输出威胁指数（0-1）与四级等级（低/一般/重要/严重）。内部自动先完成意图研判。"""
    try:
        schema = await _schema_of(target_id)
        r = await af_evaluate_threat(schema, await aget_scenario())
        threat = r.get("threat") or {}
        c = threat.get("criteria") or {}
        intent = r.get("intent") or {}
        feat = r.get("features_summary") or {}
        pa = feat.get("primary_asset") or {}
        return (
            f"**{target_id} {r.get('name', '')} 威胁评估**\n"
            f"- 威胁指数：{threat.get('threat_index', 0):.2f}/1.00，"
            f"等级 **{threat.get('level_label')}**（首要受威胁要地：{threat.get('primary_asset')}）\n"
            f"- 意图：{intent.get('primary_label')}（置信度 {intent.get('confidence', 0):.2f}）\n"
            f"- 准则得分：目标能力 {c.get('目标能力', 0):.2f} / 意图威胁 {c.get('意图威胁', 0):.2f} / "
            f"时空紧迫 {c.get('时空紧迫', 0):.2f} / 要地价值 {c.get('要地价值', 0):.2f}\n"
            f"- 运动特征：{feat.get('maneuver_label')}，位于{feat.get('zone')}，"
            f"CPA {pa.get('cpa_km', 0)}km / TCPA {pa.get('tcpa_s', 0)}s"
        )
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_threat] %s 失败：%s", target_id, e)
        return f"⚠️ 威胁评估失败：{e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("[op_threat] 未知异常")
        return f"⚠️ 威胁评估异常：{e!r}"


@tool
async def op_situation_synthesis() -> str:
    """对时间窗内全部目标调用「态势生成算子」，输出全局威胁等级、主攻方向与处置优先级（自动完成各目标意图+威胁研判）。"""
    try:
        snap = await track_registry.snapshot()
        sem = asyncio.Semaphore(settings.maritime_operator_concurrency)

        async def _assess(tid: str, pts: list[dict]):
            from app.agent.tool._shared.operators import schema_from_points

            schema = schema_from_points(tid, pts)
            if schema is None:
                return tid, None, None, None
            async with sem:
                try:
                    ir = await af_assess_intent(schema, await aget_scenario())
                    tr = await af_evaluate_threat(
                        schema, await aget_scenario(), ir.get("intent")
                    )
                    return tid, schema, ir, tr
                except OperatorError as e:
                    # 单目标算子降级不阻断全局综合
                    logger.warning("[op_situation_synthesis] %s 研判降级：%s", tid, e)
                    return tid, schema, None, None

        pairs = await asyncio.gather(*(_assess(tid, pts) for tid, pts in snap.items()))
        schemas = [schema for _, schema, _, _ in pairs if schema is not None]
        if not schemas:
            return "⚠️ 当前时间窗内无有效目标航迹（各目标均不足 2 点），无法综合研判"

        intents = {
            tid: ir["intent"] for tid, _, ir, _ in pairs
            if ir and ir.get("intent")
        }
        threats = {
            tid: tr["threat"] for tid, _, _, tr in pairs
            if tr and tr.get("threat")
        }
        r = await af_assess_situation(
            schemas, await aget_scenario(), intents, threats
        )
        summaries = sorted(
            r.get("target_summaries") or [],
            key=lambda s: -float((s.get("threat") or {}).get("threat_index") or 0.0),
        )
        detail = "\n".join(
            f"- {s.get('tid')}（{s.get('iff')}）{s.get('name')}："
            f"{(s.get('intent') or {}).get('primary_label')} / 威胁指数 "
            f"{float((s.get('threat') or {}).get('threat_index') or 0):.2f}"
            f"（{(s.get('threat') or {}).get('level_label')}）"
            for s in summaries
        )
        alerts = r.get("alerts") or []
        alert_text = "\n".join(f"  - {a}" for a in alerts[:5])
        head = (
            f"**全域态势综合**（全局威胁「{r.get('global_level_label')}」）\n"
            f"- 主攻方向：{r.get('main_attack_text')}\n"
            f"- 处置优先级：{' > '.join(r.get('priority_order') or []) or '无'}\n"
        )
        if alerts:
            head += f"- 告警事件：\n{alert_text}\n"
        return head + (f"\n目标研判明细：\n{detail}" if detail else "")
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_situation_synthesis] 失败：%s", e)
        return f"⚠️ 态势综合失败：{e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("[op_situation_synthesis] 未知异常")
        return f"⚠️ 态势综合异常：{e!r}"


@tool
async def op_coa(target_id: str) -> str:
    """对指定目标调用「防御方案生成算子」（包线时序 + 软硬杀伤分层梯次），输出处置方案报告（软杀伤先导、梯次拦截、弹药与时间线审计）。

    Args:
        target_id: 目标编号（如 T-17）
    """
    try:
        schema = await _schema_of(target_id)
        r = await af_plan_generation(
            [schema], await aget_scenario(), await aget_knowledge()
        )
        summary = r.get("summary") or {}
        head = (
            f"**{target_id} 防御处置方案**"
            f"（全局威胁「{summary.get('global_level_label', '')}」，"
            f"处置 {summary.get('n_intercepted', 0)} / 监视 {summary.get('n_monitored', 0)} / "
            f"受限 {summary.get('n_constrained', 0)} / 跳过 {summary.get('n_skipped', 0)}）"
        )
        plan_text = r.get("plan_text") or "（算子未返回方案文本）"
        return f"{head}\n\n{plan_text}"
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_coa] %s 失败：%s", target_id, e)
        return f"⚠️ 方案生成失败：{e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("[op_coa] 未知异常")
        return f"⚠️ 方案生成异常：{e!r}"
