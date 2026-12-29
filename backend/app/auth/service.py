"""RBAC 业务逻辑层。

所有写操作走 `async with session.begin():`；多步操作用事务保证原子。
关键流程：
- create_enterprise：企业创建 → 自动产出 owner/admin/member 角色 → 把创建者设为 owner
- update_member_role / remove_member：含 owner 唯一性校验（每企业至少一名 owner）
- refresh：token 旋转，撤销旧 jti 后签发新对
- audit：在关键写操作内嵌审计日志写入
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, delete, false as sql_false, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.models import (
    AuthAuditLog,
    AuthEmailVerificationToken,
    AuthEnterprise,
    AuthEnterpriseMember,
    AuthInvitation,
    AuthPasswordResetToken,
    AuthPermission,
    AuthRefreshToken,
    AuthRole,
    AuthRolePermission,
    AuthUser,
    AuthUserRole,
)
from app.auth.permissions import PERMISSIONS, ROLE_TEMPLATES, BUILTIN_ROLE_NAMES
from app.auth.schemas import DEFAULT_SIDEBAR_CONFIG, SidebarConfig
from app.auth.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_random_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.core.config import settings

logger = logging.getLogger(__name__)


# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive  # noqa: E402,F811
# ============ 异常类型（api 层转 HTTPException）============
class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, extra: dict | None = None):
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra or {}


class ReplayDetected(AuthError):
    """重放检测：携带 user_id，API 层据此在独立事务中撤销该用户所有 token。

    必须独立事务：replay 触发时主事务（refresh 旋转）会回滚，
    若不拆分，"撤销全部" 的 UPDATE 会被回滚失效。
    """

    def __init__(self, user_id: int):
        super().__init__(
            code="token_replayed",
            message="refresh token replay detected; all tokens revoked",
            status=401,
            extra={"user_id": user_id},
        )
        self.user_id = user_id


# ============ Permissions 字典 bootstrap ============
async def upsert_permissions(session: AsyncSession) -> None:
    """从 PERMISSIONS 字典 upsert 到 permissions 表。

    幂等：已存在的 scope 跳过。
    """
    existing = (
        await session.execute(select(AuthPermission.scope))
    ).scalars().all()
    existing_set = set(existing)
    for scope, (resource, action) in PERMISSIONS.items():
        if scope in existing_set:
            continue
        session.add(
            AuthPermission(scope=scope, resource=resource, action=action, description=scope)
        )


async def _get_permission_ids(session: AsyncSession, scopes: set[str]) -> dict[str, int]:
    rows = (
        await session.execute(
            select(AuthPermission.id, AuthPermission.scope).where(AuthPermission.scope.in_(scopes))
        )
    ).all()
    return {scope: pid for pid, scope in rows}


# ============ 注册 ============
async def register(
    session: AsyncSession,
    *,
    username: str,
    email: str,
    password: str,
    phone: Optional[str] = None,
) -> AuthUser:
    # 唯一性预检（DB uq 兜底，但提前报 409 更友好）
    phone_cond = (AuthUser.phone == phone) if phone else sql_false()
    conflict = (
        await session.execute(
            select(AuthUser).where(
                (AuthUser.username == username) | (AuthUser.email == email) | phone_cond
            )
        )
    ).scalar_one_or_none()
    if conflict:
        if conflict.username == username:
            raise AuthError("username_taken", "username already exists", 409)
        if conflict.email == email:
            raise AuthError("email_taken", "email already exists", 409)
        raise AuthError("phone_taken", "phone already exists", 409)

    user = AuthUser(
        username=username,
        email=email,
        phone=phone,
        pwd_hash=hash_password(password),
        status="active",
    )
    session.add(user)
    await session.flush()
    #
    #   用户注册 → 生成随机 token → 写 DB（只存哈希）→ "发邮件"（当前是 log stub）
    #
    #   verify_email = 收件（用户点链接后校验）
    #
    #   用户提交 token → 哈希后查 DB → 命中且未过期 → 标记 AuthUser.email_verified_at = now
    #
    await _issue_email_verification(session, user=user)
    return user


async def _issue_email_verification(session: AsyncSession, *, user: AuthUser) -> str:
    """为指定用户生成邮箱验证 token（写表 + log）。返回 token 原值。"""
    raw = generate_random_token()
    expires_at = _utcnow_naive() + timedelta(hours=settings.email_verification_token_ttl_hours)
    session.add(
        AuthEmailVerificationToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=expires_at,
        )
    )
    logger.info(
        "stub email: send verification token user_id=%s email=%s token=%s",
        user.id, user.email, raw,
    )
    return raw


# ============ 登录 ============
async def _find_user_by_identifier(session: AsyncSession, identifier: str) -> Optional[AuthUser]:
    return (
        await session.execute(
            select(AuthUser).where(
                (AuthUser.username == identifier)
                | (AuthUser.email == identifier)
                | (AuthUser.phone == identifier)
            )
        )
    ).scalar_one_or_none()


async def verify_login_user(
    session: AsyncSession, *, identifier: str, password: str
) -> AuthUser:
    """密码身份核验（login / login_enterprise / 自助注册企业 共用语义）：
    用户存在 + 密码正确 + 状态正常 +（可选）邮箱已验证。"""
    user = await _find_user_by_identifier(session, identifier)
    if not user or not verify_password(password, user.pwd_hash):
        raise AuthError("invalid_credentials", "invalid username or password", 401)
    if user.status != "active":
        raise AuthError("user_disabled", "user is disabled", 403)
    # 此处如何开启email_verification_required，需要验证邮箱
    if settings.email_verification_required and user.email_verified_at is None:
        raise AuthError("email_not_verified", "email verification required", 403)
    return user


async def login(
    session: AsyncSession, *, identifier: str, password: str
) -> tuple[AuthUser, list[tuple[AuthEnterprise, Optional[str]]]]:
    """返回用户 + 该用户加入的所有企业（含每个企业的首个角色名）。"""
    user = await verify_login_user(session, identifier=identifier, password=password)

    rows = (
        await session.execute(
            select(AuthEnterprise, AuthRole.name)
            .join(AuthEnterpriseMember, AuthEnterpriseMember.enterprise_id == AuthEnterprise.id)
            .outerjoin(AuthUserRole, AuthUserRole.user_id == AuthEnterpriseMember.user_id)
            .outerjoin(AuthRole, and_(AuthRole.id == AuthUserRole.role_id, AuthRole.enterprise_id == AuthEnterprise.id))
            .where(AuthEnterpriseMember.user_id == user.id, AuthEnterpriseMember.status == "active")
            .order_by(AuthEnterprise.id)
        )
    ).all()
    # 同一企业可能出现多行（多角色 + 跨企业 user_roles join 出的 NULL 行），
    # 聚合取首个非空角色名：其它企业的角色行 join 本企业后 role 为 NULL，
    # 若先出现会把该企业角色误记为 None
    by_eid: dict[int, tuple[AuthEnterprise, Optional[str]]] = {}
    for ent, role_name in rows:
        prev = by_eid.get(ent.id)
        if prev is None or (prev[1] is None and role_name is not None):
            by_eid[ent.id] = (ent, role_name)
    return user, list(by_eid.values())


async def collect_user_roles_scopes(
    session: AsyncSession, *, user_id: int, enterprise_id: int
) -> tuple[list[AuthRole], list[str]]:
    """聚合用户在某企业的所有角色 + 展开后的 scope 集合。"""
    rows = (
        await session.execute(
            select(AuthRole, AuthPermission.scope)
            .join(AuthUserRole, AuthUserRole.role_id == AuthRole.id)
            .join(AuthRolePermission, AuthRolePermission.role_id == AuthRole.id, isouter=True)
            .join(AuthPermission, AuthPermission.id == AuthRolePermission.permission_id, isouter=True)
            .where(AuthUserRole.user_id == user_id, AuthRole.enterprise_id == enterprise_id)
            .order_by(AuthRole.id)
        )
    ).all()
    roles_by_id: dict[int, AuthRole] = {}
    scopes: set[str] = set()
    for role, scope in rows:
        roles_by_id.setdefault(role.id, role)
        if scope:
            scopes.add(scope)
    return list(roles_by_id.values()), sorted(scopes)


async def login_enterprise(
    session: AsyncSession,
    *,
    enterprise_id: int,
    identifier: str,
    password: str,
    device_info: Optional[str] = None,
    created_ip: Optional[str] = None,
    created_ua: Optional[str] = None,
) -> tuple[AuthUser, AuthEnterprise, str, str]:
    """企业登录：返回 (user, enterprise, access_token, refresh_token)。

    校验：用户存在 + 密码正确 + 用户是该企业成员 + 企业状态正常。
    """
    user = await verify_login_user(session, identifier=identifier, password=password)

    ent = (
        await session.execute(
            select(AuthEnterprise).where(AuthEnterprise.id == enterprise_id)
        )
    ).scalar_one_or_none()
    if not ent or ent.deleted_at is not None:
        raise AuthError("enterprise_not_found", "enterprise not found", 404)
    if ent.status != "active":
        raise AuthError("enterprise_frozen", "enterprise is frozen", 403)

    membership = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user.id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not membership:
        raise AuthError("not_member", "user is not a member of this enterprise", 403)

    roles, scopes = await collect_user_roles_scopes(
        session, user_id=user.id, enterprise_id=enterprise_id
    )
    # 企业切换：撤销该用户在其它企业的所有未撤销 refresh token（防切换泄漏）
    await session.execute(
        update(AuthRefreshToken)
        .where(
            AuthRefreshToken.user_id == user.id,
            AuthRefreshToken.enterprise_id != enterprise_id,
            AuthRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=_utcnow_naive())
    )
    return await _issue_tokens(
        session,
        user=user,
        enterprise=ent,
        roles=roles,
        scopes=scopes,
        device_info=device_info,
        created_ip=created_ip,
        created_ua=created_ua,
    )


async def _issue_tokens(
    session: AsyncSession,
    *,
    user: AuthUser,
    enterprise: AuthEnterprise,
    roles: list[AuthRole],
    scopes: list[str],
    device_info: Optional[str] = None,
    created_ip: Optional[str] = None,
    created_ua: Optional[str] = None,
) -> tuple[AuthUser, AuthEnterprise, str, str]:
    """统一签发 access + refresh token 并落盘 refresh 记录。"""
    role_names = [r.name for r in roles]
    access_token, _, _ = create_access_token(
        sub=user.id, tenant_id=enterprise.id, roles=role_names, scopes=scopes
    )
    refresh_token, jti, expires_at = create_refresh_token(
        sub=user.id, tenant_id=enterprise.id
    )
    session.add(
        AuthRefreshToken(
            jti=jti,
            token_hash=hash_token(refresh_token),
            user_id=user.id,
            enterprise_id=enterprise.id,
            expires_at=expires_at,
            device_info=device_info,
            created_ip=created_ip,
            created_ua=created_ua,
        )
    )
    await session.execute(
        update(AuthUser).where(AuthUser.id == user.id).values(last_login_at=_utcnow_naive())
    )
    return user, enterprise, access_token, refresh_token


async def bootstrap(
    session: AsyncSession,
    *,
    username: str,
    email: str,
    password: str,
    phone: Optional[str],
    enterprise_name: str,
    enterprise_slug: str,
    device_info: Optional[str] = None,
    created_ip: Optional[str] = None,
    created_ua: Optional[str] = None,
) -> tuple[AuthUser, AuthEnterprise, str, str]:
    """一步到位：注册全局账号 + 创建企业（自动 owner 角色 + 把创建者设为 owner）+ 签发 token。

    全流程在同一个事务内（由 api 层 `async with session.begin()` 包裹），任一步失败回滚。
    用于首次部署 / Swagger 演示，避免 register→create_enterprise→login_enterprise 三步链路的鸡生蛋问题。
    """
    user = await register(
        session,
        username=username,
        email=email,
        password=password,
        phone=phone,
    )
    ent = await create_enterprise(
        session,
        creator_user_id=user.id,
        name=enterprise_name,
        slug=enterprise_slug,
    )
    await session.flush()  # autoflush=False，确保 user_roles / role_permissions 落盘后再查
    roles, scopes = await collect_user_roles_scopes(
        session, user_id=user.id, enterprise_id=ent.id
    )
    return await _issue_tokens(
        session,
        user=user,
        enterprise=ent,
        roles=roles,
        scopes=scopes,
        device_info=device_info,
        created_ip=created_ip,
        created_ua=created_ua,
    )


# ============ Token 旋转 ============
async def refresh_tokens(
    session: AsyncSession, *, refresh_token: str
) -> tuple[AuthUser, AuthEnterprise, str, str]:
    """refresh token 旋转：撤销旧 jti + 签发新对。"""
    try:
        payload = decode_token(refresh_token)
    except Exception as e:
        raise AuthError("invalid_token", f"invalid refresh token: {e}", 401)

    if payload.get("type") != "refresh":
        raise AuthError("wrong_token_type", "not a refresh token", 401)

    jti = payload.get("jti")
    user_id = int(payload.get("sub"))
    tenant_id = int(payload.get("tenant_id"))
    token_hash = hash_token(refresh_token)

    rec = (
        await session.execute(
            select(AuthRefreshToken).where(AuthRefreshToken.jti == jti)
        )
    ).scalar_one_or_none()
    if not rec or rec.token_hash != token_hash:
        raise AuthError("token_not_found", "refresh token not recognized", 401)
    if rec.revoked_at is not None:
        # 重放：可能是泄漏，撤销整个用户的所有 token
        # 注意：撤销操作不能在当前事务里做——主事务因 raise 会回滚，撤销会被撤销
        # 因此抛 ReplayDetected，由 API 层在独立事务里调 revoke_all_user_tokens
        raise ReplayDetected(user_id=user_id)
    if rec.expires_at < _utcnow_naive():
        raise AuthError("token_expired", "refresh token expired", 401)

    # user 级强制登出锁：改密码 / 重置密码 / replay 后，旧 refresh 也立即失效
    # 否则攻击者可用旧 refresh 在 ≤30min 内继续轮换出新 access_token
    from app.auth.user_blocklist import get_user_revoke_timestamp
    revoke_ts = await get_user_revoke_timestamp(user_id)
    if revoke_ts and int(payload.get("iat", 0)) < revoke_ts:
        raise AuthError("token_revoked", "user tokens have been revoked", 401)

    # 撤销旧 + 签发新
    rec.revoked_at = _utcnow_naive()

    user = await session.get(AuthUser, user_id)
    if not user or user.status != "active":
        raise AuthError("user_unavailable", "user no longer active", 401)

    ent = await session.get(AuthEnterprise, tenant_id)
    if not ent or ent.deleted_at is not None or ent.status != "active":
        raise AuthError("enterprise_unavailable", "enterprise no longer active", 401)

    roles, scopes = await collect_user_roles_scopes(
        session, user_id=user_id, enterprise_id=tenant_id
    )
    access_token, _, _ = create_access_token(
        sub=user_id, tenant_id=tenant_id, roles=[r.name for r in roles], scopes=scopes
    )
    new_refresh, new_jti, expires_at = create_refresh_token(
        sub=user_id, tenant_id=tenant_id
    )
    session.add(
        AuthRefreshToken(
            jti=new_jti,
            token_hash=hash_token(new_refresh),
            user_id=user_id,
            enterprise_id=tenant_id,
            expires_at=expires_at,
        )
    )
    return user, ent, access_token, new_refresh


async def revoke_all_user_tokens(session: AsyncSession, *, user_id: int) -> int:
    """撤销指定用户的所有未撤销 refresh token。返回受影响行数。

    用于 replay 检测后强制下线所有会话。
    必须由调用方在独立事务里执行——不能与抛异常的事务混用。

    同时写 Redis 用户级锁（`auth:user_revoke:{user_id}`），让该用户所有
    已签发的 access_token 立即失效——否则要等 access_token 自然过期（≤30min）。
    """
    result = await session.execute(
        update(AuthRefreshToken)
        .where(AuthRefreshToken.user_id == user_id, AuthRefreshToken.revoked_at.is_(None))
        .values(revoked_at=_utcnow_naive())
    )
    # user 级 Redis 锁：iat < revoke_ts 的 access_token 立即失效
    from app.auth.user_blocklist import mark_user_tokens_revoked
    await mark_user_tokens_revoked(user_id)
    return result.rowcount or 0


async def logout(session: AsyncSession, *, refresh_token: Optional[str]) -> None:
    """撤销 refresh token（如有）。"""
    if not refresh_token:
        return
    try:
        payload = decode_token(refresh_token)
    except Exception:
        return
    if payload.get("type") != "refresh":
        return
    jti = payload.get("jti")
    await session.execute(
        update(AuthRefreshToken)
        .where(AuthRefreshToken.jti == jti, AuthRefreshToken.revoked_at.is_(None))
        .values(revoked_at=_utcnow_naive())
    )


# ============ 创建企业（原子流程）============
async def create_enterprise(
    session: AsyncSession, *, creator_user_id: int, name: str, slug: str
) -> AuthEnterprise:
    """7 步原子流程：
    1. upsert permissions 字典
    2. INSERT enterprises（owner_user_id 暂空）
    3. INSERT roles（owner / admin / member，is_builtin=True）
    4. INSERT role_permissions（按 ROLE_TEMPLATES）
    5. INSERT enterprise_members（creator，status=active）
    6. INSERT user_roles（creator → owner）
    7. UPDATE enterprises.owner_user_id
    """
    # slug 唯一性预检
    exist = (
        await session.execute(select(AuthEnterprise).where(AuthEnterprise.slug == slug))
    ).scalar_one_or_none()
    if exist:
        raise AuthError("slug_taken", "slug already exists", 409)

    await upsert_permissions(session)

    ent = AuthEnterprise(name=name, slug=slug, owner_user_id=None, created_by=creator_user_id)
    session.add(ent)
    await session.flush()  # 拿到 ent.id

    perm_id_map = await _get_permission_ids(
        session, set().union(*[set(s) for s in ROLE_TEMPLATES.values()])
    )

    role_by_name: dict[str, AuthRole] = {}
    for role_name, scopes in ROLE_TEMPLATES.items():
        role = AuthRole(
            enterprise_id=ent.id,
            name=role_name,
            description=f"built-in {role_name} role",
            is_builtin=True,
            created_by=creator_user_id,
        )
        session.add(role)
        await session.flush()
        role_by_name[role_name] = role
        for scope in scopes:
            pid = perm_id_map.get(scope)
            if pid is not None:
                session.add(AuthRolePermission(role_id=role.id, permission_id=pid))

    # creator 加入企业
    membership = AuthEnterpriseMember(
        user_id=creator_user_id,
        enterprise_id=ent.id,
        status="active",
        invited_by=creator_user_id,
    )
    session.add(membership)

    # creator 关联 owner 角色
    owner_role = role_by_name["owner"]
    session.add(
        AuthUserRole(
            user_id=creator_user_id,
            role_id=owner_role.id,
            granted_by=creator_user_id,
        )
    )

    # 回填 owner_user_id
    ent.owner_user_id = creator_user_id
    return ent


# ============ 成员管理 ============
async def list_members(session: AsyncSession, *, enterprise_id: int) -> list[tuple[AuthEnterpriseMember, AuthUser, Optional[str]]]:
    rows = (
        await session.execute(
            select(AuthEnterpriseMember, AuthUser, AuthRole.name)
            .join(AuthUser, AuthUser.id == AuthEnterpriseMember.user_id)
            .outerjoin(AuthUserRole, AuthUserRole.user_id == AuthEnterpriseMember.user_id)
            .outerjoin(
                AuthRole,
                and_(AuthRole.id == AuthUserRole.role_id, AuthRole.enterprise_id == enterprise_id),
            )
            .where(AuthEnterpriseMember.enterprise_id == enterprise_id)
            .order_by(AuthEnterpriseMember.joined_at)
        )
    ).all()
    # 同一 user 可能因多角色出现多行，仅保留首个（角色名）
    seen: set[int] = set()
    out = []
    for em, u, role_name in rows:
        if em.user_id in seen:
            continue
        seen.add(em.user_id)
        out.append((em, u, role_name))
    return out


async def _find_role_by_name(
    session: AsyncSession, *, enterprise_id: int, role_name: str
) -> AuthRole:
    role = (
        await session.execute(
            select(AuthRole).where(
                AuthRole.enterprise_id == enterprise_id, AuthRole.name == role_name
            )
        )
    ).scalar_one_or_none()
    if not role:
        raise AuthError("role_not_found", f"role '{role_name}' not found", 404)
    return role


async def _find_user_by_identifier_eager(
    session: AsyncSession, identifier: str
) -> AuthUser:
    user = await _find_user_by_identifier(session, identifier)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    return user


async def invite(
    session: AsyncSession,
    *,
    enterprise_id: int,
    identifier: str,
    role_name: str,
    invited_by: int,
) -> tuple[AuthEnterpriseMember, AuthUser, AuthRole]:
    user = await _find_user_by_identifier_eager(session, identifier)
    role = await _find_role_by_name(
        session, enterprise_id=enterprise_id, role_name=role_name
    )

    existing = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user.id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
            )
        )
    ).scalar_one_or_none()
    if existing:
        if existing.status == "active":
            raise AuthError("already_member", "user is already a member", 409)
        # 之前离开过，重新激活
        existing.status = "active"
        em = existing
    else:
        em = AuthEnterpriseMember(
            user_id=user.id,
            enterprise_id=enterprise_id,
            status="active",
            invited_by=invited_by,
        )
        session.add(em)
        await session.flush()
        await session.refresh(em)  # 拉回 server_default 的 joined_at

    # 删除该用户在此企业的旧角色授权，绑定新角色
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user.id,
            AuthUserRole.role_id.in_(
                select(AuthRole.id).where(AuthRole.enterprise_id == enterprise_id)
            ),
        )
    )
    await session.flush()
    session.add(AuthUserRole(user_id=user.id, role_id=role.id, granted_by=invited_by))
    return em, user, role


async def count_active_owners(
    session: AsyncSession, *, enterprise_id: int
) -> int:
    """统计该企业当前 active 的 owner 数。"""
    cnt = (
        await session.execute(
            select(func.count(AuthUserRole.id))
            .join(AuthRole, AuthRole.id == AuthUserRole.role_id)
            .join(AuthEnterpriseMember, and_(
                AuthEnterpriseMember.user_id == AuthUserRole.user_id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            ))
            .where(AuthRole.enterprise_id == enterprise_id, AuthRole.name == "owner")
        )
    ).scalar_one()
    return int(cnt or 0)


async def update_member_role(
    session: AsyncSession,
    *,
    enterprise_id: int,
    user_id: int,
    role_name: str,
    actor_id: int,
) -> tuple[AuthEnterpriseMember, AuthRole, AuthUser]:
    em = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user_id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not em:
        raise AuthError("member_not_found", "member not found", 404)

    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)

    role = await _find_role_by_name(
        session, enterprise_id=enterprise_id, role_name=role_name
    )

    # owner 唯一性校验：如果当前用户是 owner 且新角色不是 owner，且他是唯一 owner → 拒绝
    current_owner_role = (
        await session.execute(
            select(AuthUserRole).join(AuthRole, AuthRole.id == AuthUserRole.role_id).where(
                AuthUserRole.user_id == user_id,
                AuthRole.enterprise_id == enterprise_id,
                AuthRole.name == "owner",
            )
        )
    ).scalar_one_or_none()
    if current_owner_role and role.name != "owner":
        owner_count = await count_active_owners(session, enterprise_id=enterprise_id)
        if owner_count <= 1:
            raise AuthError(
                "last_owner",
                "cannot demote the last owner; assign another owner first",
                409,
            )

    # 删旧角色 + 加新
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user_id,
            AuthUserRole.role_id.in_(
                select(AuthRole.id).where(AuthRole.enterprise_id == enterprise_id)
            ),
        )
    )
    session.add(AuthUserRole(user_id=user_id, role_id=role.id, granted_by=actor_id))
    return em, role, user


async def remove_member(
    session: AsyncSession, *, enterprise_id: int, user_id: int, actor_id: int
) -> None:
    em = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user_id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not em:
        raise AuthError("member_not_found", "member not found", 404)

    # owner 唯一性
    is_owner = (
        await session.execute(
            select(AuthUserRole).join(AuthRole, AuthRole.id == AuthUserRole.role_id).where(
                AuthUserRole.user_id == user_id,
                AuthRole.enterprise_id == enterprise_id,
                AuthRole.name == "owner",
            )
        )
    ).scalar_one_or_none()
    if is_owner:
        owner_count = await count_active_owners(session, enterprise_id=enterprise_id)
        if owner_count <= 1:
            raise AuthError(
                "last_owner",
                "cannot remove the last owner; transfer ownership first",
                409,
            )

    em.status = "left"
    em.updated_at = _utcnow_naive()
    # 清理该用户在此企业的角色授权
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user_id,
            AuthUserRole.role_id.in_(
                select(AuthRole.id).where(AuthRole.enterprise_id == enterprise_id)
            ),
        )
    )


# ============ 角色管理 ============
async def list_roles(session: AsyncSession, *, enterprise_id: int) -> list[tuple[AuthRole, list[str]]]:
    """返回企业内所有角色 + 每个角色的 scope 列表。"""
    roles = (
        await session.execute(
            select(AuthRole)
            .options(selectinload(AuthRole.permissions).selectinload(AuthRolePermission.permission))
            .where(AuthRole.enterprise_id == enterprise_id)
            .order_by(AuthRole.id)
        )
    ).scalars().all()
    return [(r, [rp.permission.scope for rp in r.permissions]) for r in roles]


async def create_role(
    session: AsyncSession,
    *,
    enterprise_id: int,
    name: str,
    description: Optional[str],
    scopes: list[str],
    created_by: int,
) -> tuple[AuthRole, list[str]]:
    if name in BUILTIN_ROLE_NAMES:
        raise AuthError("reserved_role_name", f"'{name}' is reserved for builtin roles", 400)

    existing = (
        await session.execute(
            select(AuthRole).where(
                AuthRole.enterprise_id == enterprise_id, AuthRole.name == name
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise AuthError("role_taken", "role name already exists in this enterprise", 409)

    await upsert_permissions(session)
    role = AuthRole(
        enterprise_id=enterprise_id,
        name=name,
        description=description,
        is_builtin=False,
        created_by=created_by,
    )
    session.add(role)
    await session.flush()

    perm_ids = await _get_permission_ids(session, set(scopes))
    for scope, pid in perm_ids.items():
        session.add(AuthRolePermission(role_id=role.id, permission_id=pid))
    return role, sorted(perm_ids.keys())


async def update_role(
    session: AsyncSession,
    *,
    enterprise_id: int,
    role_id: int,
    description: Optional[str] = None,
    scopes: Optional[list[str]] = None,
) -> tuple[AuthRole, list[str]]:
    role = (
        await session.execute(
            select(AuthRole)
            .options(selectinload(AuthRole.permissions).selectinload(AuthRolePermission.permission))
            .where(AuthRole.enterprise_id == enterprise_id, AuthRole.id == role_id)
        )
    ).scalar_one_or_none()
    if not role:
        raise AuthError("role_not_found", "role not found", 404)
    if role.is_builtin:
        raise AuthError("builtin_role_locked", "builtin roles cannot be modified", 400)

    if description is not None:
        role.description = description

    final_scopes: Optional[list[str]] = None
    if scopes is not None:
        await upsert_permissions(session)
        # 删旧关联 + 加新
        await session.execute(
            AuthRolePermission.__table__.delete().where(AuthRolePermission.role_id == role.id)
        )
        await session.flush()
        perm_ids = await _get_permission_ids(session, set(scopes))
        for scope, pid in perm_ids.items():
            session.add(AuthRolePermission(role_id=role.id, permission_id=pid))
        final_scopes = sorted(perm_ids.keys())

    await session.flush()
    return role, final_scopes if final_scopes is not None else [rp.permission.scope for rp in role.permissions]


# ============ Permissions 字典查询 ============
async def list_permissions(session: AsyncSession) -> list[AuthPermission]:
    return list(
        (
            await session.execute(
                select(AuthPermission).order_by(AuthPermission.resource, AuthPermission.action)
            )
        ).scalars().all()
    )


# ============ Me ============
async def get_me(
    session: AsyncSession, *, user_id: int, tenant_id: int
) -> tuple[AuthUser, AuthEnterprise, list[AuthRole], list[str]]:
    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    ent = await session.get(AuthEnterprise, tenant_id)
    if not ent or ent.deleted_at is not None:
        raise AuthError("enterprise_not_found", "enterprise not found", 404)
    roles, scopes = await collect_user_roles_scopes(
        session, user_id=user_id, enterprise_id=tenant_id
    )
    return user, ent, roles, scopes


# ============ Profile ============
async def update_profile(
    session: AsyncSession,
    *,
    user_id: int,
    display_name: Optional[str] = None,
    avatar_url: Optional[str] = None,
    phone: Optional[str] = None,
) -> AuthUser:
    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    if display_name is not None:
        user.display_name = display_name
    if avatar_url is not None:
        user.avatar_url = avatar_url
    if phone is not None:
        if phone:
            conflict = (
                await session.execute(
                    select(AuthUser).where(AuthUser.phone == phone, AuthUser.id != user_id)
                )
            ).scalar_one_or_none()
            if conflict:
                raise AuthError("phone_taken", "phone already in use", 409)
        user.phone = phone
    return user


async def get_user_public(session: AsyncSession, *, user_id: int) -> AuthUser:
    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    return user


# ============ 密码生命周期 ============
async def forgot_password(
    session: AsyncSession,
    *,
    identifier: str,
    created_ip: Optional[str] = None,
) -> None:
    """生成 reset token（如果用户存在）。无用户时静默成功以防账户枚举。

    日志策略：HTTP 响应永远返 Ok（防枚举），但 service 层记录 identifier
    未命中，便于运维排查"为什么没收到重置邮件"的客诉。
    """
    user = await _find_user_by_identifier(session, identifier)
    if not user:
        logger.info(
            "password reset requested but identifier not found: %s", identifier
        )
        return
    raw = generate_random_token()
    expires_at = _utcnow_naive() + timedelta(minutes=settings.password_reset_token_ttl_minutes)
    session.add(
        AuthPasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=expires_at,
            created_ip=created_ip,
        )
    )
    logger.info(
        "stub email: send password reset token user_id=%s email=%s token=%s",
        user.id, user.email, raw,
    )


async def reset_password(
    session: AsyncSession,
    *,
    token: str,#是PasswordResetToken存的
    new_password: str,
) -> AuthUser:
    raw_hash = hash_token(token)
    rec = (
        await session.execute(
            select(AuthPasswordResetToken).where(AuthPasswordResetToken.token_hash == raw_hash)
        )
    ).scalar_one_or_none()
    if not rec or rec.used_at is not None or rec.revoked_at is not None:
        raise AuthError("invalid_token", "reset token invalid", 400)
    if rec.expires_at < _utcnow_naive():
        raise AuthError("token_expired", "reset token expired", 400)

    user = await session.get(AuthUser, rec.user_id)
    if not user or user.status != "active":
        raise AuthError("user_unavailable", "user no longer active", 401)

    user.pwd_hash = hash_password(new_password)
    rec.used_at = _utcnow_naive()
    # 撤销该用户所有 refresh token，强制重新登录
    await revoke_all_user_tokens(session, user_id=user.id)
    return user


async def change_password(
    session: AsyncSession,
    *,
    user_id: int,
    old_password: str,
    new_password: str,
) -> AuthUser:
    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    if not verify_password(old_password, user.pwd_hash):
        raise AuthError("invalid_credentials", "old password incorrect", 400)
    user.pwd_hash = hash_password(new_password)
    # 撤销所有 refresh token，强制重新登录
    await revoke_all_user_tokens(session, user_id=user.id)
    return user


# ============ 邮箱验证 ============
async def verify_email(session: AsyncSession, *, token: str) -> AuthUser:
    raw_hash = hash_token(token)
    rec = (
        await session.execute(
            select(AuthEmailVerificationToken).where(
                AuthEmailVerificationToken.token_hash == raw_hash
            )
        )
    ).scalar_one_or_none()
    if not rec or rec.used_at is not None:
        raise AuthError("invalid_token", "verification token invalid", 400)
    if rec.expires_at < _utcnow_naive():
        raise AuthError("token_expired", "verification token expired", 400)

    user = await session.get(AuthUser, rec.user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    user.email_verified_at = _utcnow_naive()
    rec.used_at = _utcnow_naive()
    return user


async def resend_email_verification(
    session: AsyncSession, *, user_id: int
) -> None:
    user = await session.get(AuthUser, user_id)
    if not user:
        raise AuthError("user_not_found", "user not found", 404)
    if user.email_verified_at is not None:
        raise AuthError("already_verified", "email already verified", 400)
    await _issue_email_verification(session, user=user)


# ============ 企业 CRUD ============
async def update_enterprise(
    session: AsyncSession,
    *,
    enterprise_id: int,
    name: Optional[str] = None,
    slug: Optional[str] = None,
) -> AuthEnterprise:
    ent = await session.get(AuthEnterprise, enterprise_id)
    if not ent or ent.deleted_at is not None:
        raise AuthError("enterprise_not_found", "enterprise not found", 404)
    if slug is not None and slug != ent.slug:
        exist = (
            await session.execute(
                select(AuthEnterprise).where(
                    AuthEnterprise.slug == slug, AuthEnterprise.id != enterprise_id
                )
            )
        ).scalar_one_or_none()
        if exist:
            raise AuthError("slug_taken", "slug already exists", 409)
        ent.slug = slug
    if name is not None:
        ent.name = name
    return ent


async def delete_enterprise(
    session: AsyncSession, *, enterprise_id: int, actor_id: int
) -> None:
    """软删除企业：标记 deleted_at + status='deleted'。

    关联数据（roles/role_permissions/user_roles/members）依赖 DB 级联或业务过滤，
    这里仅做状态标记。
    """
    ent = await session.get(AuthEnterprise, enterprise_id)
    if not ent or ent.deleted_at is not None:
        raise AuthError("enterprise_not_found", "enterprise not found", 404)
    now = _utcnow_naive()
    ent.deleted_at = now
    ent.status = "deleted"
    # 撤销该企业所有 refresh token
    await session.execute(
        update(AuthRefreshToken)
        .where(AuthRefreshToken.enterprise_id == enterprise_id, AuthRefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def leave_enterprise(
    session: AsyncSession, *, enterprise_id: int, user_id: int
) -> None:
    """成员主动退出企业；owner 唯一性校验。"""
    em = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user_id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not em:
        raise AuthError("member_not_found", "member not found", 404)
    is_owner = (
        await session.execute(
            select(AuthUserRole).join(AuthRole, AuthRole.id == AuthUserRole.role_id).where(
                AuthUserRole.user_id == user_id,
                AuthRole.enterprise_id == enterprise_id,
                AuthRole.name == "owner",
            )
        )
    ).scalar_one_or_none()
    if is_owner:
        owner_count = await count_active_owners(session, enterprise_id=enterprise_id)
        if owner_count <= 1:
            raise AuthError(
                "last_owner",
                "cannot leave: you are the last owner; transfer ownership first",
                409,
            )
    em.status = "left"
    em.updated_at = _utcnow_naive()
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user_id,
            AuthUserRole.role_id.in_(
                select(AuthRole.id).where(AuthRole.enterprise_id == enterprise_id)
            ),
        )
    )
    # 撤销该用户在该企业的 refresh token
    await session.execute(
        update(AuthRefreshToken)
        .where(
            AuthRefreshToken.user_id == user_id,
            AuthRefreshToken.enterprise_id == enterprise_id,
            AuthRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=_utcnow_naive())
    )


# ============ 角色删除 ============
async def delete_role(
    session: AsyncSession, *, enterprise_id: int, role_id: int
) -> None:
    role = (
        await session.execute(
            select(AuthRole).where(
                AuthRole.enterprise_id == enterprise_id, AuthRole.id == role_id
            )
        )
    ).scalar_one_or_none()
    if not role:
        raise AuthError("role_not_found", "role not found", 404)
    if role.is_builtin:
        raise AuthError("builtin_role_locked", "builtin roles cannot be deleted", 400)
    # 是否有人 assigned
    assigned = (
        await session.execute(
            select(AuthUserRole).where(AuthUserRole.role_id == role_id).limit(1)
        )
    ).scalar_one_or_none()
    if assigned:
        raise AuthError("role_in_use", "role is assigned to users; remove assignments first", 409)
    await session.execute(
        AuthRolePermission.__table__.delete().where(AuthRolePermission.role_id == role_id)
    )
    await session.execute(delete(AuthRole).where(AuthRole.id == role_id))


# ============ 多角色增量 ============
async def add_user_role(
    session: AsyncSession,
    *,
    enterprise_id: int,
    user_id: int,
    role_id: int,
    actor_id: int,
) -> tuple[AuthUserRole, AuthRole]:
    role = (
        await session.execute(
            select(AuthRole).where(
                AuthRole.enterprise_id == enterprise_id, AuthRole.id == role_id
            )
        )
    ).scalar_one_or_none()
    if not role:
        raise AuthError("role_not_found", "role not found", 404)
    em = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user_id,
                AuthEnterpriseMember.enterprise_id == enterprise_id,
                AuthEnterpriseMember.status == "active",
            )
        )
    ).scalar_one_or_none()
    if not em:
        raise AuthError("member_not_found", "member not found", 404)
    existing = (
        await session.execute(
            select(AuthUserRole).where(
                AuthUserRole.user_id == user_id, AuthUserRole.role_id == role_id
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise AuthError("role_already_assigned", "role already assigned", 409)
    ur = AuthUserRole(user_id=user_id, role_id=role_id, granted_by=actor_id)
    session.add(ur)
    return ur, role


async def remove_user_role(
    session: AsyncSession,
    *,
    enterprise_id: int,
    user_id: int,
    role_id: int,
) -> None:
    role = (
        await session.execute(
            select(AuthRole).where(
                AuthRole.enterprise_id == enterprise_id, AuthRole.id == role_id
            )
        )
    ).scalar_one_or_none()
    if not role:
        raise AuthError("role_not_found", "role not found", 404)
    ur = (
        await session.execute(
            select(AuthUserRole).where(
                AuthUserRole.user_id == user_id, AuthUserRole.role_id == role_id
            )
        )
    ).scalar_one_or_none()
    if not ur:
        raise AuthError("role_not_assigned", "role not assigned", 404)
    # owner 唯一性校验
    if role.name == "owner":
        owner_count = await count_active_owners(session, enterprise_id=enterprise_id)
        if owner_count <= 1:
            raise AuthError(
                "last_owner",
                "cannot remove the last owner role",
                409,
            )
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user_id, AuthUserRole.role_id == role_id
        )
    )


# ============ 邀请 ============
async def create_invitation(
    session: AsyncSession,
    *,
    enterprise_id: int,
    invited_identifier: str,
    role_name: str,
    invited_by: int,
    message: Optional[str] = None,
) -> tuple[AuthInvitation, AuthRole, Optional[AuthUser]]:
    role = await _find_role_by_name(
        session, enterprise_id=enterprise_id, role_name=role_name
    )
    invitee = await _find_user_by_identifier(session, invited_identifier)
    import uuid as _uuid
    invitation = AuthInvitation(
        enterprise_id=enterprise_id,
        invited_user_id=invitee.id if invitee else None,
        invited_identifier=invited_identifier,
        role_id=role.id,
        code=str(_uuid.uuid4()),
        status="pending",
        message=message,
        invited_by=invited_by,
        expires_at=_utcnow_naive() + timedelta(days=settings.invitation_ttl_days),
    )
    session.add(invitation)
    await session.flush()
    await session.refresh(invitation)  # 拉回 server_default 的 created_at 等
    logger.info(
        "invitation created enterprise_id=%s invited_identifier=%s code=%s",
        enterprise_id, invited_identifier, invitation.code,
    )
    return invitation, role, invitee


async def list_invitations(
    session: AsyncSession, *, enterprise_id: int
) -> list[AuthInvitation]:
    rows = (
        await session.execute(
            select(AuthInvitation)
            .where(AuthInvitation.enterprise_id == enterprise_id)
            .order_by(AuthInvitation.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


async def revoke_invitation(
    session: AsyncSession, *, enterprise_id: int, invitation_id: int
) -> AuthInvitation:
    inv = (
        await session.execute(
            select(AuthInvitation).where(
                AuthInvitation.id == invitation_id,
                AuthInvitation.enterprise_id == enterprise_id,
            )
        )
    ).scalar_one_or_none()
    if not inv:
        raise AuthError("invitation_not_found", "invitation not found", 404)
    if inv.status != "pending":
        raise AuthError("invitation_not_pending", "invitation is not pending", 409)
    inv.status = "revoked"
    inv.revoked_at = _utcnow_naive()
    return inv


async def accept_invitation(
    session: AsyncSession, *, code: str, user_id: int
) -> tuple[AuthInvitation, AuthEnterprise, AuthRole]:
    inv = (
        await session.execute(
            select(AuthInvitation).where(AuthInvitation.code == code)
        )
    ).scalar_one_or_none()
    if not inv:
        raise AuthError("invitation_not_found", "invitation not found", 404)
    if inv.status != "pending":
        raise AuthError("invitation_not_pending", f"invitation is {inv.status}", 409)
    if inv.expires_at < _utcnow_naive():
        inv.status = "expired"
        raise AuthError("invitation_expired", "invitation has expired", 410)

    # 邀请是给某个用户的，必须是该用户本人接受
    if inv.invited_user_id is not None and inv.invited_user_id != user_id:
        raise AuthError("invitation_not_yours", "invitation is for another user", 403)

    ent = await session.get(AuthEnterprise, inv.enterprise_id)
    if not ent or ent.deleted_at is not None or ent.status != "active":
        raise AuthError("enterprise_unavailable", "enterprise no longer active", 403)

    role = await session.get(AuthRole, inv.role_id)
    if not role:
        raise AuthError("role_not_found", "invitation role no longer exists", 404)

    # 加入 / 复活 membership
    em = (
        await session.execute(
            select(AuthEnterpriseMember).where(
                AuthEnterpriseMember.user_id == user_id,
                AuthEnterpriseMember.enterprise_id == inv.enterprise_id,
            )
        )
    ).scalar_one_or_none()
    if em:
        if em.status != "active":
            em.status = "active"
            em.updated_at = _utcnow_naive()
    else:
        em = AuthEnterpriseMember(
            user_id=user_id,
            enterprise_id=inv.enterprise_id,
            status="active",
            invited_by=inv.invited_by,
        )
        session.add(em)

    # 清除旧角色 + 写新角色（邀请覆盖）
    await session.execute(
        AuthUserRole.__table__.delete().where(
            AuthUserRole.user_id == user_id,
            AuthUserRole.role_id.in_(
                select(AuthRole.id).where(AuthRole.enterprise_id == inv.enterprise_id)
            ),
        )
    )
    session.add(AuthUserRole(user_id=user_id, role_id=role.id, granted_by=inv.invited_by))

    inv.status = "accepted"
    inv.accepted_at = _utcnow_naive()
    return inv, ent, role


# ============ 会话管理 ============
async def list_user_sessions(
    session: AsyncSession, *, user_id: int
) -> list[AuthRefreshToken]:
    rows = (
        await session.execute(
            select(AuthRefreshToken)
            .where(
                AuthRefreshToken.user_id == user_id,
                AuthRefreshToken.revoked_at.is_(None),
                AuthRefreshToken.expires_at > _utcnow_naive(),
            )
            .order_by(AuthRefreshToken.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


async def revoke_session(
    session: AsyncSession, *, token_id: int, user_id: int
) -> AuthRefreshToken:
    rec = (
        await session.execute(
            select(AuthRefreshToken).where(
                AuthRefreshToken.id == token_id, AuthRefreshToken.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    if not rec:
        raise AuthError("session_not_found", "session not found", 404)
    if rec.revoked_at is not None:
        raise AuthError("already_revoked", "session already revoked", 409)
    rec.revoked_at = _utcnow_naive()
    return rec


async def revoke_all_other_sessions(
    session: AsyncSession, *, user_id: int, keep_jti: str
) -> int:
    """撤销除当前 jti 外所有未撤销 session。返回受影响行数。"""
    result = await session.execute(
        update(AuthRefreshToken)
        .where(
            AuthRefreshToken.user_id == user_id,
            AuthRefreshToken.jti != keep_jti,
            AuthRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=_utcnow_naive())
    )
    return result.rowcount or 0


# ============ 审计日志 ============
async def audit(
    session: AsyncSession,
    *,
    user_id: Optional[int],
    enterprise_id: Optional[int],
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[int] = None,
    metadata: Optional[dict[str, Any]] = None,
    ip: Optional[str] = None,
    ua: Optional[str] = None,
) -> None:
    """写入审计日志。不抛异常（仅记录失败时 log warning）。"""
    try:
        session.add(
            AuthAuditLog(
                user_id=user_id,
                enterprise_id=enterprise_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                metadata_=metadata,
                created_ip=ip,
                created_ua=ua,
            )
        )
    except Exception:
        logger.warning("audit log write failed", exc_info=True)


async def list_audit_logs(
    session: AsyncSession,
    *,
    enterprise_id: int,
    page: int = 1,
    page_size: int = 50,
    action: Optional[str] = None,
    user_id: Optional[int] = None,
) -> tuple[list[AuthAuditLog], int]:
    """返回 (logs, total)。"""
    conds = [AuthAuditLog.enterprise_id == enterprise_id]
    if action:
        conds.append(AuthAuditLog.action == action)
    if user_id is not None:
        conds.append(AuthAuditLog.user_id == user_id)

    total = (
        await session.execute(
            select(func.count(AuthAuditLog.id)).where(*conds)
        )
    ).scalar_one()

    offset = max(0, (page - 1) * page_size)
    rows = (
        await session.execute(
            select(AuthAuditLog)
            .where(*conds)
            .order_by(AuthAuditLog.created_at.desc())
            .offset(offset)
            .limit(page_size)
        )
    ).scalars().all()
    return list(rows), int(total or 0)


# ============ User Preferences / Theme ============
async def aget_preferences(session: AsyncSession, *, user_id: int) -> dict[str, Any] | None:
    """读取用户偏好。返 None 表示未配置（前端 fallback 默认主题）。

    preferences 列结构（举例）：{"theme": {"version":1,"preset":"ocean_blue","colors":{...}}}
    其他子键（notifications / chat 等）保留不动，由后续迭代扩展。
    """
    row = (
        await session.execute(
            select(AuthUser.preferences).where(AuthUser.id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    # MySQL JSON 列返 dict 或 str（视驱动）；统一归一为 dict
    if isinstance(row, str):
        try:
            import json
            return json.loads(row)
        except (ValueError, TypeError):
            return None
    return row if isinstance(row, dict) else None


async def aput_preferences_theme(
    session: AsyncSession, *, user_id: int, theme: dict[str, Any]
) -> dict[str, Any]:
    """覆盖式写入 preferences.theme 子键（保留 preferences 内其他子键）。

    Args:
        theme: 完整 ThemeConfig dict（version / preset / colors）；调用方负责 schema 校验

    Returns:
        写入后的完整 preferences dict（含 theme + 其他原有子键）
    """
    existing = await aget_preferences(session, user_id=user_id) or {}
    # 防御：existing 非 dict（极端情况）兜底
    if not isinstance(existing, dict):
        existing = {}
    existing["theme"] = theme
    await session.execute(
        update(AuthUser).where(AuthUser.id == user_id).values(preferences=existing)
    )
    return existing


# ============ Sidebar Config ============
async def aget_sidebar(session: AsyncSession, *, user_id: int) -> dict[str, Any]:
    """读取侧边栏折叠菜单配置；未配置/脏数据返回服务端默认配置（DEFAULT_SIDEBAR_CONFIG）。

    sidebar_config 列结构：{"groups": [{id,label,icon,items:[{id,label,prompt}]}]}。
    返回默认的三种情形（统一兜底，GET 永不 null、永不 500）：
      1. 列为 NULL（新用户注册不写该列 / 清库重建用户）
      2. 非 dict / JSON 串解析失败（脏数据）
      3. dict 但不满足 SidebarConfig 契约（如 groups 超 12 组上限）——
         若不在此拦截，脏数据会在响应模型构造处炸 500
    默认值每次 model_dump() 产全新结构，调用方拿到的 dict 与共享常量零共享，
    任何篡改/持久化写回都不会污染默认值。
    """
    row = (
        await session.execute(
            select(AuthUser.sidebar_config).where(AuthUser.id == user_id)
        )
    ).scalar_one_or_none()
    cfg: Any = None
    if row is None:
        cfg = None
    elif isinstance(row, str):
        # MySQL JSON 列返 dict 或 str（视驱动）；统一归一为 dict
        try:
            import json
            cfg = json.loads(row)
        except (ValueError, TypeError):
            cfg = None
    elif isinstance(row, dict):
        cfg = row
    else:
        cfg = None

    if cfg is None:
        return DEFAULT_SIDEBAR_CONFIG.model_dump()
    try:
        SidebarConfig.model_validate(cfg)
    except ValueError:
        logger.warning(
            "user %d sidebar_config violates SidebarConfig contract; falling back to default",
            user_id,
        )
        return DEFAULT_SIDEBAR_CONFIG.model_dump()
    return cfg


async def aput_sidebar(
    session: AsyncSession, *, user_id: int, config: dict[str, Any]
) -> None:
    """全量覆写 sidebar_config 列（GET 快照→PUT 覆写=后写赢，同 preferences 语义）。

    Args:
        config: 完整 SidebarConfig dict（groups 列表）；调用方负责 schema 校验
    """
    await session.execute(
        update(AuthUser).where(AuthUser.id == user_id).values(sidebar_config=config)
    )
