"""多租户 RBAC ORM 模型。

12 张表：
- auth_users              全局账号（类似阿里云/腾讯云账号）
- auth_enterprises        租户
- auth_enterprise_members 用户 × 企业（join table，记录在该企业的状态）
- auth_roles              角色（per-enterprise，含 is_builtin 的 owner/admin/member）
- auth_permissions        全局权限字典（scope = resource:action）
- auth_role_permissions   角色 × 权限（M2M）
- auth_user_roles         用户 × 角色（通过 role.enterprise_id 间接隔离租户）
- auth_refresh_tokens     JWT refresh token 持久化（jti + token_hash + revoked）
- auth_password_reset_tokens   忘密码重置 token
- auth_email_verification_tokens 邮箱验证 token
- auth_invitations        企业邀请（code + 状态）
- auth_audit_logs         审计日志（user × enterprise × action）

约定：
- 主键统一 BIGINT 自增
- 所有表带 created_at / updated_at / deleted_at（软删除）
- 时间戳在应用层用 datetime.now(timezone.utc)，DB 端 server_default=now() 兜底
- ORM 类名前缀 Auth*，表名前缀 auth_，索引/约束名前缀 auth_*
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.mysql.base import Base


# ============ auth_users ============
class AuthUser(Base):
    __tablename__ = "auth_users"
    __table_args__ = (
        UniqueConstraint("username", name="uq_auth_users_username"),
        UniqueConstraint("email", name="uq_auth_users_email"),
        UniqueConstraint("phone", name="uq_auth_users_phone"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str] = mapped_column(String(128), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(20))
    pwd_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(String(64))
    avatar_url: Mapped[Optional[str]] = mapped_column(String(512))
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    phone_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")  # active / disabled
    # 用户偏好（主题、通知设置等）；本期存 theme 子键
    preferences: Mapped[Optional[dict[str, Any]]] = mapped_column("preferences", JSON, nullable=True)
    # 侧边栏折叠菜单配置；NULL=用前端预设
    sidebar_config: Mapped[Optional[dict[str, Any]]] = mapped_column("sidebar_config", JSON, nullable=True)
    # token 用量已迁至 token_usages 表（app/agent/llm/token_usage/models.py）
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    memberships: Mapped[list[AuthEnterpriseMember]] = relationship(
        back_populates="user",
        foreign_keys="AuthEnterpriseMember.user_id",
        cascade="all, delete-orphan",
    )


# ============ auth_enterprises ============
class AuthEnterprise(Base):
    __tablename__ = "auth_enterprises"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_auth_enterprises_slug"),
        Index("ix_auth_enterprises_owner", "owner_user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("auth_users.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")  # active / frozen
    created_by: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("auth_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    members: Mapped[list[AuthEnterpriseMember]] = relationship(back_populates="enterprise")
    roles: Mapped[list[AuthRole]] = relationship(back_populates="enterprise")


# ============ auth_enterprise_members ============
class AuthEnterpriseMember(Base):
    """用户在某企业的成员关系。

    user_roles 通过 role.enterprise_id 间接隔离租户；本表只承载成员状态/邀请。
    """
    __tablename__ = "auth_enterprise_members"
    __table_args__ = (
        UniqueConstraint("user_id", "enterprise_id", name="uq_auth_em_user_enterprise"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_enterprises.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")  # active / invited / left
    invited_by: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("auth_users.id"))
    joined_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    user: Mapped[AuthUser] = relationship(back_populates="memberships", foreign_keys=[user_id])
    enterprise: Mapped[AuthEnterprise] = relationship(back_populates="members")


# ============ auth_roles ============
class AuthRole(Base):
    """角色：per-enterprise。

    is_builtin=True 的 owner / admin / member 在企业创建时自动生成，禁止删除/改名/改 scopes。
    """
    __tablename__ = "auth_roles"
    __table_args__ = (
        UniqueConstraint("enterprise_id", "name", name="uq_auth_roles_enterprise_name"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_enterprises.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255))
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("auth_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    enterprise: Mapped[AuthEnterprise] = relationship(back_populates="roles")
    permissions: Mapped[list[AuthRolePermission]] = relationship(
        back_populates="role", cascade="all, delete-orphan"
    )


# ============ auth_permissions ============
class AuthPermission(Base):
    """全局权限字典表。

    scope 字符串格式 `resource:action`，全局共享（不绑定 enterprise）。
    首次启动 service.upsert_permissions 从 app.auth.permissions.PERMISSIONS upsert。
    """
    __tablename__ = "auth_permissions"
    __table_args__ = (
        UniqueConstraint("scope", name="uq_auth_permissions_scope"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    resource: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


# ============ auth_role_permissions ============
class AuthRolePermission(Base):
    """角色 × 权限（M2M）。"""
    __tablename__ = "auth_role_permissions"

    role_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_roles.id"), primary_key=True
    )
    permission_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_permissions.id"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    role: Mapped[AuthRole] = relationship(back_populates="permissions")
    permission: Mapped[AuthPermission] = relationship()


# ============ auth_user_roles ============
class AuthUserRole(Base):
    """用户在某企业内的角色授权。

    通过 role.enterprise_id 间接隔离租户：同一 user_id 在不同企业可有不同 role_id。
    """
    __tablename__ = "auth_user_roles"
    __table_args__ = (
        UniqueConstraint("user_id", "role_id", name="uq_auth_ur_user_role"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_roles.id"), nullable=False)
    granted_by: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("auth_users.id"))
    granted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


# ============ auth_refresh_tokens ============
class AuthRefreshToken(Base):
    """Refresh token 持久化记录。

    - jti：JWT ID，唯一
    - token_hash：SHA256(token 原值)，防止原值泄漏（DB 落盘的是哈希）
    - revoked_at：撤销时间戳；非空表示已撤销（黑名单）
    - expires_at：过期时间
    """
    __tablename__ = "auth_refresh_tokens"
    __table_args__ = (
        Index("ix_auth_rt_user", "user_id"),
        Index("ix_auth_rt_jti", "jti"),
        Index("ix_auth_rt_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    jti: Mapped[str] = mapped_column(String(36), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_enterprises.id"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    device_info: Mapped[Optional[str]] = mapped_column(String(255))
    created_ip: Mapped[Optional[str]] = mapped_column(String(45))
    created_ua: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


# ============ auth_password_reset_tokens ============
class AuthPasswordResetToken(Base):
    """忘密码重置 token（短期，15min 过期；stub 邮件：生成后 log 出来）。"""
    __tablename__ = "auth_password_reset_tokens"
    __table_args__ = (
        Index("ix_auth_prt_user", "user_id"),
        Index("ix_auth_prt_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA256(token)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_ip: Mapped[Optional[str]] = mapped_column(String(45))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


# ============ auth_email_verification_tokens ============
class AuthEmailVerificationToken(Base):
    """邮箱验证 token（24h 过期；stub 邮件：生成后 log 出来）。"""
    __tablename__ = "auth_email_verification_tokens"
    __table_args__ = (
        Index("ix_auth_evt_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA256(token)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


# ============ auth_invitations ============
class AuthInvitation(Base):
    """企业邀请记录。

    code：UUID4，作为接受邀请的 URL path 参数。
    status：pending / accepted / revoked / expired。
    """
    __tablename__ = "auth_invitations"
    __table_args__ = (
        UniqueConstraint("code", name="uq_auth_inv_code"),
        Index("ix_auth_inv_enterprise", "enterprise_id"),
        Index("ix_auth_inv_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    enterprise_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("auth_enterprises.id"), nullable=False
    )
    invited_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("auth_users.id"))
    invited_identifier: Mapped[str] = mapped_column(String(128), nullable=False)  # email / username
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_roles.id"), nullable=False)
    code: Mapped[str] = mapped_column(String(36), nullable=False)  # uuid4
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    message: Mapped[Optional[str]] = mapped_column(String(512))
    invited_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("auth_users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


# ============ auth_audit_logs ============
class AuthAuditLog(Base):
    """审计日志：用户 × 企业 × action。

    用于安全合规、操作回溯、用户行为分析。
    通过 service.audit() 在关键写操作内嵌写入。
    """
    __tablename__ = "auth_audit_logs"
    __table_args__ = (
        Index("ix_auth_audit_enterprise_created", "enterprise_id", "created_at"),
        Index("ix_auth_audit_user", "user_id"),
        Index("ix_auth_audit_action", "action"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Optional[int]] = mapped_column(BigInteger)  # NULL=匿名操作（如失败登录）
    enterprise_id: Mapped[Optional[int]] = mapped_column(BigInteger)  # NULL=跨企业操作
    action: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. "user.login"
    target_type: Mapped[Optional[str]] = mapped_column(String(32))  # e.g. "role"
    target_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    metadata_: Mapped[Optional[dict[str, Any]]] = mapped_column("metadata", JSON)
    created_ip: Mapped[Optional[str]] = mapped_column(String(45))
    created_ua: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


__all__ = [
    "AuthUser",
    "AuthEnterprise",
    "AuthEnterpriseMember",
    "AuthRole",
    "AuthPermission",
    "AuthRolePermission",
    "AuthUserRole",
    "AuthRefreshToken",
    "AuthPasswordResetToken",
    "AuthEmailVerificationToken",
    "AuthInvitation",
    "AuthAuditLog",
]
