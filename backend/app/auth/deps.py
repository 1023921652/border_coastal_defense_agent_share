"""FastAPI 依赖：会话、当前用户、scope 校验。

设计：
- get_current_user：解析 Authorization Bearer，解码 access token，返回 AuthContext
- require_scope(scope)：依赖工厂，校验 ctx.scopes 含目标 scope
- assert_tenant：辅助函数，校验 path 参数 eid 与 token.tenant_id 一致（防跨租户）
- jti 黑名单：access token 是短期 token，撤销通过等待过期（≤30min）；
  长期撤销靠 refresh token 撤销 + 拒绝签发新 access token。生产可加 Redis 黑名单。

通过 fastapi.security.OAuth2PasswordBearer 暴露 OAuth2 password flow，
Swagger UI 右上角 Authorize 按钮弹**账号密码**输入框，tokenUrl 指向 /v1/auth/login/oauth。
客户端也可以跳过 Authorize，自行调 /login/enterprise JSON 接口，再手动塞 Authorization 头。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import decode_token
from app.db.mysql.session import get_session

# Swagger UI 会显示 🔒 + Authorize 按钮，弹 username/password 输入框，自动 POST form 到 tokenUrl
# auto_error=True（默认）缺失 Authorization 时自动 401
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/v1/auth/login/oauth")


@dataclass(frozen=True)
class AuthContext:
    user_id: int
    tenant_id: int
    roles: list[str]
    scopes: list[str]
    jti: str
    exp: int  # access token 过期时间戳（秒），用于 logout 时算 Redis TTL


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def build_auth_context_from_token(token: str) -> AuthContext:
    """从裸 access token 构造 AuthContext（完整校验链）。

    供 get_current_user（HTTP Authorization Bearer）与 voice WS 端点
    （query param token，浏览器 WebSocket 无法带自定义 header）共用，
    保证两处校验逻辑单一事实源不漂移。

    校验链：decode（签名+exp）→ type=="access" → claims 完整性
    → jti 黑名单（logout 立即失效）→ user 级强制登出（iat < revoke_ts 拒绝）。
    任一失败抛 HTTPException(401)。
    """
    try:
        payload = decode_token(token)
    except Exception as e:
        raise HTTPException(
            status_code=401,
            detail={
                "code": 40102,
                "reason": "invalid_token",
                "message": f"token invalid: {e}",
            },
        )

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=401,
            detail={
                "code": 40103,
                "reason": "wrong_token_type",
                "message": "access token required",
            },
        )

    try:
        user_id = int(payload["sub"])
        tenant_id = int(payload["tenant_id"])
        roles = list(payload.get("roles", []))
        scopes = list(payload.get("scopes", []))
        jti = str(payload["jti"])
        exp = int(payload["exp"])
    except (KeyError, ValueError) as e:
        raise HTTPException(
            status_code=401,
            detail={
                "code": 40104,
                "reason": "malformed_token",
                "message": f"missing claims: {e}",
            },
        )
    # 拦截指定的access_token失效
    # access token jti 黑名单查询（logout 后立即失效，Redis 故障 fail-open）
    from app.auth.token_blocklist import is_access_jti_revoked
    if await is_access_jti_revoked(jti):
        raise HTTPException(
            status_code=401,
            detail={
                "code": 40105,
                "reason": "token_revoked",
                "message": "access token has been revoked",
            },
        )
    # 拦截指定user（改密码 / 重置密码 / replay）之前的access_token失效
    # user 级强制登出锁（改密码 / 重置密码 / replay 后立即生效）
    # 比对 token.iat < revoke_ts → 此 token 是强制登出前签发的，拒绝
    from app.auth.user_blocklist import get_user_revoke_timestamp
    revoke_ts = await get_user_revoke_timestamp(user_id)
    if revoke_ts and int(payload.get("iat", 0)) < revoke_ts:
        raise HTTPException(
            status_code=401,
            detail={
                "code": 40105,
                "reason": "token_revoked",
                "message": "user tokens have been revoked; please log in again",
            },
        )

    return AuthContext(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=roles,
        scopes=scopes,
        jti=jti,
        exp=exp,
    )


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: SessionDep,
) -> AuthContext:
    """解析 Authorization: Bearer <token> → AuthContext。"""
    return await build_auth_context_from_token(token)


CurrentUser = Annotated[AuthContext, Depends(get_current_user)]


def require_scope(scope: str):
    """依赖工厂：校验 ctx.scopes 含目标 scope。

    用法：
        @router.get("/...", dependencies=[Depends(require_scope("user:read"))])
        或
        def handler(ctx: AuthContext = Depends(require_scope("user:read"))): ...
    """
    async def _dep(ctx: CurrentUser) -> AuthContext:
        if scope not in ctx.scopes:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": 40302,
                    "reason": "insufficient_scope",
                    "required": scope,
                    "message": f"scope '{scope}' required",
                },
            )
        return ctx

    return _dep


def assert_tenant(ctx: AuthContext, enterprise_id: int) -> None:
    """在 handler 内调用：校验 path eid 与 token.tenant_id 一致。

    防止跨租户越权：token 是为企业 A 签发的，不能用来读企业 B 的资源。
    """
    if int(enterprise_id) != int(ctx.tenant_id):
        raise HTTPException(
            status_code=403,
            detail={
                "code": 40303,
                "reason": "cross_tenant",
                "message": "token tenant does not match path enterprise",
            },
        )
