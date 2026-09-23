"""查目标 @tool —— 主 agent 可直接调；子代理 service 层调 _shared/repository 绕过包装。

约束（与 document_rag/tools.py 一致）：
- docstring 必须写清"何时调用 / 不调用 / 参数含义"（主 agent 据此做工具选择）
- 异常返回字符串（不抛），让 agent 可继续处理
- 入参/out 参均简单类型（agent 友好）
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import DataAccessError, NotFoundError
from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.repository import (
    afetch_target,
    alist_targets_by_domain_level,
    alist_targets_by_zone,
    alist_targets_within_radius,
    alist_track_history,
)
from app.agent.defense.models import DefenseTarget

logger = logging.getLogger(__name__)


def _format_target(t: DefenseTarget) -> str:
    """单目标格式化为 LLM 友好 markdown。"""
    return (
        f"- 目标 ID: {t.id}\n"
        f"  - 域: {t.domain}\n"
        f"  - 航迹 ID: {t.track_id} (seq={t.track_seq})\n"
        f"  - 类型: {t.target_type}\n"
        f"  - 位置: ({float(t.longitude):.6f}, {float(t.latitude):.6f})"
        + (f"  高度/深度: {float(t.altitude):.1f} m" if t.altitude is not None else "")
        + "\n"
        f"  - 速度: {float(t.speed):.1f}  航向: "
        + (f"{float(t.heading):.1f}°" if t.heading is not None else "未知")
        + "\n"
        f"  - 防区: {t.zone_code or '未关联'}\n"
        f"  - 当前威胁等级: {t.threat_level or '未评估'}\n"
        f"  - 数据源: {t.source_type}"
        + (f"  设备: {t.source_device_code}" if t.source_device_code else "")
        + f"  置信度: {float(t.confidence):.2f}\n"
        f"  - 探测时间: {fmt_beijing(t.detected_at)}\n"
        + (
            f"  - 异常标记: {', '.join(t.anomalies)}\n"
            if t.anomalies
            else ""
        )
    )


def _format_target_list(targets: list[DefenseTarget], header: str) -> str:
    """目标列表 markdown（控制单次返回量）。"""
    if not targets:
        return f"（{header}：无匹配目标）"
    lines = [f"## {header}  共 {len(targets)} 条\n"]
    for t in targets:
        lines.append(_format_target(t))
    return "\n".join(lines)


# ==========================================
# 按主键查单目标
# ==========================================
@tool
async def query_target_by_id(target_id: int) -> str:
    """按目标 ID 查询单条目标详情（位置、速度、航向、威胁等级、数据源、异常标记等）。

    适用：用户给出具体目标 ID 时的精确查询。
    参数：target_id: defense_targets.id（正整数）
    """
    logger.info("query_target_by_id called: target_id=%s", target_id)
    try:
        t = await afetch_target(target_id)
    except NotFoundError:
        return f"⚠️ 未找到目标：target_id={target_id}"
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    return _format_target(t)


# ==========================================
# 按防区查目标列表
# ==========================================
@tool
async def query_targets_by_zone(
    zone_code: str,
    since: Optional[str] = None,
    limit: int = 100,
) -> str:
    """查询某防区内的目标列表，可按探测时间过滤。

    适用：用户询问"X 防区有哪些目标""X 防区最近 Y 小时的目标"等。
    参数：
        zone_code: 防区编码（如 SEA_CORE_01）
        since: ISO8601 起始时间（可选，如 '2026-07-29T00:00:00'）
        limit: 最多返回条数（默认 100，上限 1000）
    """
    logger.info(
        "query_targets_by_zone called: zone=%s since=%s limit=%s",
        zone_code, since, limit,
    )
    since_dt: Optional[datetime] = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            return f"⚠️ since 格式非法（需 ISO8601）：{since}"
    try:
        targets = await alist_targets_by_zone(
            zone_code, since=since_dt, limit=limit
        )
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    return _format_target_list(targets, header=f"防区 {zone_code} 目标")


# ==========================================
# 按域 + 威胁等级查目标
# ==========================================
@tool
async def query_targets_by_domain_level(
    domain: str,
    threat_level: Optional[str] = None,
    since: Optional[str] = None,
    limit: int = 100,
) -> str:
    """按域（border/vessel/air）查询目标，可按威胁等级 + 探测时间过滤。

    适用：
    - 用户询问某域的目标概况（"空防域当前有哪些目标"）
    - 用户筛选某等级目标（"所有 critical 等级的船舶"）
    - 用户限定时间窗口（"昨天海防域的目标""最近 1 小时空防域 critical 目标"）
    参数：
        domain: border / vessel / air 之一
        threat_level: 可选，low / medium / high / critical
        since: ISO8601 起始时间（可选，如 '2026-07-29T00:00:00'），用于"X 之后/以来"过滤
        limit: 默认 100，上限 1000
    """
    logger.info(
        "query_targets_by_domain_level called: domain=%s level=%s since=%s limit=%s",
        domain, threat_level, since, limit,
    )
    if domain not in ("border", "vessel", "air"):
        return f"⚠️ domain 非法：{domain}（应为 border/vessel/air）"
    if threat_level is not None and threat_level not in (
        "low", "medium", "high", "critical"
    ):
        return f"⚠️ threat_level 非法：{threat_level}"
    since_dt: Optional[datetime] = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            return f"⚠️ since 格式非法（需 ISO8601）：{since}"
    try:
        targets = await alist_targets_by_domain_level(
            domain,
            threat_level=threat_level,
            since=since_dt,
            limit=limit,
        )
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    header = f"域 {domain}"
    if threat_level:
        header += f" / {threat_level}"
    if since_dt:
        header += f" / 自 {fmt_beijing(since_dt)}"
    return _format_target_list(targets, header=header + " 目标")


# ==========================================
# 航迹回放
# ==========================================
@tool
async def query_track_history(track_id: str, limit: int = 50) -> str:
    """航迹历史回放：同一 track_id 的多次观测时序。

    适用：用户询问"目标 X 的轨迹""航迹 X 的历史动向"。
    参数：
        track_id: 航迹 ID
        limit: 默认 50，上限 1000
    """
    logger.info("query_track_history called: track_id=%s limit=%s", track_id, limit)
    try:
        targets = await alist_track_history(track_id, limit=limit)
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    if not targets:
        return f"（航迹 {track_id} 无历史记录）"
    lines = [f"## 航迹 {track_id} 历史  共 {len(targets)} 条（按时间正序）\n"]
    for i, t in enumerate(targets, 1):
        lines.append(
            f"{i}. [{fmt_beijing(t.detected_at)}] "
            f"({float(t.longitude):.4f}, {float(t.latitude):.4f}) "
            f"速度 {float(t.speed):.1f}  航向 "
            + (f"{float(t.heading):.0f}°" if t.heading is not None else "未知")
            + f"  等级 {t.threat_level or '-'}"
        )
    return "\n".join(lines)


# ==========================================
# 空间范围查询
# ==========================================
@tool
async def query_targets_within_radius(
    lon: float,
    lat: float,
    radius_km: float,
    domain: Optional[str] = None,
    limit: int = 100,
) -> str:
    """空间范围查询：圆形区域（中心 + 半径）内的目标，BBox 预筛 + haversine 精筛。

    适用：用户询问"X 经度 Y 纬度 半径 Z 公里内有哪些目标"。
    参数：
        lon: 中心经度 [-180, 180]
        lat: 中心纬度 [-90, 90]
        radius_km: 半径（公里），必须 > 0
        domain: 可选，限定域（border/vessel/air）
        limit: 默认 100，上限 1000
    """
    logger.info(
        "query_targets_within_radius called: lon=%s lat=%s r=%s domain=%s",
        lon, lat, radius_km, domain,
    )
    try:
        targets = await alist_targets_within_radius(
            lon, lat, radius_km, domain=domain, limit=limit
        )
    except ValueError as e:
        return f"⚠️ 参数非法：{e}"
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    header = f"({lon:.4f}, {lat:.4f}) 半径 {radius_km}km"
    if domain:
        header += f" / {domain}"
    return _format_target_list(targets, header=header + " 范围内目标")
