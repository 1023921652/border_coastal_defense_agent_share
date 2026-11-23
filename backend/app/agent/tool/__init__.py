"""
"""
from __future__ import annotations

from app.agent.tool.time import get_current_time
from app.agent.tool.weather import (
    query_weather_alerts,
    query_weather_by_latlon,
    query_weather_forecast,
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
# 算子 @tool（operator :8005 四算子的 LLM 侧封装）
from app.agent.tool.operators import (
    op_coa,
    op_intent,
    op_situation_synthesis,
    op_threat,
)


# ============ 工具分组常量 ============
# defense 业务下线（v3）后，targets/zones/devices/assessments/situation
# 查询 @tool 及其分组常量已整体移除，公共工具收敛为 time + weather。

# weather inner 专用：3 个天气 @tool（zone_code 路径随 defense_zones 表下线删除）
WEATHER_TOOLS = [
    query_weather_by_latlon,
    query_weather_forecast,
    query_weather_alerts,
]

# 公共工具组（lifespan common_tools 组 / flat 模式主 agent 装配）
ALL_COMMON_TOOLS = [get_current_time] + WEATHER_TOOLS

# rag_search inner 专用：3 个 mineru @tool
RAG_SEARCH_TOOLS = [
    mineru_simple_search,
    mineru_decomposed_search,
    mineru_fulltext_search,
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

# 海防研判算子 @tool：主控人工询问入口（子图节点走 _shared/operators.py 服务层，
# 不经过 @tool）；op_coa 单独挂主控（阶段四方案生成 / 值班员人工询问处置建议）
MARITIME_TOOLS = [
    op_intent,
    op_threat,
    op_situation_synthesis,
]

# 海防研判轮（定时节拍专用）：仅主控调度变体装配（build_scheduled_agent
# 显式挂载），用户对话实例不挂——前端不可触发完整研判轮（结构性隔离）
from app.agent.tool.maritime_round import run_maritime_round  # noqa: E402

MARITIME_ROUND_TOOLS = [run_maritime_round]
