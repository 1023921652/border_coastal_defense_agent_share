# 主 agent 挂载的 6 个 tool 中文状态文案
# 前端 frontend/src/constants/toolLabels.ts 镜像同一份；新增 tool 时双端同步
# 用途：astream_events v2 的 on_tool_start/end/error 事件推送给前端时，
#       把 tool name 翻译成「正在进行威胁评估」类业务文案（参考 Claude Code ⚡Searching）
TOOL_LABELS: dict[str, str] = {
    "route_to_threat_assessment": "正在执行威胁评估智能体",
    "route_to_emergency_response": "正在执行应急预案智能体",
    "route_to_intel_query": "正在执行情报查询智能体",
    "route_to_rag_search": "正在执行文档检索智能体",
    "route_to_weather": "正在查询天气",
    "get_current_time": "正在校准时间",
    "route_to_situation": "正在执行态势聚合智能体",
    # 前端 UI 控制（需求二十三）
    "ui_open_panel": "正在打开功能面板",
    "ui_close_panel": "正在关闭功能面板",
    "ui_toggle_maximize": "正在调整窗口大小",
    "ui_minimize_panel": "正在最小化面板",
    "ui_toggle_sidebar": "正在切换侧边栏",
}


def label_for(tool_name: str) -> str:
    """未知 tool fallback：'正在执行 {name}'（防御性，主 agent 新增 tool 时应同步上表）"""
    return TOOL_LABELS.get(tool_name, f"正在执行 {tool_name}")
