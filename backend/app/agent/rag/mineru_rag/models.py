"""Mineru RAG 多租户 + 分类管理 MySQL ORM（v2 + workspace 扩展）。

设计要点：
- MineruCategory：自定义分类（用户 CRUD）；(enterprise_id, code) + (enterprise_id, name) 唯一
- MineruFolder：知识库下的文件夹（最多 1 层嵌套，业务层校验）
- MineruDocument：文档元信息 + category_id / folder_id FK（ondelete=SET NULL）
- document_id = CRC32(title)（与 Milvus chapter/sentence 的 document_id 对齐）
- 与 Milvus 是双写关系：MySQL 真相源 + Milvus 镜像 filter
- visibility + owner_user_id：public=同企业全员可见；private=仅 owner 可见
- 不加 enterprise_id FK（跨模块硬 FK 会造成迁移耦合，与 defense / chat_history 约定一致）
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import now_bj_naive
from app.db.mysql.base import Base


# 可见性枚举（与 DB 列 default 对齐）
VISIBILITY_PUBLIC = "public"
VISIBILITY_PRIVATE = "private"
VISIBILITY_VALUES = (VISIBILITY_PUBLIC, VISIBILITY_PRIVATE)


class MineruCategory(Base):
    """Mineru RAG 自定义分类（知识库）。

    业务约束：
    - (enterprise_id, code) 唯一：同企业内 code 不可重复
    - (enterprise_id, name) 唯一：同企业内显示名不可重复（code 缺省时自动生成随机值
      永不碰撞，name 是用户可见的唯一标识，须 DB 层兜底防同名，与 folder 同款防线）
    - code 格式 `^[a-z][a-z0-9_]{1,31}$`（pydantic 校验，DB 层不重复加 CHECK 因 MySQL 8 CHECK 支持有限）
    - code 不可改（PATCH 不接受 code 字段），引用稳定性
    - 删除时旗下文档 category_id 自动 SET NULL（FK ondelete）
    - visibility：
        · public：同企业全员可见（如 seed-defaults 创建的 regulation/plan/technical）
        · private：仅 owner_user_id 可见
    """
    __tablename__ = "mineru_categories"
    __table_args__ = (
        UniqueConstraint(
            "enterprise_id", "code",
            name="ux_mineru_cat_eid_code",
        ),
        UniqueConstraint(
            "enterprise_id", "name",
            name="ux_mineru_cat_eid_name",
        ),
        Index(
            "ix_mineru_cat_eid_sort",
            "enterprise_id", "sort_order",
        ),
        Index(
            "ix_mineru_cat_eid_vis",
            "enterprise_id", "visibility",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="ck_mineru_cat_eid_pos",
        ),
        CheckConstraint(
            f"visibility IN {VISIBILITY_VALUES!r}",
            name="ck_mineru_cat_visibility_enum",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离（软引用 auth_enterprises.id）",
    )
    code: Mapped[str] = mapped_column(
        String(32), nullable=False,
        comment="分类代码（小写字母/数字/下划线，不可改）",
    )
    name: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="分类显示名（中文，可改）",
    )
    description: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True,
        comment="分类描述（可空）",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
        comment="排序值（小→大，前端列表顺序）",
    )
    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, default=VISIBILITY_PRIVATE,
        server_default=VISIBILITY_PRIVATE,
        comment="public=同企业可见；private=仅 owner 可见",
    )
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="所有者 user_id（visibility=private 时仅此人可见；public 可 NULL）",
    )
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="创建者 user_id（软引用 auth_users.id）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
        comment="创建时间（北京墙上时间 naive）",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
        onupdate=now_bj_naive,
        comment="更新时间（北京墙上时间 naive）",
    )


class MineruFolder(Base):
    """知识库下的文件夹（最多 1 层嵌套，业务层强制）。

    业务约束：
    - (enterprise_id, category_id, parent_folder_id, name) 唯一：同目录下名称唯一
    - parent_folder_id 为 NULL 表示知识库根目录下的文件夹
    - parent_folder_id 非 NULL 时，业务层校验其 parent_folder_id 必须为 NULL（防 2 层嵌套）
    - 删除时子文件夹 CASCADE 删除；旗下文档 folder_id 自动 SET NULL
    - visibility 与 MineruCategory 同语义
    """
    __tablename__ = "mineru_folders"
    __table_args__ = (
        UniqueConstraint(
            "enterprise_id", "category_id", "parent_folder_id", "name",
            name="ux_mineru_folder_eid_cat_parent_name",
        ),
        Index(
            "ix_mineru_folder_eid_cat_parent",
            "enterprise_id", "category_id", "parent_folder_id",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="ck_mineru_folder_eid_pos",
        ),
        CheckConstraint(
            f"visibility IN {VISIBILITY_VALUES!r}",
            name="ck_mineru_folder_visibility_enum",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离",
    )
    category_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mineru_categories.id", ondelete="CASCADE"),
        nullable=False,
        comment="所属知识库（删知识库 CASCADE 删 folder）",
    )
    parent_folder_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("mineru_folders.id", ondelete="CASCADE"),
        nullable=True,
        comment="父文件夹（NULL=知识库根；非 NULL 时业务层校验为根级 folder）",
    )
    name: Mapped[str] = mapped_column(
        String(128), nullable=False,
        comment="文件夹名（同目录唯一）",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
        comment="排序值",
    )
    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, default=VISIBILITY_PRIVATE,
        server_default=VISIBILITY_PRIVATE,
        comment="public=同企业可见；private=仅 owner 可见",
    )
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="所有者 user_id",
    )
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="创建者 user_id",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
        onupdate=now_bj_naive,
    )


class MineruDocument(Base):
    """Mineru RAG 文档元信息（与 Milvus 双写）。

    设计：
    - document_id = CRC32(title)：与 Milvus collection.document_id 对齐（稳定跨重传）
    - (enterprise_id, document_id) 唯一：同名文档同企业内复用（追写 chapter 模式）
    - category_id FK ondelete=SET NULL：删分类不删文档
    - folder_id FK ondelete=SET NULL：删文件夹时兜底清引用（业务层先显式归「未分类」）
    - content_sha256：去重依据（与 Redis dedup key 一致）
    - visibility：与 MineruCategory 同语义；fire-and-forget upsert 时透传
    """
    __tablename__ = "mineru_documents"
    __table_args__ = (
        UniqueConstraint(
            "enterprise_id", "document_id",
            name="ux_mineru_doc_eid_did",
        ),
        Index(
            "ix_mineru_doc_eid_cat",
            "enterprise_id", "category_id",
        ),
        Index(
            "ix_mineru_doc_eid_folder",
            "enterprise_id", "folder_id",
        ),
        Index(
            "ix_mineru_doc_eid_sha",
            "enterprise_id", "content_sha256",
        ),
        Index(
            "ix_mineru_doc_eid_vis",
            "enterprise_id", "visibility",
        ),
        CheckConstraint(
            "enterprise_id > 0", name="ck_mineru_doc_eid_pos",
        ),
        CheckConstraint(
            f"visibility IN {VISIBILITY_VALUES!r}",
            name="ck_mineru_doc_visibility_enum",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True,
    )
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="租户隔离",
    )
    document_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False,
        comment="文档 ID = CRC32(title)，与 Milvus 对齐",
    )
    document_title: Mapped[str] = mapped_column(
        String(512), nullable=False,
        comment="文档标题（文件名 stem）",
    )
    category_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("mineru_categories.id", ondelete="SET NULL"),
        nullable=True,
        comment="所属分类（删分类时 SET NULL）",
    )
    folder_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("mineru_folders.id", ondelete="SET NULL"),
        nullable=True,
        comment="所属文件夹（删文件夹时 SET NULL，回退到知识库根）",
    )
    original_filename: Mapped[Optional[str]] = mapped_column(
        String(512), nullable=True,
        comment="原始文件名（含扩展名）",
    )
    size_bytes: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="文件大小（字节）",
    )
    content_sha256: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True,
        comment="文件 SHA256 hex（去重 key）",
    )
    mime_type: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True,
        comment="上传时 mime 嗅探值",
    )
    chapter_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
        comment="已写入 chapter 数（Milvus 镜像计数）",
    )
    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, default=VISIBILITY_PRIVATE,
        server_default=VISIBILITY_PRIVATE,
        comment="public=同企业可见；private=仅 owner 可见",
    )
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="所有者 user_id",
    )
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True,
        comment="上传者 user_id",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_bj_naive, server_default=func.now(),
        onupdate=now_bj_naive,
    )
