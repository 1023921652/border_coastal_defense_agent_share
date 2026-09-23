"""工具返回层时间格式化 helper（与 app/core/time.py 配合）。

为什么单独一层：
- app/core/time.py 是纯工具（无业务语义）
- 本 helper 给 @tool 返回 markdown 用，None 安全 + 统一格式
- 所有工具返回的时间字段都通过这里，避免 LLM 看到 naive ISO 误判时区
"""
from __future__ import annotations

from datetime import datetime

from app.core.time import fmt_bj_iso


def fmt_beijing(dt: datetime | None) -> str:
    """None 安全版格式化：None → '未知'；非 None → 北京 ISO 字符串。

    输出形如 '2026-08-03 14:00:00+08:00'。
    """
    if dt is None:
        return "未知"
    return fmt_bj_iso(dt)
