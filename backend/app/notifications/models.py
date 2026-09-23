"""Notification ORM（单表，notifications）。

设计要点：
- 主查询路径：(enterprise_id, user_id, status, created_at) 索引覆盖用户列表分页
- GC 路径：(severity, created_at) 独立索引，避免干扰主索引
- 软删除：status='archived' 而非物理 DELETE，30d 后再 purge
- 审计：created_at / pushed_at / read_at / archived_at 全生命周期
- 弹出记录：displayed_at（NULL=未弹过）——前端 toast 弹出判定真相源，
  修复「刷新/重登录后一次性弹出全部历史」bug
- 扩展字段：payload_json（JSON 文本）支持未来加字段不破坏 schema
- trace_id：关联业务调用链（mineru ingest task_id 等）

时区约定：所有 DateTime 列存北京墙上时间 naive（项目 v3.0 约定）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import now_bj_naive
from app.db.mysql.base import Base


class Notification(Base):
    """通知消息（按用户维度存储，多租户隔离）。

    生命周期：unread → read → archived → (30d 后物理删除)
    """

    __tablename__ = "notifications"
    __table_args__ = (
        # 业务字段枚举校验
        CheckConstraint(
            "severity IN ('info','success','warning','error','critical')",
            name="ck_notif_severity",
        ),
        CheckConstraint(
            "category IN ('auth','workspace','chat','document','system','ops')",
            name="ck_notif_category",
        ),
        CheckConstraint(
            "status IN ('unread','read','archived')",
            name="ck_notif_status",
        ),
        CheckConstraint("enterprise_id > 0", name="ck_notif_eid_positive"),
        CheckConstraint("user_id > 0", name="ck_notif_uid_positive"),
        # 主查询路径：用户列表（新→旧），覆盖 95% 查询
        # 包含 status 让"未读"筛选也走该索引
        Index(
            "ix_notif_user_status_created",
            "enterprise_id", "user_id", "status", "created_at",
        ),
        # GC 查询路径：按 created_at + severity 扫描归档候选
        Index(
            "ix_notif_severity_created",
            "severity", "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="接收者 user_id")

    # 业务分类
    category: Mapped[str] = mapped_column(
        String(32), nullable=False,
        comment="auth / workspace / chat / document / system / ops",
    )
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="info/success/warning/error/critical",
    )
    code: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="业务码，如 document.upload.success",
    )

    # 内容（前端渲染用，纯文本，避免 XSS）
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 关联资源（用于点跳转）
    related_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    related_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # 状态机
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unread", comment="unread/read/archived",
    )
    # 弹出记录：首次 toast 弹出时间（前端上报）；NULL=未弹过。
    # NORMAL 弹过即永不重弹；SEVERE（warning/error/critical）弹过但未人工关闭
    # （status 仍 unread）时，下次登录 catch-up 重新弹出
    displayed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="首次 toast 弹出时间；NULL=未弹过",
    )

    # 审计时间戳（全部北京墙上时间 naive，对齐 memory/feedback_timezone_local.md）
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_bj_naive, nullable=False,
    )
    pushed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="Redis pubsub 发布成功时间",
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="软删除时间，GC 用",
    )

    # 诊断 + 扩展
    trace_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="关联业务调用链（如 task_id）",
    )
    payload_json: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="扩展字段 JSON，向前兼容",
    )
