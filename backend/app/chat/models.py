"""会话索引 ORM（P1 新增；v2 扩展管理字段）。

LangGraph checkpointer 存的是 pickle bytes（无法直接 SQL 检索），本表作为
轻量索引：仅存元数据 + snippet + 关键词，不存全文。全文导出从 chat_messages 表读。

读写路径：
- 写：stream_chat / nonstream_chat 完成后 _upsert_session_index 异步写入
- 读：GET /v1/chat/sessions 列表 + 全文检索 + PATCH/DELETE 管理接口

v2 新增字段（会话管理）：
- title_edited：用户手动改过 title；True 时不被自动摘要覆盖
- tags：用户标签 JSON 数组
- pinned：置顶（list 默认优先 pinned）
- archived：归档（默认不在 list 出现，但可检索/导出）

索引设计：
- ux_chat_sessions_thread：(enterprise_id, thread_id) 唯一约束 + 按 thread 反查
- ix_chat_sessions_user_recent：(enterprise_id, user_id, last_message_at) 用户最近会话分页
- ix_chat_sessions_keywords：(enterprise_id, keywords(255)) 关键词前缀检索
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.mysql.base import Base


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    thread_id: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="LangGraph thread_id（OpenWebUI chat_id / X-Thread-Id）",
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, index=True, comment="租户隔离",
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    title: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True,
        comment="会话标题（首条 user msg 前 50 字；title_edited=True 时用户改过）",
    )
    message_count: Mapped[int] = mapped_column(
        BigInteger, default=0, nullable=False
    )
    last_user_msg_snippet: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="最后一条 user msg 前 200 字"
    )
    last_assistant_msg_snippet: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    keywords: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment="逗号分隔关键词，全文检索用"
    )
    # v2 新增：会话管理字段
    title_edited: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False,
        comment="用户是否手动改过 title；True 时 LLM 自动摘要不覆盖",
    )
    tags: Mapped[Optional[list[Any]]] = mapped_column(
        JSON, nullable=True, comment="用户标签数组（≤20 项）",
    )
    pinned: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True,
        comment="置顶（list 默认 pinned 优先）",
    )
    archived: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True,
        comment="归档（默认不在 list 出现，但可检索/导出）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now().replace(tzinfo=None),
        nullable=False,
    )
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now().replace(tzinfo=None),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        Index("ux_chat_sessions_thread", "enterprise_id", "thread_id", unique=True),
        Index(
            "ix_chat_sessions_user_recent",
            "enterprise_id", "user_id", "last_message_at",
        ),
        Index(
            "ix_chat_sessions_keywords",
            "enterprise_id", "keywords",
            mysql_length={"keywords": 255},
        ),
        Index(
            "ix_chat_sessions_user_pinned",
            "enterprise_id", "user_id", "pinned", "last_message_at",
        ),
    )
