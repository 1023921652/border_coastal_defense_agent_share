"""前端 UI 控制工具（app/agent/tool/frontend/）单元测试。

覆盖：
- FRONTEND_TOOLS 数量契约（5 个，lifespan 装配依赖）
- 5 个工具成功文案（✅ 前缀，给 LLM 转述；open_panel 四个 view 的中文名映射）
- 非法 view 双防御：ainvoke 走 pydantic Literal 拦截；coroutine 直调走体内白名单 ⚠️
- ⚠️ 前缀契约：service.py 靠「不以 ⚠️ 开头」判断成功才发 ui_action 帧
"""
import pytest

from app.agent.tool import FRONTEND_TOOLS
from app.agent.tool.frontend.tools import (
    ui_close_panel,
    ui_minimize_panel,
    ui_open_panel,
    ui_toggle_maximize,
    ui_toggle_sidebar,
)


def test_frontend_tools_count():
    """装配契约：恰好 5 个工具（lifespan 三分支与 SYSTEM_PROMPT H 段对齐）。"""
    assert len(FRONTEND_TOOLS) == 5
    # StructuredTool 不可 hash，按 name 比较
    assert {t.name for t in FRONTEND_TOOLS} == {
        "ui_open_panel", "ui_close_panel", "ui_toggle_maximize",
        "ui_minimize_panel", "ui_toggle_sidebar",
    }


@pytest.mark.parametrize(
    ("view", "label"),
    [
        ("search", "文档与历史消息检索"),
        ("workspace", "用户空间"),
        ("messages", "信息中心"),
        ("settings", "设置"),
    ],
)
async def test_open_panel_success_copy(view, label):
    """四个 view 均返回 ✅ 成功文案（含中文面板名）。"""
    out = await ui_open_panel.ainvoke({"view": view})
    assert out == f"✅ 已打开：{label}"


async def test_open_panel_invalid_view_schema_rejected():
    """ainvoke 非法 view：pydantic Literal 校验拦截（第一道防线，不进函数体）。"""
    with pytest.raises(Exception):
        await ui_open_panel.ainvoke({"view": "nonexistent"})


async def test_open_panel_invalid_view_body_guard():
    """coroutine 直调非法 view（绕过 schema）：体内白名单兜底返 ⚠️（第二道防线）。"""
    out = await ui_open_panel.coroutine("nonexistent")
    assert out.startswith("⚠️")


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        (ui_close_panel, "✅ 已关闭功能面板，返回聊天界面"),
        (ui_toggle_maximize, "✅ 已切换窗口最大化/还原"),
        (ui_minimize_panel, "✅ 面板已最小化"),
        (ui_toggle_sidebar, "✅ 已切换侧边栏展开/折叠"),
    ],
)
async def test_no_arg_tools_success_copy(tool, expected):
    """无参工具成功文案逐字锁定（前端 ui_action 帧契约的镜像）。"""
    out = await tool.ainvoke({})
    assert out == expected
