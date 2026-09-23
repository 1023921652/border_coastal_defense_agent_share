"""前端 UI 控制 @tool（需求二十三）—— 让 main agent 用自然语言驱动前端面板操作。

架构说明（两段式信令，后端工具无法直接触碰浏览器 DOM）：
1. 本层工具只返回「✅ / ⚠️」中文结果文本：✅ 给 LLM 转述（助手气泡反馈
   「打开成功 / 关闭成功」），⚠️ 表示失败；
2. 真正的 UI 动作由 chat service 在 on_tool_end 捕获成功的 ui_* 调用后，
   通过 SSE 自定义帧 `delta.ui_action` 下发，前端 chat store 执行。

⚠️ 前缀是 service.py 判断成败的契约（不以 ⚠️ 开头 = 成功 → 发 ui_action 帧），
文案改动必须同步 `app/chat/service.py::_ui_action_payload` 与前端白名单。
"""
from __future__ import annotations

import logging
from typing import Literal

from langchain_core.tools import tool

logger = logging.getLogger(__name__)

# 面板 view 枚举 ↔ 前端 core/stores/ui.ts activeView（chat 由 close_panel 表达，不在打开枚举内）
PANEL_VIEWS: dict[str, str] = {
    "search": "文档与历史消息检索",
    "workspace": "用户空间",
    "messages": "信息中心",
    "settings": "设置",
}


@tool
async def ui_open_panel(view: Literal["search", "workspace", "messages", "settings"]) -> str:
    """打开前端功能面板。当用户说「打开文档检索 / 历史消息检索」「打开用户空间 / 知识库」
    「打开信息中心 / 通知」「打开设置 / 设置面板」时调用本工具。

    参数 view 取值（四选一）：
    - search：文档与历史消息检索面板
    - workspace：用户空间（含知识库 / 快捷访问 / 用户偏好 / 模型用量）
    - messages：信息中心（站内通知）
    - settings：设置面板
    """
    try:
        label = PANEL_VIEWS.get(view)
        if label is None:
            # 双防御：Literal 已在 schema 层拦截，这里兜 LLM 直连 / 兼容层漏网
            return f"⚠️ 未知面板：{view}（可选：search / workspace / messages / settings）"
        logger.info("ui_open_panel: view=%s", view)
        return f"✅ 已打开：{label}"
    except Exception as e:  # pragma: no cover - 纯字符串拼接，防御性兜底
        logger.warning("ui_open_panel failed: %s", e)
        return f"⚠️ 打开面板失败：{e}"


@tool
async def ui_close_panel() -> str:
    """关闭当前打开的功能面板，返回聊天界面。当用户说「关闭面板」「返回聊天」
    「不用看了，关掉」时调用本工具。"""
    try:
        logger.info("ui_close_panel")
        return "✅ 已关闭功能面板，返回聊天界面"
    except Exception as e:  # pragma: no cover
        logger.warning("ui_close_panel failed: %s", e)
        return f"⚠️ 关闭面板失败：{e}"


@tool
async def ui_toggle_maximize() -> str:
    """切换助手窗口最大化 / 还原。当用户说「最大化」「全屏」「还原窗口」「恢复大小」时调用本工具。"""
    try:
        logger.info("ui_toggle_maximize")
        return "✅ 已切换窗口最大化/还原"
    except Exception as e:  # pragma: no cover
        logger.warning("ui_toggle_maximize failed: %s", e)
        return f"⚠️ 调整窗口大小失败：{e}"


@tool
async def ui_minimize_panel() -> str:
    """最小化助手面板（收起为悬浮球）。当用户说「最小化」「收起面板」「隐藏窗口」时调用本工具。"""
    try:
        logger.info("ui_minimize_panel")
        return "✅ 面板已最小化"
    except Exception as e:  # pragma: no cover
        logger.warning("ui_minimize_panel failed: %s", e)
        return f"⚠️ 最小化面板失败：{e}"


@tool
async def ui_toggle_sidebar() -> str:
    """切换左侧边栏（快捷菜单）展开 / 折叠。当用户说「收起侧边栏」「展开侧边栏」
    「隐藏左侧菜单」时调用本工具。"""
    try:
        logger.info("ui_toggle_sidebar")
        return "✅ 已切换侧边栏展开/折叠"
    except Exception as e:  # pragma: no cover
        logger.warning("ui_toggle_sidebar failed: %s", e)
        return f"⚠️ 切换侧边栏失败：{e}"
