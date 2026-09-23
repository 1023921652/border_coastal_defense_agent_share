"""查设备 @tool。"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import DataAccessError, NotFoundError
from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.repository import (
    afetch_device_by_code,
    alist_device_status_history,
)

logger = logging.getLogger(__name__)


# ==========================================
# 按编码查设备
# ==========================================
@tool
async def query_device_by_code(device_code: str) -> str:
    """按设备编码查询单台设备详情（类型、位置、覆盖范围、状态、心跳）。

    适用：用户给出具体设备编码时的查询。
    参数：device_code: 设备编码（如 RADAR_AIR_001）
    """
    logger.info("query_device_by_code called: device=%s", device_code)
    try:
        d = await afetch_device_by_code(device_code)
    except NotFoundError:
        return f"⚠️ 未找到设备：device_code={device_code}"
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    return (
        f"- 设备 {d.device_code}《{d.device_name}》\n"
        f"  类型: {d.device_type}  域: {d.domain_type}  防区: {d.zone_code or '未关联'}\n"
        f"  位置: ({float(d.longitude):.4f}, {float(d.latitude):.4f})"
        + (f"  海拔/水深: {float(d.altitude):.1f}m" if d.altitude is not None else "")
        + "\n"
        f"  覆盖半径: {float(d.coverage_radius):.0f}m"
        f"  方位: {float(d.start_angle):.0f}°-{float(d.end_angle):.0f}°\n"
        f"  状态: {d.status}"
        + (f"  最后心跳: {fmt_beijing(d.last_heartbeat_at)}" if d.last_heartbeat_at else "")
        + "\n"
        + (f"  备注: {d.remark}\n" if d.remark else "")
    )


# ==========================================
# 设备状态变更历史
# ==========================================
@tool
async def query_device_status_history(
    device_code: str,
    since: Optional[str] = None,
    limit: int = 100,
) -> str:
    """设备状态变更流水（用于设备诊断：在线/离线/故障切换历史）。

    适用：用户询问"X 设备最近 Y 时间离线几次""X 设备状态变更记录"。
    参数：
        device_code: 设备编码
        since: ISO8601 起始时间（可选）
        limit: 默认 100，上限 1000
    """
    logger.info(
        "query_device_status_history called: device=%s since=%s limit=%s",
        device_code, since, limit,
    )
    since_dt: Optional[datetime] = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            return f"⚠️ since 格式非法（需 ISO8601）：{since}"
    try:
        history = await alist_device_status_history(
            device_code, since=since_dt, limit=limit
        )
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    if not history:
        return f"（设备 {device_code} 无状态变更记录）"
    lines = [f"## 设备 {device_code} 状态历史  共 {len(history)} 条\n"]
    for h in history:
        prev = h.prev_status or "-"
        lines.append(
            f"- [{fmt_beijing(h.changed_at)}] {prev} → {h.new_status}"
            + (f"  原因: {h.reason}" if h.reason else "")
        )
    return "\n".join(lines)
