"""算子 @tool 层：把 operator 服务四算子封装成 agent 工具（HTTP 调用）。

消费方：
- 主控 agent（值班员在大屏助手人工询问：T-17 什么意图 / 给出处置建议）
- 海防研判子图**不经过这里**——子图节点直接调 _shared/operators.py 服务层
  （绕过 @tool 序列化开销，既有惯例：service 层裸函数，@tool 只给 LLM）

异常降级：OperatorError 在 @tool 内吞为「⚠️ ...」字符串（@tool 永不抛铁律）；
TenantContextMissingError 系统 bug，re-raise 不吞。
航迹窗口数据从 TrackWindowRegistry 取（主控的态势记忆），LLM 不传航迹原始数据。
"""
from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import (
    OperatorError,
    TenantContextMissingError,
)
from app.agent.tool._shared.operators import (
    af_coa,
    af_intent,
    af_synthesis,
    af_threat,
)
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)


async def _window_of(target_id: str) -> list[dict]:
    """从 Registry 取目标时间窗（时间升序）；无数据抛 OperatorError。"""
    snap = await track_registry.snapshot(target_ids=[target_id])
    pts = snap.get(target_id)
    if not pts:
        raise OperatorError(f"目标 {target_id} 无在窗航迹（时间窗 {settings.tracks_window_sec}s 内无数据）")
    return pts


@tool
async def op_intent(target_id: str) -> str:
    """对指定目标调用「意图识别算子」，判断其当前意图（正常过境/常规巡逻/抵近敏感目标/侦察嫌疑/逃逸对抗/关AIS静默/群组协同）。

    Args:
        target_id: 目标编号（如 T-17）
    """
    try:
        pts = await _window_of(target_id)
        r = await af_intent(target_id, pts)
        return (
            f"**{target_id} 意图研判**\n"
            f"- 意图：{r.get('intent')}（置信度 {r.get('confidence', 0):.2f}）\n"
            f"- 触发依据：{'、'.join(r.get('triggers') or []) or '无'}\n"
            f"- 说明：{r.get('reason', '')}"
        )
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_intent] %s 失败：%s", target_id, e)
        return f"⚠️ 意图识别失败：{e}"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("[op_intent] 未知异常")
        return f"⚠️ 意图识别异常：{e!r}"


@tool
async def op_threat(target_id: str) -> str:
    """对指定目标调用「威胁评估算子」，输出威胁评分（0-100）与等级（low/medium/high/critical）。内部自动先完成意图识别。"""
    try:
        pts = await _window_of(target_id)
        intent = await af_intent(target_id, pts)
        r = await af_threat(target_id, pts, intent)
        factors = "\n".join(
            f"  - {f.get('factor')}（贡献 {f.get('weight')}）：{f.get('detail', '')}"
            for f in r.get("factors") or []
        )
        return (
            f"**{target_id} 威胁评估**\n"
            f"- 威胁分：{r.get('threat_score')}/100，等级 **{r.get('threat_level')}**\n"
            f"- 意图：{intent.get('intent')}（置信度 {intent.get('confidence', 0):.2f}）\n"
            f"- 评分要素：\n{factors or '  - 无'}\n"
            f"- 总评：{r.get('reason', '')}"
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
    """对时间窗内全部目标调用「态势综合算子」，输出全局态势指数与战术简报（自动完成各目标意图+威胁研判）。"""
    try:
        snap = await track_registry.snapshot()
        if not snap:
            return "⚠️ 当前时间窗内无任何目标航迹，无法综合研判"
        sem = asyncio.Semaphore(settings.maritime_operator_concurrency)

        async def _assess(tid: str, pts: list[dict]) -> dict:
            async with sem:
                last = pts[-1]
                item: dict = {
                    "target_id": tid,
                    "flag": last.get("flag", "unknown"),
                    "anomaly_tags": last.get("anomaly_tags", []),
                    "position": {
                        "lon": last.get("lon"), "lat": last.get("lat"),
                        "sog": last.get("sog"), "cog": last.get("cog"),
                    },
                    "status": "failed",
                }
                try:
                    intent = await af_intent(tid, pts)
                    item["intent"] = intent.get("intent", "未知")
                    item["intent_confidence"] = intent.get("confidence", 0.0)
                    threat = await af_threat(tid, pts, intent)
                    item["threat_score"] = threat.get("threat_score", 0)
                    item["threat_level"] = threat.get("threat_level", "low")
                    item["status"] = "ok"
                except OperatorError as e:
                    # 单目标算子降级不阻断全局综合
                    logger.warning("[op_situation_synthesis] %s 研判降级：%s", tid, e)
                    item["intent"] = "未知"
                return item

        items = await asyncio.gather(*(_assess(tid, pts) for tid, pts in snap.items()))
        r = await af_synthesis(list(items))
        ok = [i for i in items if i.get("status") == "ok"]
        degraded = [i["target_id"] for i in items if i.get("status") == "failed"]
        detail = "\n".join(
            f"- {i['target_id']}：{i['intent']} / 威胁 {i['threat_score']}（{i['threat_level']}）"
            for i in sorted(ok, key=lambda x: -x.get("threat_score", 0))
        )
        head = (
            f"**全域态势综合**（指数 {r.get('global_index')}/100）\n"
            f"- 简报：{r.get('summary')}\n"
            f"- 关注顺序：{' > '.join(r.get('focus_order') or []) or '无'}\n"
        )
        if degraded:
            head += f"- ⚠️ 研判降级目标：{'、'.join(degraded)}\n"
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
async def op_coa(target_id: str, threat_level: str, zone: str = "") -> str:
    """对指定目标调用「方案生成算子」，输出处置行动与约束建议（规则模板）。

    Args:
        target_id: 目标编号（如 T-17）
        threat_level: 威胁等级（low/medium/high/critical）
        zone: 目标所在或逼近的区域名称（可选）
    """
    try:
        r = await af_coa(target_id, threat_level, zone)
        actions = "\n".join(f"  {i}. {a}" for i, a in enumerate(r.get("actions") or [], 1))
        constraints = "\n".join(f"  - {c}" for c in r.get("constraints") or [])
        return (
            f"**{target_id} 处置建议（{threat_level}）**\n"
            f"行动：\n{actions or '  无'}\n"
            f"约束：\n{constraints or '  无'}"
        )
    except TenantContextMissingError:
        raise
    except OperatorError as e:
        logger.warning("[op_coa] %s 失败：%s", target_id, e)
        return f"⚠️ 方案生成失败：{e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("[op_coa] 未知异常")
        return f"⚠️ 方案生成异常：{e!r}"
