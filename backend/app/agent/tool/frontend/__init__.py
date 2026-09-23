# 前端 UI 控制工具子包（main agent 专用）
from app.agent.tool.frontend.tools import (
    ui_close_panel,
    ui_minimize_panel,
    ui_open_panel,
    ui_toggle_maximize,
    ui_toggle_sidebar,
)

__all__ = [
    "ui_open_panel",
    "ui_close_panel",
    "ui_toggle_maximize",
    "ui_minimize_panel",
    "ui_toggle_sidebar",
]
