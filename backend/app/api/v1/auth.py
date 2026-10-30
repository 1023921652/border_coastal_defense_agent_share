"""RBAC REST 接口。

prefix=/v1/auth，tags=["auth"]。
所有写操作走事务；AuthError → HTTPException；权限校验走 require_scope 依赖工厂。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Optional, Sequence

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm.token_usage import snapshot_all_for_tenant, snapshot_pending
from app.agent.llm.token_usage.repository import (
    aget_model_totals,
    aget_series,
    aget_today,
    aget_top_users,
    aget_user_count,
)
from app.agent.llm.token_usage.schemas import (
    EnterpriseTokenUsageOut,
    Granularity,
    TokenUsageOut,
    build_enterprise_token_usage_out,
    build_token_usage_out,
)
from app.auth import service
from app.auth.deps import (
    AuthContext,
    CurrentUser,
    SessionDep,
    assert_tenant,
    require_scope,
)
from app.auth.models import AuthEnterprise, AuthEnterpriseMember, AuthRole, AuthUser, AuthUserRole
from app.auth.schemas import (
    AuditLogOut,
    BootstrapIn,
    EmailVerifyIn,
    EnterpriseBrief,
    EnterpriseCreate,
    EnterpriseLoginIn,
    EnterpriseOut,
    EnterpriseSelfServeIn,
    EnterpriseUpdateIn,
    InvitationCreateIn,
    InvitationOut,
    InviteIn,
    LoginIn,
    LoginOut,
    LogoutIn,
    MeOut,
    MeRole,
    MemberOut,
    MyEnterpriseOut,
    Ok,
    PaginatedOut,
    PasswordChangeIn,
    PasswordForgotIn,
    PasswordResetIn,
    PermissionOut,
    PreferencesOut,
    PreferencesThemeUpdate,
    ProfileUpdateIn,
    RefreshIn,
    RoleCreate,
    RoleOut,
    RoleUpdate,
    SessionOut,
    SidebarConfig,
    SidebarOut,
    SidebarUpdate,
    ThemeConfig,
    TokenOut,
    UpdateMemberRoleIn,
    UserCreated,
    UserPublicOut,
    UserRegister,
)
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.time import now_bj_naive

router = APIRouter(prefix="/v1/auth", tags=["auth"])

logger = logging.getLogger("auth")


def _raise_from_auth_error(e: service.AuthError) -> None:
    raise HTTPException(
        status_code=e.status,
        detail={"code": e.code, "message": e.message},
    )


def _client_ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


def _client_ua(request: Request) -> Optional[str]:
    return request.headers.get("user-agent")


# ============ 注册 ============
@router.post("/register", response_model=UserCreated, status_code=status.HTTP_201_CREATED)
@limiter.limit(f"{settings.rate_limit_register_per_minute}/minute")
async def register_endpoint(request: Request, body: UserRegister, session: SessionDep):
    try:
        async with session.begin():
            user = await service.register(
                session,
                username=body.username,
                email=body.email,
                password=body.password,
                phone=body.phone,
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=None,
                action="user.register",
                target_type="user",
                target_id=user.id,
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return UserCreated(user_id=user.id, username=user.username)


# ============ dev / Swagger 演示端点（生产环境不挂载）============
dev_router = APIRouter(tags=["auth"])


@dev_router.post("/bootstrap", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(f"{settings.rate_limit_register_per_minute}/minute")
async def bootstrap_endpoint(body: BootstrapIn, request: Request, session: SessionDep):
    """注册账号 + 创建企业 + 签发 token，一步完成。生产环境关闭。"""
    try:
        async with session.begin():
            user, ent, access_token, refresh_token = await service.bootstrap(
                session,
                username=body.username,
                email=body.email,
                password=body.password,
                phone=body.phone,
                enterprise_name=body.enterprise_name,
                enterprise_slug=body.enterprise_slug,
                device_info=f"bootstrap/{body.enterprise_slug}",
                created_ip=_client_ip(request),
                created_ua=_client_ua(request),
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ent.id,
                action="user.bootstrap",
                target_type="enterprise",
                target_id=ent.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    from app.auth.security import decode_token
    payload = decode_token(access_token)
    return TokenOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        scopes=list(payload.get("scopes", [])),
        roles=list(payload.get("roles", [])),
    )


@dev_router.get(
    "/demo/check-scope",
    dependencies=[Depends(require_scope("user:read"))],
)
async def demo_check_scope_endpoint(
    ctx: CurrentUser,
    scope: Annotated[Optional[str], Query()] = None,
):
    """演示依赖工厂效果。"""
    return {
        "has_scope": scope in ctx.scopes if scope else None,
        "current_scopes": ctx.scopes,
        "queried_scope": scope,
        "user_id": ctx.user_id,
        "tenant_id": ctx.tenant_id,
    }


# 非 prod 环境挂载 dev 路由（bootstrap / demo/check-scope）
if settings.env != "prod":
    router.include_router(dev_router)


# ============ 登录（返回可加入的企业列表）============
@router.post("/login", response_model=LoginOut)
@limiter.limit(f"{settings.rate_limit_login_per_minute}/minute")
async def login_endpoint(request: Request, body: LoginIn, session: SessionDep):
    try:
        user, ents = await service.login(
            session, identifier=body.identifier, password=body.password
        )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return LoginOut(
        user_id=user.id,
        username=user.username,
        enterprises=[
            EnterpriseBrief(id=e.id, name=e.name, slug=e.slug, role=r)
            for e, r in ents
        ],
    )


# ============ 企业登录（拿 access + refresh token）============
@router.post("/login/enterprise", response_model=TokenOut)
@limiter.limit(f"{settings.rate_limit_login_per_minute}/minute")
async def login_enterprise_endpoint(
    body: EnterpriseLoginIn, request: Request, session: SessionDep
):
    try:
        async with session.begin():
            user, ent, access_token, refresh_token = await service.login_enterprise(
                session,
                enterprise_id=body.enterprise_id,
                identifier=body.identifier,
                password=body.password,
                device_info=body.device_info,
                created_ip=_client_ip(request),
                created_ua=_client_ua(request),
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ent.id,
                action="user.login_enterprise",
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    from app.auth.security import decode_token
    payload = decode_token(access_token)
    return TokenOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        scopes=list(payload.get("scopes", [])),
        roles=list(payload.get("roles", [])),
    )


# ============ OAuth2 password flow（Swagger UI Authorize 走这个）============
@router.post("/login/oauth", response_model=TokenOut)
@limiter.limit(f"{settings.rate_limit_login_per_minute}/minute")
async def login_oauth_endpoint(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: SessionDep,
    enterprise_id: Annotated[Optional[int], Form()] = None,
    device_info: Annotated[Optional[str], Form()] = None,
):
    """OAuth2 password flow 端点。

    Swagger UI Authorize 弹窗只有 username/password，所以 enterprise_id 设为可选：
    - 不填 → 选该用户的第一个企业（dev 场景每用户一个企业，零摩擦）
    - 填了 → 走指定企业（多企业用户手动调 form 时用）
    - 用户没有任何企业 → 403 no_enterprise

    form.username 在业务层当 identifier 用（可以是 username/email/phone）。
    """
    try:
        async with session.begin():
            if enterprise_id is None:
                # 未指定企业：先校验密码 + 取企业列表，选第一个
                user, ents = await service.login(
                    session, identifier=form.username, password=form.password
                )
                if not ents:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "no_enterprise",
                            "message": "user has no enterprise; create or join one first",
                        },
                    )
                # ents 是 list[tuple[AuthEnterprise, Optional[str]]]，取第一个的 AuthEnterprise
                enterprise_id = ents[0][0].id
            user, ent, access_token, refresh_token = await service.login_enterprise(
                session,
                enterprise_id=enterprise_id,
                identifier=form.username,
                password=form.password,
                device_info=device_info,
                created_ip=_client_ip(request),
                created_ua=_client_ua(request),
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ent.id,
                action="user.login_oauth",
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    from app.auth.security import decode_token
    payload = decode_token(access_token)
    return TokenOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        scopes=list(payload.get("scopes", [])),
        roles=list(payload.get("roles", [])),
    )


# ============ Refresh token 旋转 ============
@router.post("/refresh", response_model=TokenOut)
@limiter.limit(f"{settings.rate_limit_login_per_minute}/minute")
async def refresh_endpoint(request: Request, body: RefreshIn, session: SessionDep):
    try:
        async with session.begin():
            user, ent, access_token, refresh_token = await service.refresh_tokens(
                session, refresh_token=body.refresh_token
            )
    except service.ReplayDetected as e:
        async with session.begin():
            await service.revoke_all_user_tokens(session, user_id=e.user_id)
        _raise_from_auth_error(e)
    except service.AuthError as e:
        _raise_from_auth_error(e)
    from app.auth.security import decode_token
    payload = decode_token(access_token)
    return TokenOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        scopes=list(payload.get("scopes", [])),
        roles=list(payload.get("roles", [])),
    )


# ============ Logout（撤销 access + refresh token）============
@router.post("/logout", response_model=Ok)
async def logout_endpoint(
    body: LogoutIn,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    from app.auth.token_blocklist import revoke_access_jti
    now = int(datetime.now(timezone.utc).timestamp())
    remaining = max(0, ctx.exp - now)
    await revoke_access_jti(ctx.jti, remaining)

    try:
        async with session.begin():
            await service.logout(session, refresh_token=body.refresh_token)
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=ctx.tenant_id,
                action="user.logout",
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 忘记密码 / 重置密码 ============
@router.post("/password/forgot", response_model=Ok)
@limiter.limit(f"{settings.rate_limit_password_reset_per_minute}/minute")
async def password_forgot_endpoint(
    request: Request, body: PasswordForgotIn, session: SessionDep
):
    """生成 reset token（stub email：log 出来）。无用户也返回 Ok 防枚举。"""
    try:
        async with session.begin():
            await service.forgot_password(
                session,
                identifier=body.identifier,
                created_ip=_client_ip(request),
            )
    except service.AuthError:
        pass
    return Ok()


@router.post("/password/reset", response_model=Ok)
@limiter.limit(f"{settings.rate_limit_password_reset_per_minute}/minute")
async def password_reset_endpoint(
    request: Request, body: PasswordResetIn, session: SessionDep
):
    try:
        async with session.begin():
            user = await service.reset_password(
                session, token=body.token, new_password=body.new_password
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=None,
                action="password.reset",
                target_type="user",
                target_id=user.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 改自己密码（任意登录态）============
@router.put("/me/password", response_model=Ok)
async def change_password_endpoint(
    body: PasswordChangeIn,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    try:
        async with session.begin():
            user = await service.change_password(
                session,
                user_id=ctx.user_id,
                old_password=body.old_password,
                new_password=body.new_password,
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ctx.tenant_id,
                action="password.change",
                target_type="user",
                target_id=user.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 邮箱验证 ============
@router.post("/email/verify", response_model=Ok)
@limiter.limit(f"{settings.rate_limit_email_verify_per_minute}/minute")
async def email_verify_endpoint(
    request: Request, body: EmailVerifyIn, session: SessionDep
):
    try:
        async with session.begin():
            user = await service.verify_email(session, token=body.token)
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=None,
                action="email.verify",
                target_type="user",
                target_id=user.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.post("/email/resend", response_model=Ok)
@limiter.limit(f"{settings.rate_limit_email_verify_per_minute}/minute")
async def email_resend_endpoint(
    request: Request, session: SessionDep, ctx: CurrentUser
):
    try:
        async with session.begin():
            await service.resend_email_verification(session, user_id=ctx.user_id)
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ /me ============
@router.get("/me", response_model=MeOut)
async def me_endpoint(session: SessionDep, ctx: CurrentUser):
    try:
        user, ent, roles, scopes = await service.get_me(
            session, user_id=ctx.user_id, tenant_id=ctx.tenant_id
        )
    except service.AuthError as e:
        # 用户/企业已不存在（被删）＝凭证实质失效，按鉴权失败返 401；
        # 资源 404 语义会让前端 401 专属的 refresh/re-auth 拦截链失配（卡死）
        if e.code in ("user_not_found", "enterprise_not_found"):
            raise HTTPException(
                status_code=401,
                detail={"code": e.code, "message": "identity no longer exists"},
            ) from e
        _raise_from_auth_error(e)
    return MeOut(
        user_id=user.id,
        username=user.username,
        email=user.email,
        display_name=user.display_name,
        avatar_url=user.avatar_url,
        email_verified=user.email_verified_at is not None,
        phone_verified=user.phone_verified_at is not None,
        status=user.status,
        last_login_at=user.last_login_at,
        enterprise_id=ent.id,
        enterprise_name=ent.name,
        roles=[MeRole(id=r.id, name=r.name, is_builtin=r.is_builtin) for r in roles],
        scopes=scopes,
    )


# ============ 改自己 profile ============
@router.put("/me", response_model=MeOut)
async def update_profile_endpoint(
    body: ProfileUpdateIn,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    try:
        async with session.begin():
            user = await service.update_profile(
                session,
                user_id=ctx.user_id,
                display_name=body.display_name,
                avatar_url=body.avatar_url,
                phone=body.phone,
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ctx.tenant_id,
                action="user.profile_update",
                target_type="user",
                target_id=user.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    user, ent, roles, scopes = await service.get_me(
        session, user_id=ctx.user_id, tenant_id=ctx.tenant_id
    )
    return MeOut(
        user_id=user.id,
        username=user.username,
        email=user.email,
        display_name=user.display_name,
        avatar_url=user.avatar_url,
        email_verified=user.email_verified_at is not None,
        phone_verified=user.phone_verified_at is not None,
        status=user.status,
        last_login_at=user.last_login_at,
        enterprise_id=ent.id,
        enterprise_name=ent.name,
        roles=[MeRole(id=r.id, name=r.name, is_builtin=r.is_builtin) for r in roles],
        scopes=scopes,
    )


# ============ 用户偏好 / 主题 ============
@router.get("/me/preferences", response_model=PreferencesOut)
async def get_preferences_endpoint(
    session: SessionDep,
    ctx: CurrentUser,
):
    """读取当前用户偏好。theme=null 表示未配置（前端 fallback 默认主题）。"""
    prefs = await service.aget_preferences(session, user_id=ctx.user_id)
    if not prefs or not isinstance(prefs.get("theme"), dict):
        return PreferencesOut(theme=None)
    raw_theme = prefs["theme"]
    try:
        theme = ThemeConfig.model_validate(raw_theme)
    except Exception:
        # 脏数据（旧版本 / 字段缺失）→ 视为未配置，让前端用默认
        return PreferencesOut(theme=None)
    return PreferencesOut(theme=theme)


@router.put("/me/preferences/theme", response_model=PreferencesOut)
async def put_preferences_theme_endpoint(
    body: PreferencesThemeUpdate,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    """覆盖式写入 preferences.theme 子键，保留 preferences 内其他子键。

    body 已通过 Pydantic 严格校验（HEX / rgba 正则 + extra=forbid）。
    """
    theme_dict = body.model_dump()
    try:
        async with session.begin():
            await service.aput_preferences_theme(
                session, user_id=ctx.user_id, theme=theme_dict
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=ctx.tenant_id,
                action="user.theme_update",
                target_type="user",
                target_id=ctx.user_id,
                ip=_client_ip(request),
                ua=_client_ua(request),
                metadata={"preset": body.preset},
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    # body 是 PreferencesThemeUpdate（与 ThemeConfig 结构相同但 Pydantic 严格区分类型），
    # 显式重建为 ThemeConfig，避免 pydantic ValidationError → 500
    return PreferencesOut(theme=ThemeConfig(**body.model_dump()))


# ============ 侧边栏折叠菜单配置 ============
@router.get("/me/sidebar", response_model=SidebarOut)
async def get_sidebar_endpoint(
    session: SessionDep,
    ctx: CurrentUser,
):
    """读取当前用户侧边栏配置。sidebar=null 表示未配置（前端 fallback 预设）。"""
    raw = await service.aget_sidebar(session, user_id=ctx.user_id)
    if raw is None:
        return SidebarOut(sidebar=None)
    try:
        config = SidebarConfig.model_validate(raw)
    except Exception:
        # 脏数据（旧版本 / 手改 DB / 字段缺失）→ 视为未配置，让前端用预设
        return SidebarOut(sidebar=None)
    return SidebarOut(sidebar=config)


@router.put("/me/sidebar", response_model=SidebarOut)
async def put_sidebar_endpoint(
    body: SidebarUpdate,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    """全量覆写 sidebar_config（GET 快照→PUT 覆写=后写赢，同 preferences 语义）。

    body 已通过 Pydantic 严格校验（extra=forbid + 组/项/字段上限）。
    """
    config_dict = body.model_dump()
    try:
        async with session.begin():
            await service.aput_sidebar(
                session, user_id=ctx.user_id, config=config_dict
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=ctx.tenant_id,
                action="user.sidebar_update",
                target_type="user",
                target_id=ctx.user_id,
                ip=_client_ip(request),
                ua=_client_ua(request),
                metadata={"groups": len(body.groups)},
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    # 显式重建为 SidebarConfig，避免 pydantic ValidationError → 500
    return SidebarOut(sidebar=SidebarConfig(**config_dict))


# ============ 模型 token 用量 ============
_GRANULARITY_FMT = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}


def _granularity_window(g: str, today: date) -> tuple[str, Optional[date]]:
    """粒度 → (DATE_FORMAT fmt, since 下界)。year 无下界（全量历史）。"""
    if g == "day":
        return _GRANULARITY_FMT[g], today - timedelta(days=13)
    if g == "month":
        y, m = today.year, today.month - 11
        if m <= 0:
            m, y = m + 12, y - 1
        return _GRANULARITY_FMT[g], date(y, m, 1)
    return _GRANULARITY_FMT[g], None


async def _usage_rows_safely(coro, label: str) -> Sequence:
    """单查询失败 → 空结果降级（统计是旁路可观测性，不 500）。"""
    try:
        return await coro
    except Exception:
        logger.warning("[token-usage] query %s failed, degrade to empty", label, exc_info=True)
        return []


@router.get("/me/token-usage", response_model=TokenUsageOut)
async def get_token_usage_endpoint(
    ctx: CurrentUser,
    granularity: Annotated[Granularity, Query()] = "day",
):
    """当前用户各模型 token 用量（DB 三查询 + 内存未 flush 增量，准实时）。

    三粒度 day/month/year；纯读自身数据：无限流（与 /me/preferences 一致）。
    单查询失败空结果降级仍 200；脏数据防御在 build_token_usage_out 内。
    """
    today = now_bj_naive().date()
    fmt, since = _granularity_window(granularity, today)
    totals_rows = await _usage_rows_safely(
        aget_model_totals(ctx.tenant_id, ctx.user_id), "totals"
    )
    series_rows = await _usage_rows_safely(
        aget_series(ctx.tenant_id, fmt, since, ctx.user_id), "series"
    )
    today_rows = await _usage_rows_safely(
        aget_today(ctx.tenant_id, ctx.user_id, today), "today"
    )
    return build_token_usage_out(
        totals_rows=totals_rows,
        series_rows=series_rows,
        today_rows=today_rows,
        pending=snapshot_pending(ctx.tenant_id, ctx.user_id),
        granularity=granularity,
        today=today,
    )


@router.get(
    "/enterprises/{eid}/token-usage",
    response_model=EnterpriseTokenUsageOut,
    dependencies=[Depends(require_scope("usage:enterprise"))],
)
async def get_enterprise_token_usage_endpoint(
    eid: int,
    ctx: CurrentUser,
    granularity: Annotated[Granularity, Query()] = "day",
):
    """企业级模型用量汇总（全租户 + 用户排行）。仅 owner/admin（usage:enterprise）。

    top_users 不叠内存 pending（用户名需 DB join），≤flush 间隔滞后；
    其余叠加逻辑与个人视图一致（多用户增量先合并）。
    """
    assert_tenant(ctx, eid)
    today = now_bj_naive().date()
    fmt, since = _granularity_window(granularity, today)
    totals_rows = await _usage_rows_safely(aget_model_totals(eid), "ent-totals")
    series_rows = await _usage_rows_safely(aget_series(eid, fmt, since), "ent-series")
    top_rows = await _usage_rows_safely(aget_top_users(eid), "ent-top-users")
    try:
        user_count = await aget_user_count(eid)
    except Exception:
        logger.warning("[token-usage] query user-count failed, degrade to 0", exc_info=True)
        user_count = 0
    return build_enterprise_token_usage_out(
        totals_rows=totals_rows,
        series_rows=series_rows,
        top_users_rows=top_rows,
        user_count=user_count,
        pending_by_user=snapshot_all_for_tenant(ctx.tenant_id),
        granularity=granularity,
        today=today,
    )


# ============ 查他人公开信息 ============
@router.get(
    "/users/{uid}",
    response_model=UserPublicOut,
    dependencies=[Depends(require_scope("user:read"))],
)
async def get_user_endpoint(uid: int, session: SessionDep):
    try:
        user = await service.get_user_public(session, user_id=uid)
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return UserPublicOut(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        avatar_url=user.avatar_url,
        status=user.status,
    )


# ============ 企业 CRUD ============
@router.post("/enterprises", response_model=EnterpriseOut, status_code=status.HTTP_201_CREATED)
async def create_enterprise_endpoint(
    body: EnterpriseCreate,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    try:
        async with session.begin():
            ent = await service.create_enterprise(
                session,
                creator_user_id=ctx.user_id,
                name=body.name,
                slug=body.slug,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=ent.id,
                action="enterprise.create",
                target_type="enterprise",
                target_id=ent.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return EnterpriseOut.model_validate(ent, from_attributes=True)


@router.post(
    "/enterprises/register",
    response_model=EnterpriseOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(f"{settings.rate_limit_register_per_minute}/minute")
async def self_serve_create_enterprise_endpoint(
    body: EnterpriseSelfServeIn,
    request: Request,
    session: SessionDep,
):
    """自助注册企业（打通「无企业用户拿不到 token」死锁）。

    无 JWT——调用方是无企业用户（两步登录第一步后拿不到 token），身份证明
    为第一步登录已验证过的 identifier+password（GitHub 敏感操作同款范式）。
    creator 自动成为新企业 owner（service.create_enterprise 原子 7 步）。
    与上方需 JWT 的 POST /enterprises 语义分工：本端点只服务首家企业开通。
    """
    try:
        async with session.begin():
            user = await service.verify_login_user(
                session, identifier=body.identifier, password=body.password
            )
            ent = await service.create_enterprise(
                session,
                creator_user_id=user.id,
                name=body.name,
                slug=body.slug,
            )
            await service.audit(
                session,
                user_id=user.id,
                enterprise_id=ent.id,
                action="enterprise.self_register",
                target_type="enterprise",
                target_id=ent.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return EnterpriseOut.model_validate(ent, from_attributes=True)


@router.put(
    "/enterprises/{eid}",
    response_model=EnterpriseOut,
)
async def update_enterprise_endpoint(
    eid: int,
    body: EnterpriseUpdateIn,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("enterprise:update"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            ent = await service.update_enterprise(
                session,
                enterprise_id=eid,
                name=body.name,
                slug=body.slug,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="enterprise.update",
                target_type="enterprise",
                target_id=eid,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return EnterpriseOut.model_validate(ent, from_attributes=True)


@router.delete(
    "/enterprises/{eid}",
    response_model=Ok,
)
async def delete_enterprise_endpoint(
    eid: int,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("enterprise:delete"))],
):
    """软删除企业（仅 owner；admin 无 enterprise:delete scope）。"""
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.delete_enterprise(
                session, enterprise_id=eid, actor_id=ctx.user_id
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="enterprise.delete",
                target_type="enterprise",
                target_id=eid,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.get("/enterprises", response_model=list[MyEnterpriseOut])
async def list_my_enterprises_endpoint(session: SessionDep, ctx: CurrentUser):
    rows = (
        await session.execute(
            select(AuthEnterprise, AuthRole.name, AuthEnterpriseMember.joined_at)
            .join(AuthEnterpriseMember, AuthEnterpriseMember.enterprise_id == AuthEnterprise.id)
            .outerjoin(AuthUserRole, AuthUserRole.user_id == AuthEnterpriseMember.user_id)
            .outerjoin(
                AuthRole,
                and_(AuthRole.id == AuthUserRole.role_id, AuthRole.enterprise_id == AuthEnterprise.id),
            )
            .where(
                AuthEnterpriseMember.user_id == ctx.user_id,
                AuthEnterpriseMember.status == "active",
            )
            .order_by(AuthEnterpriseMember.joined_at)
        )
    ).all()
    seen: dict[int, MyEnterpriseOut] = {}
    for ent, role_name, joined_at in rows:
        if ent.id in seen:
            continue
        seen[ent.id] = MyEnterpriseOut(
            enterprise=EnterpriseOut.model_validate(ent, from_attributes=True),
            role=role_name,
            joined_at=joined_at,
        )
    return list(seen.values())


# ============ 成员管理 ============
@router.get(
    "/enterprises/{eid}/members",
    response_model=list[MemberOut],
    dependencies=[Depends(require_scope("member:read"))],
)
async def list_members_endpoint(
    eid: int,
    session: SessionDep,
    ctx: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    assert_tenant(ctx, eid)
    rows = await service.list_members(session, enterprise_id=eid)
    total = len(rows)
    offset = (page - 1) * page_size
    paged = rows[offset : offset + page_size]
    return [
        MemberOut(
            id=em.id,
            user_id=u.id,
            username=u.username,
            email=u.email,
            status=em.status,
            role_name=role_name,
            joined_at=em.joined_at,
        )
        for em, u, role_name in paged
    ]


@router.post(
    "/enterprises/{eid}/invite",
    response_model=MemberOut,
    status_code=status.HTTP_201_CREATED,
)
async def invite_endpoint(
    eid: int,
    body: InviteIn,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("member:invite"))],
):
    """直接邀请（旧接口）：把已注册用户拉入企业，立即生效。"""
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            em, user, role = await service.invite(
                session,
                enterprise_id=eid,
                identifier=body.identifier,
                role_name=body.role_name,
                invited_by=ctx.user_id,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.invite",
                target_type="user",
                target_id=user.id,
                metadata={"role_name": role.name},
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return MemberOut(
        id=em.id,
        user_id=user.id,
        username=user.username,
        email=user.email,
        status=em.status,
        role_name=role.name,
        joined_at=em.joined_at,
    )


@router.put("/enterprises/{eid}/members/{uid}/role", response_model=MemberOut)
async def update_member_role_endpoint(
    eid: int,
    uid: int,
    body: UpdateMemberRoleIn,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("member:update"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            em, role, user = await service.update_member_role(
                session,
                enterprise_id=eid,
                user_id=uid,
                role_name=body.role_name,
                actor_id=ctx.user_id,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.update_role",
                target_type="user",
                target_id=uid,
                metadata={"role_name": role.name},
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return MemberOut(
        id=em.id,
        user_id=user.id,
        username=user.username,
        email=user.email,
        status=em.status,
        role_name=role.name,
        joined_at=em.joined_at,
    )


@router.delete("/enterprises/{eid}/members/{uid}", response_model=Ok)
async def remove_member_endpoint(
    eid: int,
    uid: int,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("member:remove"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.remove_member(
                session, enterprise_id=eid, user_id=uid, actor_id=ctx.user_id
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.remove",
                target_type="user",
                target_id=uid,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.post("/enterprises/{eid}/leave", response_model=Ok)
async def leave_enterprise_endpoint(
    eid: int,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    """成员主动退出企业。"""
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.leave_enterprise(
                session, enterprise_id=eid, user_id=ctx.user_id
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.leave",
                target_type="user",
                target_id=ctx.user_id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 多角色增量 ============
@router.post(
    "/enterprises/{eid}/members/{uid}/roles",
    response_model=Ok,
)
async def add_user_role_endpoint(
    eid: int,
    uid: int,
    body: dict,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("member:update"))],
):
    """增量给成员加角色。body: {"role_id": 123}"""
    assert_tenant(ctx, eid)
    role_id = body.get("role_id")
    if not isinstance(role_id, int):
        raise HTTPException(
            status_code=400,
            detail={"code": "bad_request", "message": "role_id required (int)"},
        )
    try:
        async with session.begin():
            ur, role = await service.add_user_role(
                session,
                enterprise_id=eid,
                user_id=uid,
                role_id=role_id,
                actor_id=ctx.user_id,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.role_add",
                target_type="user",
                target_id=uid,
                metadata={"role_id": role.id, "role_name": role.name},
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.delete(
    "/enterprises/{eid}/members/{uid}/roles/{rid}",
    response_model=Ok,
)
async def remove_user_role_endpoint(
    eid: int,
    uid: int,
    rid: int,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("member:update"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.remove_user_role(
                session,
                enterprise_id=eid,
                user_id=uid,
                role_id=rid,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="member.role_remove",
                target_type="user",
                target_id=uid,
                metadata={"role_id": rid},
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 角色管理 ============
@router.get(
    "/enterprises/{eid}/roles",
    response_model=list[RoleOut],
    dependencies=[Depends(require_scope("role:read"))],
)
async def list_roles_endpoint(
    eid: int,
    session: SessionDep,
    ctx: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    assert_tenant(ctx, eid)
    rows = await service.list_roles(session, enterprise_id=eid)
    total = len(rows)
    offset = (page - 1) * page_size
    paged = rows[offset : offset + page_size]
    return [
        RoleOut(
            id=role.id,
            name=role.name,
            description=role.description,
            is_builtin=role.is_builtin,
            scopes=scopes,
        )
        for role, scopes in paged
    ]


@router.post(
    "/enterprises/{eid}/roles",
    response_model=RoleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_role_endpoint(
    eid: int,
    body: RoleCreate,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("role:create"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            role, scopes = await service.create_role(
                session,
                enterprise_id=eid,
                name=body.name,
                description=body.description,
                scopes=body.scopes,
                created_by=ctx.user_id,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="role.create",
                target_type="role",
                target_id=role.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return RoleOut(
        id=role.id,
        name=role.name,
        description=role.description,
        is_builtin=role.is_builtin,
        scopes=scopes,
    )


@router.put("/enterprises/{eid}/roles/{rid}", response_model=RoleOut)
async def update_role_endpoint(
    eid: int,
    rid: int,
    body: RoleUpdate,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("role:update"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            role, scopes = await service.update_role(
                session,
                enterprise_id=eid,
                role_id=rid,
                description=body.description,
                scopes=body.scopes,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="role.update",
                target_type="role",
                target_id=role.id,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return RoleOut(
        id=role.id,
        name=role.name,
        description=role.description,
        is_builtin=role.is_builtin,
        scopes=scopes,
    )


@router.delete(
    "/enterprises/{eid}/roles/{rid}",
    response_model=Ok,
)
async def delete_role_endpoint(
    eid: int,
    rid: int,
    request: Request,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("role:delete"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.delete_role(session, enterprise_id=eid, role_id=rid)
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="role.delete",
                target_type="role",
                target_id=rid,
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 邀请流程 ============
@router.post(
    "/enterprises/{eid}/invitations",
    response_model=InvitationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation_endpoint(
    eid: int,
    body: InvitationCreateIn,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("invitation:create"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            inv, role, _ = await service.create_invitation(
                session,
                enterprise_id=eid,
                invited_identifier=body.invited_identifier,
                role_name=body.role_name,
                invited_by=ctx.user_id,
                message=body.message,
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=eid,
                action="invitation.create",
                target_type="invitation",
                target_id=inv.id,
                metadata={"role_name": role.name, "invited_identifier": body.invited_identifier},
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return InvitationOut(
        id=inv.id,
        enterprise_id=inv.enterprise_id,
        invited_identifier=inv.invited_identifier,
        invited_user_id=inv.invited_user_id,
        role_name=role.name,
        code=inv.code,
        status=inv.status,
        message=inv.message,
        invited_by=inv.invited_by,
        expires_at=inv.expires_at,
        accepted_at=inv.accepted_at,
        created_at=inv.created_at,
    )


@router.get(
    "/enterprises/{eid}/invitations",
    response_model=list[InvitationOut],
    dependencies=[Depends(require_scope("invitation:read"))],
)
async def list_invitations_endpoint(
    eid: int,
    session: SessionDep,
    ctx: CurrentUser,
):
    assert_tenant(ctx, eid)
    # role_id → role_name 缓存
    rows = await service.list_invitations(session, enterprise_id=eid)
    role_ids = {r.role_id for r in rows}
    role_map: dict[int, str] = {}
    if role_ids:
        rs = (
            await session.execute(
                select(AuthRole.id, AuthRole.name).where(AuthRole.id.in_(role_ids))
            )
        ).all()
        role_map = {rid: name for rid, name in rs}
    return [
        InvitationOut(
            id=inv.id,
            enterprise_id=inv.enterprise_id,
            invited_identifier=inv.invited_identifier,
            invited_user_id=inv.invited_user_id,
            role_name=role_map.get(inv.role_id, ""),
            code=inv.code,
            status=inv.status,
            message=inv.message,
            invited_by=inv.invited_by,
            expires_at=inv.expires_at,
            accepted_at=inv.accepted_at,
            created_at=inv.created_at,
        )
        for inv in rows
    ]


@router.delete(
    "/enterprises/{eid}/invitations/{iid}",
    response_model=Ok,
)
async def revoke_invitation_endpoint(
    eid: int,
    iid: int,
    session: SessionDep,
    ctx: Annotated[AuthContext, Depends(require_scope("invitation:delete"))],
):
    assert_tenant(ctx, eid)
    try:
        async with session.begin():
            await service.revoke_invitation(
                session, enterprise_id=eid, invitation_id=iid
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.post("/invitations/{code}/accept", response_model=EnterpriseBrief)
async def accept_invitation_endpoint(
    code: str,
    request: Request,
    session: SessionDep,
    ctx: CurrentUser,
):
    """任意登录态用户接受邀请（如果邀请是绑定某用户的，必须本人）。"""
    try:
        async with session.begin():
            inv, ent, role = await service.accept_invitation(
                session, code=code, user_id=ctx.user_id
            )
            await service.audit(
                session,
                user_id=ctx.user_id,
                enterprise_id=ent.id,
                action="invitation.accept",
                target_type="invitation",
                target_id=inv.id,
                metadata={"role_name": role.name},
                ip=_client_ip(request),
                ua=_client_ua(request),
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return EnterpriseBrief(id=ent.id, name=ent.name, slug=ent.slug, role=role.name)


# ============ 会话管理 ============
@router.get("/me/sessions", response_model=list[SessionOut])
async def list_sessions_endpoint(session: SessionDep, ctx: CurrentUser):
    rows = await service.list_user_sessions(session, user_id=ctx.user_id)
    return [
        SessionOut(
            id=r.id,
            is_current=(r.jti == ctx.jti),
            device_info=r.device_info,
            created_ip=r.created_ip,
            created_ua=r.created_ua,
            created_at=r.created_at,
            expires_at=r.expires_at,
        )
        for r in rows
    ]


@router.post("/me/sessions/{sid}/revoke", response_model=Ok)
async def revoke_session_endpoint(
    sid: int,
    session: SessionDep,
    ctx: CurrentUser,
):
    try:
        async with session.begin():
            rec = await service.revoke_session(
                session, token_id=sid, user_id=ctx.user_id
            )
            if rec.jti == ctx.jti:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "cannot_revoke_current",
                        "message": "use /logout to revoke current session",
                    },
                )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


@router.post("/me/sessions/revoke-all", response_model=Ok)
async def revoke_all_other_sessions_endpoint(session: SessionDep, ctx: CurrentUser):
    try:
        async with session.begin():
            await service.revoke_all_other_sessions(
                session, user_id=ctx.user_id, keep_jti=ctx.jti
            )
    except service.AuthError as e:
        _raise_from_auth_error(e)
    return Ok()


# ============ 审计日志查询 ============
@router.get(
    "/enterprises/{eid}/audit-logs",
    response_model=list[AuditLogOut],
    dependencies=[Depends(require_scope("audit:read"))],
)
async def list_audit_logs_endpoint(
    eid: int,
    session: SessionDep,
    ctx: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    action: Annotated[Optional[str], Query()] = None,
    user_id: Annotated[Optional[int], Query()] = None,
):
    assert_tenant(ctx, eid)
    rows, _ = await service.list_audit_logs(
        session,
        enterprise_id=eid,
        page=page,
        page_size=page_size,
        action=action,
        user_id=user_id,
    )
    return [
        AuditLogOut(
            id=r.id,
            user_id=r.user_id,
            enterprise_id=r.enterprise_id,
            action=r.action,
            target_type=r.target_type,
            target_id=r.target_id,
            metadata=r.metadata_,
            created_ip=r.created_ip,
            created_ua=r.created_ua,
            created_at=r.created_at,
        )
        for r in rows
    ]


# ============ 全局权限字典 ============
@router.get(
    "/permissions",
    response_model=list[PermissionOut],
    dependencies=[Depends(require_scope("permission:read"))],
)
async def list_permissions_endpoint(session: SessionDep):
    return [
        PermissionOut.model_validate(p, from_attributes=True)
        for p in await service.list_permissions(session)
    ]
