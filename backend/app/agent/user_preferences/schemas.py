"""用户偏好档案 DTO（GET/PUT `/v1/user-preferences` 共用）。

max_chars 随 GET 响应下发：前端 textarea maxlength 的单一来源在后端
（与 PUT 413 校验、后台总结落盘截断同用 settings.user_prefs_max_chars），
env 调整上限后前端无需发版。
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class PreferenceOut(BaseModel):
    content: str = ""
    updated_at: str | None = None  # 档案 mtime（无档案 = None）
    max_chars: int = 2000


class PreferenceUpdateIn(BaseModel):
    # 空串 = 清空偏好（注入中间件遇空白自动跳过注入，聊天不受影响）
    content: str = Field(min_length=0)
