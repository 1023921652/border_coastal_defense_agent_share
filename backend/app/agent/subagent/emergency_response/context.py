"""上下文预注入：把多种载体（目标/防区/评估）并发拉取详情，拼成 markdown。

设计：
- "预注入"：主 agent 已明确的载体（target_ids/zone_codes/assessment_id）
  一次性批量拉好，注入内层 agent 的 user prompt，省 N 次工具调用
- 单段失败不阻塞：asyncio.gather(return_exceptions=True)，失败段标"拉取失败"
- 缺失 id/code 在 markdown 明确标注，让内层 agent 知道哪些没拿到
- 内层 agent 仍可自主调公共工具补查未预注入的相关信息
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable

from app.agent.tool._shared.repository import (
    afetch_assessment_by_id,
    afetch_targets_by_ids,
    afetch_zones_by_codes,
)

logger = logging.getLogger(__name__)


async def collect_context(
    target_ids: list[int] | None,
    zone_codes: list[str] | None,
    assessment_id: int | None,
) -> str:
    """并发拉取所有给定载体的详情，拼成上下文 markdown。"""
    sections: list[str] = ["## 威胁上下文（已预注入）"]
    tasks: list[tuple[str, Awaitable[str]]] = []

    if assessment_id:
        tasks.append(("assessment", _assessment_section(assessment_id)))
    if target_ids:
        tasks.append(("targets", _targets_section(target_ids)))
    if zone_codes:
        tasks.append(("zones", _zones_section(zone_codes)))

    if not tasks:
        # 不应发生（service 层已校验），但兜底
        sections.append("（未提供任何载体）")
        return "\n\n".join(sections)

    results = await asyncio.gather(
        *[t for _, t in tasks], return_exceptions=True
    )
    for (name, _), result in zip(tasks, results):
        if isinstance(result, Exception):
            logger.warning("context section %s failed: %s", name, result)
            sections.append(f"### {name}\n（拉取失败：{type(result).__name__}: {result}）")
        else:
            sections.append(result)
    return "\n\n".join(sections)


async def _targets_section(target_ids: list[int]) -> str:
    """拉目标列表，格式化为 markdown。"""
    targets = await afetch_targets_by_ids(target_ids)
    found_ids = {t.id for t in targets}
    missing = set(target_ids) - found_ids
    lines = [f"### 目标（共 {len(targets)} 个）"]
    for t in targets:
        lines.append(_format_target_inline(t))
    if missing:
        lines.append(f"\n（未找到 target_ids：{sorted(missing)}）")
    return "\n".join(lines)


async def _zones_section(zone_codes: list[str]) -> str:
    """拉防区列表，格式化为 markdown。"""
    zones = await afetch_zones_by_codes(zone_codes)
    found_codes = {z.zone_code for z in zones}
    missing = set(zone_codes) - found_codes
    lines = [f"### 防区（共 {len(zones)} 个）"]
    for z in zones:
        lines.append(
            f"- {z.zone_code}《{z.zone_name}》"
            f"  级别 {z.zone_level}  域 {z.domain_type}"
            f"  响应等级 {z.threat_response_level or '-'}"
        )
    if missing:
        lines.append(f"\n（未找到 zone_codes：{sorted(missing)}）")
    return "\n".join(lines)


async def _assessment_section(assessment_id: int) -> str:
    """拉单个评估记录，格式化为 markdown。"""
    a = await afetch_assessment_by_id(assessment_id)
    return (
        f"### 关联评估\n"
        f"- 评估 #{a.id}  目标 {a.target_id}  防区 {a.zone_code or '-'}\n"
        f"  最终分数 {float(a.final_score):.1f}  等级 {a.threat_level}\n"
        f"  因子 P={float(a.factor_p):.2f} A={float(a.factor_a):.2f} "
        f"C={float(a.factor_c):.2f} T={float(a.factor_t):.2f}\n"
        f"  距离 {float(a.distance_km or 0):.1f}km  ETA {float(a.eta_minutes or 0):.0f}min"
    )


def _format_target_inline(t) -> str:
    """单目标行内格式化（紧凑版，与 targets.py 的完整版区别）。"""
    speed = f"{float(t.speed):.1f}" if t.speed is not None else "-"
    heading = f"{float(t.heading):.0f}°" if t.heading is not None else "未知"
    altitude = (
        f"  高度 {float(t.altitude):.0f}m" if t.altitude is not None else ""
    )
    return (
        f"- ID {t.id}  {t.target_type}  域 {t.domain}\n"
        f"  位置 ({float(t.longitude):.4f}, {float(t.latitude):.4f}){altitude}\n"
        f"  速度 {speed}  航向 {heading}  防区 {t.zone_code or '-'}\n"
        f"  等级 {t.threat_level or '-'}  置信度 {float(t.confidence):.2f}"
        + (f"  异常 {','.join(t.anomalies)}" if t.anomalies else "")
    )
