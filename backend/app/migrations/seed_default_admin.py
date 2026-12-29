"""seed compose 联调环境默认 admin 账号（对齐 admin/frontend 一键 bootstrap 凭据）。

背景：
    compose 一键拉起后即希望可用 admin/admin123 直接登录 admin 运维平台，
    免去手动 bootstrap。本脚本走 service 层（app.auth.service.bootstrap：
    注册全局账号 + 建企业 + owner 角色 + 签发 token，同一事务），挂在
    compose migrate 命令串末尾执行；不走 HTTP /v1/auth/bootstrap——
    migrate 先于 backend 运行（依赖倒置），且端点有限流与生产关闭约束。

凭据（与 admin/apps/web-ele/src/views/_core/authentication/login.vue
一键 bootstrap 硬编码值对齐，frontend 同源）：
    admin / admin123 / admin@example.com / 天和防务(tianhe)

幂等性（三态）：
    1. 用户名与企业 slug 均存在 → 跳过（重跑安全）
    2. 均不存在 → 创建（含 audit 记录，动作镜像 bootstrap 端点）
    3. 仅一者存在（半状态，如手动建过同名用户）→ exit 2 人工处理
       （军事数据不擅动）

用法：
    uv run python -m app.migrations.seed_default_admin            # dry-run
    uv run python -m app.migrations.seed_default_admin --apply    # 执行

注意：
    - dev / 联调专用（compose migrate 串内置）——生产环境勿跑，
      正式部署走受控 bootstrap。
    - 创建过程会签发一组 token（refresh token 行落库，与端点行为一致），
      脚本丢弃返回值。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.auth import service as auth_service
from app.auth.models import AuthEnterprise, AuthUser
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

USERNAME = "admin"
EMAIL = "admin@example.com"
PASSWORD = "admin123"
ENTERPRISE_NAME = "天和防务"
ENTERPRISE_SLUG = "tianhe"


async def _run(apply: bool) -> int:
    async with async_session_factory() as s:
        user_id = await s.scalar(select(AuthUser.id).where(AuthUser.username == USERNAME))
        ent_id = await s.scalar(select(AuthEnterprise.id).where(AuthEnterprise.slug == ENTERPRISE_SLUG))

        if user_id is not None and ent_id is not None:
            logger.info(
                "user %r and enterprise %r already exist; nothing to do",
                USERNAME, ENTERPRISE_SLUG,
            )
            return 0
        if user_id is not None or ent_id is not None:
            logger.error(
                "half-seeded state: user_exists=%s enterprise_exists=%s; "
                "resolve manually before --apply",
                user_id is not None, ent_id is not None,
            )
            return 2

        if not apply:
            logger.info(
                "[dry-run] would seed admin account: username=%r email=%r enterprise=%r(%r)",
                USERNAME, EMAIL, ENTERPRISE_NAME, ENTERPRISE_SLUG,
            )
            return 0

        # 与 bootstrap 端点同构：bootstrap + audit 同一事务（app/api/v1/auth.py）
        async with s.begin():
            user, ent, _access, _refresh = await auth_service.bootstrap(
                s,
                username=USERNAME,
                email=EMAIL,
                password=PASSWORD,
                phone=None,
                enterprise_name=ENTERPRISE_NAME,
                enterprise_slug=ENTERPRISE_SLUG,
                device_info="bootstrap/seed-default-admin",
            )
            await auth_service.audit(
                s,
                user_id=user.id,
                enterprise_id=ent.id,
                action="user.bootstrap",
                target_type="enterprise",
                target_id=ent.id,
                ua="app.migrations.seed_default_admin",
            )

    logger.info(
        "seeded default admin: username=%r user_id=%d enterprise=%r enterprise_id=%d",
        USERNAME, user.id, ENTERPRISE_NAME, ent.id,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="seed default admin account (dev/compose only)")
    parser.add_argument(
        "--apply", action="store_true",
        help="真正执行；不带此参数为 dry-run",
    )
    args = parser.parse_args()

    try:
        code = asyncio.run(_run(args.apply))
    except (SQLAlchemyError, auth_service.AuthError) as e:
        logger.exception("seed aborted: %s", e)
        return 1

    if not args.apply and code == 0:
        logger.info("dry-run 完成；确认无误后加 --apply 执行")
    return code


if __name__ == "__main__":
    sys.exit(main())
