"""通知子包 Pydantic v2 DTO（输入 / 输出）。

设计：
- NotificationCreate：内部广播接口入参（service.abroadcast 调用），extra='forbid' 防脏字段
- NotificationOut：API 输出，datetime 字段用 BjDatetime 序列化（北京时区 ISO 8601）
- NotificationListResponse：游标分页（before_id），避免 OFFSET 性能问题
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, constr

from app.auth.schemas import BjDatetime


# ============ 内部广播入参 ============
class NotificationCreate(BaseModel):
    """内部 service.abroadcast 入参（非公开 API）。

    extra='forbid' 防止 caller 误传字段（如把 user_id 写到 payload 里）。
    category 含 'ops'（运维：基础设施异常 + 后端 500）——仅后端内部广播，
    NotificationClientCreate（公开 API）刻意不含 ops，防客户端伪造运维消息。
    """
    category: Literal["auth", "workspace", "chat", "document", "system", "ops"]
    severity: Literal["info", "success", "warning", "error", "critical"]
    code: constr(max_length=64)
    title: constr(min_length=1, max_length=128)
    body: str | None = Field(default=None, max_length=65000)
    related_type: str | None = Field(default=None, max_length=32)
    related_id: int | None = None
    trace_id: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any] | None = None

    model_config = ConfigDict(extra="forbid")


# ============ API 输出 ============
class NotificationOut(BaseModel):
    """通知输出 DTO。"""
    id: int
    category: str
    severity: str
    code: str
    title: str
    body: Optional[str]
    related_type: Optional[str]
    related_id: Optional[int]
    status: str
    created_at: BjDatetime
    read_at: Optional[BjDatetime] = None
    displayed_at: Optional[BjDatetime] = None

    model_config = ConfigDict(from_attributes=True)


class NotificationListResponse(BaseModel):
    """通知列表（游标分页）。

    - items：当前页数据（按 id DESC 排序，新→旧）
    - has_more：是否有下一页
    - next_before_id：下一页游标（取本页最后一条 id）
    """
    items: list[NotificationOut]
    has_more: bool
    next_before_id: int | None


class MarkAllReadResult(BaseModel):
    """批量已读返回值。"""
    updated: int


class DisplayedMarkRequest(BaseModel):
    """POST /displayed body：前端 toast 弹出后批量上报「已弹出」。"""

    ids: list[int] = Field(min_length=1, max_length=200)


class DisplayedMarkResult(BaseModel):
    """批量上报返回值（marked=本次实际标记数，幂等重报返 0）。"""
    marked: int


class PendingPopupsResponse(BaseModel):
    """GET /pending-popups：待弹出集合（新消息 + 可选 SEVERE 未人工处理）。"""
    items: list[NotificationOut]


class NotificationDeleteResult(BaseModel):
    """单条删除返回值。"""
    deleted: bool
    id: int


class NotificationClientCreate(BaseModel):
    """客户端发起的通知（POST /v1/notifications 用）。

    eid/uid 由 ctx 注入（不可由 client 指定），extra='forbid' 拒绝伪造。
    所有 severity 全部落 MySQL；service.abroadcast → INSERT + Redis PUBLISH → SSE 回推。
    """
    category: Literal["auth", "workspace", "chat", "document", "system"]
    severity: Literal["info", "success", "warning", "error", "critical"]
    code: constr(max_length=64)
    title: constr(min_length=1, max_length=128)
    body: str | None = Field(default=None, max_length=65000)
    related_type: str | None = Field(default=None, max_length=32)
    related_id: int | None = None
    # 禁止传入未在模型中定义的额外字段
    model_config = ConfigDict(extra="forbid")
