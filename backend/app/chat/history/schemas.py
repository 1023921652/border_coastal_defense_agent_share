"""chat history API DTO（Pydantic v2）。

覆盖 8 个路由的请求/响应模型：
- 会话列表 / 详情 / 更新 / 删除
- 消息列表
- 单会话导出
- 批量导出
- 跨会话全文搜索
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


# ============ 会话段 ============
class SessionUpdateReq(BaseModel):
    """PATCH /v1/chat/sessions/{thread_id} 入参。

    全部字段 Optional；至少 1 个非空，否则 422 no_fields_to_update。
    """
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    tags: Optional[list[str]] = Field(None, max_length=20)
    pinned: Optional[bool] = None
    archived: Optional[bool] = None


class SessionDetail(BaseModel):
    """会话详情（list item / GET 单 / PATCH 返回）。"""
    thread_id: str
    title: Optional[str] = None
    title_edited: bool
    tags: list[str] = Field(default_factory=list)
    pinned: bool
    archived: bool
    message_count: int
    last_user_msg_snippet: Optional[str] = None
    last_assistant_msg_snippet: Optional[str] = None
    keywords: Optional[str] = None
    created_at: datetime
    last_message_at: datetime


class SessionListPage(BaseModel):
    """GET /v1/chat/sessions 响应。"""
    total: int
    page: int
    page_size: int
    items: list[SessionDetail]


# ============ 消息段 ============
class MessageItem(BaseModel):
    """单条消息（list_messages 返回）。

    Phase 3 扩展：image_asset_ids（asset://<id> 协议解析结果）+ image_thumbs
    （asset_id → thumb_small_url，前端首屏渲染快）。
    """
    id: int
    message_uuid: str
    role: str
    content_text: str
    created_at: datetime
    image_asset_ids: list[str] = Field(default_factory=list)
    image_thumbs: dict[str, str] = Field(default_factory=dict)


class MessageListPage(BaseModel):
    """GET /v1/chat/sessions/{thread_id}/messages 响应（旧版 offset 分页）。"""
    total: int
    page: int
    page_size: int
    items: list[MessageItem]


class MessageCursorPage(BaseModel):
    """GET /v1/chat/sessions/{thread_id}/messages?before=... 响应（cursor 分页）。

    前端首次拉 → items ASC；滚动到顶 → 用 next_cursor 加载更早一页。
    next_cursor=None 表示已到最早。
    """
    items: list[MessageItem]
    has_more: bool
    next_cursor: Optional[str] = None


# ============ 搜索段 ============
class SearchReq(BaseModel):
    """POST /v1/chat/messages/search 入参。"""
    keyword: str = Field(..., min_length=1, max_length=64)
    thread_id: Optional[str] = Field(None, max_length=128)
    page: int = Field(1, ge=1)
    page_size: int = Field(50, ge=1, le=100)


class SearchResultItem(BaseModel):
    """搜索单条命中（含高亮 snippet）。"""
    thread_id: str
    thread_title: Optional[str] = None
    message_id: int
    role: str
    content_snippet: str                          # 含 <mark>keyword</mark>
    created_at: datetime


class SearchResultPage(BaseModel):
    """搜索结果分页。"""
    total: int
    page: int
    page_size: int
    items: list[SearchResultItem]


# ============ 导出段 ============
class ExportReq(BaseModel):
    """POST /v1/chat/sessions/{thread_id}/export 入参。"""
    format: Literal["md", "json"] = "md"


class DeleteResult(BaseModel):
    """DELETE /v1/chat/sessions/{thread_id} 响应。"""
    deleted: bool
    thread_id: str
    message_count: int


class DeleteMessagesRequest(BaseModel):
    """DELETE /v1/chat/sessions/{thread_id}/messages 入参。

    message_ids 为 chat_messages.id（前端多选导出的稳定 key）。
    不存在 / 非本人会话的 id 静默跳过（幂等，不报错）。
    """
    message_ids: list[int] = Field(min_length=1, max_length=200)


class DeleteMessagesResponse(BaseModel):
    """DELETE /v1/chat/sessions/{thread_id}/messages 响应。"""
    deleted: int


# ============ 资产段（Phase 2）============
class AssetUploadResponse(BaseModel):
    """POST /v1/chat/sessions/{thread_id}/assets 响应。

    thumb_*_url 由 routes 层拼接（含 thread_id + asset_id）。
    dedup_hit=true 时表示同 sha 已存，ref_count 已 +1。
    """
    asset_id: str
    sha256: str
    mime: str
    size: int
    width: Optional[int] = None
    height: Optional[int] = None
    duration_ms: Optional[int] = None
    thumb_small_url: Optional[str] = None
    thumb_large_url: Optional[str] = None
    dedup_hit: bool = False


class AssetDeleteResult(BaseModel):
    """DELETE asset 响应。deleted=true 表示文件已删（ref_count 减到 0）；
    false 表示仅 ref_count-1（仍有引用）。"""
    deleted: bool
    asset_id: str
    ref_count: Optional[int] = None    # 当 deleted=false 时的剩余计数


# ============ 一次性导入（Phase 7 迁移）============
class ImportMessageItem(BaseModel):
    """单条导入消息（前端 localStorage v3_chat_<scope> 格式）。"""
    role: Literal["user", "assistant"] = "user"
    content: str = Field(..., min_length=0, max_length=65000)
    ts: Optional[float] = None               # 毫秒级 unix 时间戳；None=now()


class ImportReq(BaseModel):
    """POST /v1/chat/sessions/import 入参。

    thread_id 缺省时由后端生成（按 user_id 拼接，向后兼容旧 SPA 单会话）。
    images 是 base64 data URL 列表，后端按 ts 顺序关联到对应消息。
    """
    thread_id: Optional[str] = Field(None, max_length=128)
    title: Optional[str] = Field(None, max_length=200)
    messages: list[ImportMessageItem] = Field(..., min_length=1, max_length=2000)


class ImportResult(BaseModel):
    """导入响应：成功条数 + 失败条数 + 错误详情（前 N 条）。"""
    thread_id: str
    imported: int
    failed: int
    errors: list[str] = Field(default_factory=list)        # 最多 20 条，超出省略
