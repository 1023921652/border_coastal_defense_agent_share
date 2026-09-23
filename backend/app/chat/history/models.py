"""ChatMessage + ChatMessageKeyword + ChatAsset ORM（chat history v2 新增）。

设计：
- ChatMessage：消息全文持久化（与 Redis checkpoint 解耦，过期不丢）
  - role ∈ user/assistant/tool（SystemMessage 不入库，防 system_prompt 泄漏）
  - content_text：剥多模态后纯文本（≤64KB）
  - raw_payload：完整 langchain message dict（含 tool_calls / image_url）
  - (thread_id, message_uuid) 唯一：同消息二次写跳过（幂等防 retry）
- ChatMessageKeyword：jieba 分词倒排表（搜索主路径）
  - (keyword, message_id) 复合索引：按词项高效 JOIN
- ChatAsset：图片资产元数据（v2.2 新增，配合 Phase 2 资产存储）
  - sha256 去重：同 enterprise 内同 sha 复用同一行（ref_count 累加）
  - 文件本体存 StorageBackend（默认 LocalBackend），DB 仅存元数据
  - message_uuid NULL=上传中未绑定；非空=已绑定到具体消息
  - 跨会话共享：ref_count 引用计数；删消息时 -1，归 0 才删文件
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.mysql.base import Base


class ChatMessage(Base):
    """聊天消息全文持久化（消息级）。

    每条 user / assistant / tool 消息一行；SystemMessage 不入库。
    """
    __tablename__ = "chat_messages"
    __table_args__ = (
        # 用户视图：按时间分页拉某 user 全部消息（跨会话）
        Index(
            "ix_chat_messages_tenant_user_thread",
            "enterprise_id", "user_id", "thread_id", "created_at",
        ),
        # 会话视图：单会话消息分页（按时间正序）
        Index(
            "ix_chat_messages_thread_created",
            "thread_id", "created_at",
        ),
        # 幂等 key：同 (thread_id, message_uuid) 二次写跳过（防 retry 重复）
        UniqueConstraint(
            "thread_id", "message_uuid",
            name="uq_chat_messages_thread_uuid",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="chat_messages_tenant_positive_ck",
        ),
        CheckConstraint(
            "role IN ('user','assistant','tool')",
            name="chat_messages_role_ck",
        ),
        CheckConstraint(
            "LENGTH(content_text) <= 65535",
            name="chat_messages_content_len_ck",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离",
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False,
        comment="消息所属用户ID（与 auth_users.id 对齐）",
    )
    thread_id: Mapped[str] = mapped_column(
        String(128), nullable=False,
        comment="会话ID（与 chat_sessions.thread_id 一致）",
    )
    message_uuid: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="langchain message.id.hex，幂等 key",
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False,
        comment="user / assistant / tool（SystemMessage 不入库）",
    )
    content_text: Mapped[str] = mapped_column(
        Text, nullable=False,
        comment="消息正文（多模态剥图后纯文本；≤64KB）",
    )
    raw_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON, nullable=True,
        comment="完整 langchain message dict（含 tool_calls / image_url）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
        comment="消息时间",
    )


class ChatMessageKeyword(Base):
    """消息关键词倒排（jieba 分词）。

    查询：JOIN chat_messages ON message_id，按 keyword 高效召回。
    """
    __tablename__ = "chat_message_keywords"
    __table_args__ = (
        # 搜索主路径：按 keyword 召回 message_id
        Index(
            "ix_chat_keywords_keyword_msg",
            "keyword", "message_id",
        ),
        # 删除会话时反查（删该会话所有 message 的 keywords）
        Index(
            "ix_chat_keywords_msg",
            "message_id",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="chat_keywords_tenant_positive_ck",
        ),
        CheckConstraint(
            "LENGTH(keyword) BETWEEN 2 AND 64",
            name="chat_keywords_len_ck",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离",
    )
    message_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False,
        comment="软引用 chat_messages.id（删除会话时联动）",
    )
    keyword: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="jieba 切词结果（长度≥2 过滤）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
    )


class ChatAsset(Base):
    """聊天图片资产元数据（v2.2 Phase 2 新增，配合 Phase 2 资产存储）。

    设计：
    - id：secrets.token_urlsafe(22)，不可枚举（不用自增 int）
    - (enterprise_id, sha256) 唯一：同租户同 sha 复用同一行（ref_count 累加）
    - 文件本体存 StorageBackend（默认 LocalBackend），DB 仅存元数据
    - message_uuid NULL=上传中未绑定；非空=已绑定到具体消息
    - 跨会话/跨消息共享：ref_count 引用计数；删消息时 -1，归 0 才删文件
    - last_access_at：LRU 清理依据（配额压力时按时间倒序淘汰）

    路径约定（LocalBackend）：
        {chat_assets_root}/enterprise-{eid}/user-{uid}/assets/{ab}/{asset_id}
        其中 ab = sha256[:2]，做一层分桶避免单目录百万文件
    """
    __tablename__ = "chat_assets"
    __table_args__ = (
        # sha 去重：同 (enterprise_id, sha256) 复用同一行
        UniqueConstraint(
            "enterprise_id", "sha256",
            name="uq_assets_tenant_sha",
        ),
        # 会话视图：删会话 / 列会话资产时按 thread 反查
        Index(
            "ix_assets_thread",
            "enterprise_id", "thread_id",
        ),
        # 消息视图：_deferred_persist 绑定时按 message_uuid 反查
        Index(
            "ix_assets_msg",
            "enterprise_id", "message_uuid",
        ),
        # LRU 淘汰：按 last_access_at 排序，配额压力时找到最旧资产
        Index(
            "ix_assets_lru",
            "enterprise_id", "last_access_at",
        ),
        # 用户配额：SUM(size_bytes) WHERE enterprise_id+user_id
        Index(
            "ix_assets_user",
            "enterprise_id", "user_id",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="chat_assets_tenant_positive_ck",
        ),
        CheckConstraint(
            "size_bytes > 0", name="chat_assets_size_positive_ck",
        ),
        CheckConstraint(
            "ref_count >= 0", name="chat_assets_refcount_ck",
        ),
        CheckConstraint(
            "LENGTH(sha256) = 64", name="chat_assets_sha256_ck",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(32), primary_key=True,
        comment="secrets.token_urlsafe(22)（22 字符 URL-safe ≈ 128 bit 熵）",
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离",
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False,
        comment="上传者（与 auth_users.id 对齐）",
    )
    thread_id: Mapped[str] = mapped_column(
        String(128), nullable=False,
        comment="会话ID（软引用，无 FK；删会话时 GC 处理）",
    )
    message_uuid: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True,
        comment="NULL=上传中未绑定；非空=已绑定到具体消息",
    )
    sha256: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="文件 SHA256 hex（去重 key；同 enterprise 内复用）",
    )
    mime: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="magic bytes 嗅探后的真实 mime（不信 declared_mime）",
    )
    size_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False,
        comment="文件大小（字节）",
    )
    width: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Pillow 解析图片宽（EXIF 剥离后）",
    )
    height: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Pillow 解析图片高（EXIF 剥离后）",
    )
    duration_ms: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="GIF 动图时长（毫秒；NULL=静态图）",
    )
    thumb_small: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
        comment="缩略图 asset_id（200x200；递归引用本表，前端首屏渲染）",
    )
    thumb_large: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
        comment="缩略图 asset_id（800x800；递归引用本表，点击放大）",
    )
    ref_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
        comment="引用计数（同 sha 跨消息共享；0 时 GC 删文件 + DB row）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
        comment="首次上传时间",
    )
    last_access_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
        comment="最近 GET 时间（LRU 清理依据；上传时 = created_at）",
    )
