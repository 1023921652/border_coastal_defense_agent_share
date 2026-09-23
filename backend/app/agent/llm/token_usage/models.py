"""token 用量明细表 ORM（token_usages）。

一行 = 一个 (租户, 用户, 日期, 模型) 的当日用量；写入方只走
repository.aflush_user_usage 的 INSERT ... ON DUPLICATE KEY UPDATE
原子累加（多 pod 无需行锁，天然幂等合并）。

设计要点：
- enterprise_id 打头的复合唯一键：对齐 defense 表惯例；个人查询
  (eid+uid+date) 完全命中 UK 前缀；企业级时间窗走 ix_token_usages_eid_date
- 计数列用 **SIGNED** BIGINT：ODKU 累加表达式「inserted.col + 表.col」
  两 UNSIGNED 相加 MySQL 直接报溢出错误（即使结果未溢界）
- user_id 软引用 auth_users.id，不加 FK（跨模块硬 FK 造成迁移耦合）；
  硬删用户的残留行由 flush loop 内嵌的孤儿 GC 清理（软删用户保留历史）
- stat_date 为北京墙上时间归日（now_bj_naive().date()），与全项目时区约定一致
- 日明细永久保留：年粒度统计依赖全量历史；量级 = 用户数×模型数×365 行/年
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    String,
    UniqueConstraint,
    func,
)

from sqlalchemy.orm import Mapped, mapped_column

from app.db.mysql.base import Base


class TokenUsage(Base):
    __tablename__ = "token_usages"
    __table_args__ = (
        # UPSERT 累加 key：同 (租户, 用户, 日期, 模型) 只有一行
        UniqueConstraint(
            "enterprise_id", "user_id", "stat_date", "model_name",
            name="uq_token_usages_eid_uid_date_model",
        ),
        # 企业级时间窗序列扫描（GET /enterprises/{eid}/token-usage）
        Index("ix_token_usages_eid_date", "enterprise_id", "stat_date"),
        CheckConstraint("enterprise_id > 0", name="ck_token_usages_eid_positive"),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND total_tokens >= 0 "
            "AND requests >= 0",
            name="ck_token_usages_tokens_nonneg",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="租户隔离")
    user_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="软引用 auth_users.id，无 FK",
    )
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, comment="北京墙上时间归日")
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    input_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0",
    )
    output_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0",
    )
    total_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0",
    )
    requests: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0",
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="该行最后使用时间（模型/用户全局最近 = MAX）",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False,
    )
