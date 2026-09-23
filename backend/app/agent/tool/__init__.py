"""
"""
from __future__ import annotations

from app.agent.tool.targets import (
    query_target_by_id,
    query_targets_by_domain_level,
    query_targets_by_zone,
    query_targets_within_radius,
    query_track_history,
)
from app.agent.tool.zones import (
    query_all_zones,
    query_zone_by_code,
    query_zone_devices,
    query_zone_tree,
)
from app.agent.tool.devices import (
    query_device_by_code,
    query_device_status_history,
)
from app.agent.tool.assessments import query_assessment_history
from app.agent.tool.time import get_current_time
from app.agent.tool.weather import (
    query_weather_alerts,
    query_weather_by_latlon,
    query_weather_by_zone,
    query_weather_forecast,
)
from app.agent.tool.situation import (
    query_anomaly_targets,
    query_device_fleet_status,
    query_recent_threats_summary,
    query_situation_summary,
    query_target_count_by_domain,
    query_target_period_compare,
)
# mineru RAG 三件套（供 RAG_SEARCH_TOOLS 用；不在 ALL_COMMON_TOOLS，
# 因为旧主 agent 通过 lifespan 单独装配 mineru_tools）
from app.agent.rag.mineru_rag.tools import (
    mineru_decomposed_search,
    mineru_fulltext_search,
    mineru_simple_search,
)
# 前端 UI 控制（需求二十三）：main agent 专用，不进 ALL_COMMON_TOOLS / inner agents
from app.agent.tool.frontend.tools import (
    ui_close_panel,
    ui_minimize_panel,
    ui_open_panel,
    ui_toggle_maximize,
    ui_toggle_sidebar,
)


# 注意（v2.1 supervisor-only 改造）：主 agent 不再使用此列表。
# 仅 emergency_response inner agent 复用（不含 route_to_*，不会循环）。
# 主 agent 工具改为 [get_current_time] + [5 个 route_to_*]，详见 app/core/lifespan.py
ALL_COMMON_TOOLS = [
    # time
    get_current_time,
    # targets
    query_target_by_id,
    query_targets_by_zone,
    query_targets_by_domain_level,
    query_track_history,
    query_targets_within_radius,
    # zones
    query_all_zones,
    query_zone_by_code,
    query_zone_tree,
    query_zone_devices,
    # devices
    query_device_by_code,
    query_device_status_history,
    # assessments
    query_assessment_history,
    # weather
    query_weather_by_latlon,
    query_weather_by_zone,
    query_weather_forecast,
    query_weather_alerts,
]

# ============ Supervisor-only 工具分组（供各 inner agent 使用）============
# 主 agent 仅挂载 6 个工具（time + 5 route_to_*），其余 16 个工具下沉到 3 个
# 新子代理 inner。每个子代理 inner 复用对应分组，工具实例是 module-level
# singleton，多个 inner agent 共享引用无副作用（agent 实例独立）。

# intel_query inner 专用：12 个查询 @tool
# 不含 get_current_time（时间词由主 agent 预解析后通过 context_hint 传 time_iso）
# 不含 weather（在 weather 子代理）
# 不含 route_to_*（防递归）
INTEL_QUERY_TOOLS = [
    # targets
    query_target_by_id,
    query_targets_by_zone,
    query_targets_by_domain_level,
    query_track_history,
    query_targets_within_radius,
    # zones
    query_all_zones,
    query_zone_by_code,
    query_zone_tree,
    query_zone_devices,
    # devices
    query_device_by_code,
    query_device_status_history,
    # assessments
    query_assessment_history,
]

# rag_search inner 专用：3 个 mineru @tool
RAG_SEARCH_TOOLS = [
    mineru_simple_search,
    mineru_decomposed_search,
    mineru_fulltext_search,
]

# weather inner 专用：4 个天气 @tool
WEATHER_TOOLS = [
    query_weather_by_latlon,
    query_weather_by_zone,
    query_weather_forecast,
    query_weather_alerts,
]

# 前端 UI 控制专用：5 个 ui_* @tool（需求二十三）
# 仅 main agent 装配（lifespan 三分支显式追加）；inner agent 无浏览器上下文，
# 挂载只会诱导 LLM 空转——故不并入 ALL_COMMON_TOOLS / 各 inner 分组
FRONTEND_TOOLS = [
    ui_open_panel,
    ui_close_panel,
    ui_toggle_maximize,
    ui_minimize_panel,
    ui_toggle_sidebar,
]

EMERGENCY_RESPONES_TOOLS = [
    # targets
    query_target_by_id,
    query_targets_by_zone,
    query_targets_by_domain_level,
    query_track_history,
    query_targets_within_radius,
    # zones
    query_all_zones,
    query_zone_by_code,
    query_zone_tree,
    query_zone_devices,
    # devices
    query_device_by_code,
    query_device_status_history,
    # assessments
    query_assessment_history,
] + WEATHER_TOOLS

# situation inner 专用：6 个聚合 @tool（P1 新增）
# 不含 route_to_*（防递归）；不进 ALL_COMMON_TOOLS（主 agent flat 模式不需要）
SITUATION_TOOLS = [
    query_situation_summary,
    query_target_count_by_domain,
    query_anomaly_targets,
    query_recent_threats_summary,
    query_device_fleet_status,
    query_target_period_compare,
]