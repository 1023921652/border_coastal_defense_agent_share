"""查防区 @tool。"""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.tool._shared.exceptions import DataAccessError, NotFoundError
from app.agent.tool._shared.dt_format import fmt_beijing
from app.agent.tool._shared.repository import (
    afetch_zone_by_code,
    afetch_zone_children,
    afetch_zone_descendants,
    afetch_zone_path,
    alist_zones,
)
from app.agent.defense.models import DefenseZone

logger = logging.getLogger(__name__)


def _format_zone(z: DefenseZone, indent: int = 0) -> str:
    """单防区格式化。"""
    pad = "  " * indent
    return (
        f"{pad}- 防区 {z.zone_code}《{z.zone_name}》\n"
        f"{pad}  级别: {z.zone_level}  域: {z.domain_type}\n"
        f"{pad}  中心: ({float(z.center_lon):.4f}, {float(z.center_lat):.4f})\n"
        f"{pad}  默认处置级别: {z.threat_response_level}  状态: {'启用' if z.status == 1 else '停用'}\n"
        + (f"{pad}  备注: {z.remark}\n" if z.remark else "")
    )


# ==========================================
# 列出所有防区（精简）
# ==========================================
@tool
async def query_all_zones() -> str:
    """查询系统中所有防区的精简列表（仅返回编码/名称/级别/域，详情请再用 query_zone_by_code 查）。

    适用：
    - 用户问"系统有哪些防区""列出所有防区""防区目录"
    - 用户提到一个 zone_code 但不确定是否存在（先列全部核对）
    - 用户没给具体 zone_code 却问防区相关问题（先列全部再追查）

    返回：所有启用防区的精简列表（按 zone_path 字母序，同父节点相邻），每行一条
    """
    logger.info("query_all_zones called")
    try:
        zones = await alist_zones()
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    if not zones:
        return "（系统中无防区数据）"
    lines = [f"## 防区列表  共 {len(zones)} 个\n"]
    for z in zones:
        lines.append(
            f"- {z.zone_code}《{z.zone_name}》  级别: {z.zone_level}  域: {z.domain_type}"
        )
    return "\n".join(lines)


# ==========================================
# 按 code 查防区
# ==========================================
@tool
async def query_zone_by_code(zone_code: str) -> str:
    """按防区编码查询单个防区详情（级别、域、中心点、默认处置级别）。

    适用：用户给出具体防区编码（如 SEA_CORE_01）时的查询。
    推荐流程：如果用户未明确给出 zone_code、或不确定编码是否存在，
             请先调用 query_all_zones 列出所有防区，再用真实 zone_code 调本工具。

    参数：zone_code: 防区编码（如 SEA_CORE_01，必须真实存在）
    """
    logger.info("query_zone_by_code called: zone=%s", zone_code)
    try:
        z = await afetch_zone_by_code(zone_code)
    except NotFoundError:
        return f"⚠️ 未找到防区：zone_code={zone_code}"
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    return _format_zone(z)


# ==========================================
# 防区树
# ==========================================
@tool
async def query_zone_tree(zone_code: str, mode: str = "ancestors") -> str:
    """查询防区的祖先链或后代树。

    适用：
    - mode='ancestors'：查询某防区的所有上级（用于"X 防区属于哪个警戒区"）
    - mode='descendants'：查询某防区的所有下级（用于"X 警戒区下有哪些核心区"）
    参数：
        zone_code: 防区编码
        mode: ancestors 或 descendants（默认 ancestors）
    """
    logger.info("query_zone_tree called: zone=%s mode=%s", zone_code, mode)
    if mode not in ("ancestors", "descendants"):
        return f"⚠️ mode 非法：{mode}（应为 ancestors 或 descendants）"
    try:
        if mode == "ancestors":
            zones = await afetch_zone_path(zone_code)
            header = f"防区 {zone_code} 祖先链（从根到当前）"
            indent_fn = lambda i: i  # 嵌套层次
        else:
            zones = await afetch_zone_descendants(zone_code)
            header = f"防区 {zone_code} 所有后代"
            indent_fn = lambda i: 1  # 后代平铺
    except NotFoundError:
        return f"⚠️ 未找到防区：zone_code={zone_code}"
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"

    if not zones:
        return f"（{header}：无）"

    lines = [f"## {header}  共 {len(zones)} 个\n"]
    for i, z in enumerate(zones):
        lines.append(_format_zone(z, indent=indent_fn(i)))
    return "\n".join(lines)


# ==========================================
# 防区内设备
# ==========================================
@tool
async def query_zone_devices(zone_code: str) -> str:
    """查询某防区内部署的所有设备。

    适用：用户询问"X 防区有哪些雷达/光电/AIS 设备"。
    参数：zone_code: 防区编码
    """
    logger.info("query_zone_devices called: zone=%s", zone_code)
    try:
        from app.agent.tool._shared.repository import alist_devices_by_zone
        devices = await alist_devices_by_zone(zone_code)
    except DataAccessError as e:
        return f"⚠️ 查询失败 [{e.error_code}]：{e.user_msg}（{e.detail}）"
    if not devices:
        return f"（防区 {zone_code} 无部署设备）"
    lines = [f"## 防区 {zone_code} 设备  共 {len(devices)} 台\n"]
    for d in devices:
        lines.append(
            f"- {d.device_code}《{d.device_name}》\n"
            f"  类型: {d.device_type}  域: {d.domain_type}\n"
            f"  位置: ({float(d.longitude):.4f}, {float(d.latitude):.4f})"
            + (f"  海拔: {float(d.altitude):.1f}m" if d.altitude is not None else "")
            + "\n"
            f"  覆盖半径: {float(d.coverage_radius):.0f}m"
            f"  方位: {float(d.start_angle):.0f}°-{float(d.end_angle):.0f}°\n"
            f"  状态: {d.status}"
            + (f"  最后心跳: {fmt_beijing(d.last_heartbeat_at)}" if d.last_heartbeat_at else "")
            + "\n"
        )
    return "\n".join(lines)
