"""prod 迁移脚本：auth_users 表加 sidebar_config JSON 列（侧边栏折叠菜单配置持久化）。

dev 环境：lifespan 的 Base.metadata.create_all 仅建新表，不会 ALTER 已有表，
         所以 dev 既有库也需手动跑一次此脚本（或 drop_all + create_all 重启）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_user_sidebar_config            # dry-run
    uv run python -m app.agent.defense.migrations.add_user_sidebar_config --apply    # 真正执行

幂等性：
    - sidebar_config 列已存在 → 跳过 ALTER
    每步都先 information_schema 探测。

回滚（手动）：
    ALTER TABLE auth_users DROP COLUMN sidebar_config;
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.mysql.session import async_session_factory, engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


# ============ 探测函数 ============
async def _column_exists(s, table: str, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return int(rows.scalar() or 0) > 0


# ============ 步骤 ============
async def _step_add_sidebar_config(s, apply: bool) -> None:
    """auth_users 加 sidebar_config JSON NULL 列。"""
    if await _column_exists(s, "auth_users", "sidebar_config"):
        logger.info("[skip] auth_users.sidebar_config 已存在")
        return

    ddl = "ALTER TABLE auth_users ADD COLUMN sidebar_config JSON NULL"
    logger.info("[sidebar_config] 准备加列：auth_users.sidebar_config JSON NULL")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：sidebar_config 列存在。"""
    assert await _column_exists(s, "auth_users", "sidebar_config"), "auth_users.sidebar_config missing"
    logger.info("verify OK：auth_users.sidebar_config 就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_add_sidebar_config(s, apply)
            async with s.begin():
                await _verify(s)
        logger.info("done")
        return 0
    finally:
        try:
            await engine.dispose()
        except Exception as e:
            logger.debug("engine dispose skipped: %s", e)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真正执行（默认 dry-run）")
    parser.add_argument("--dry-run", action="store_true", help="仅打印 SQL（默认）")
    args = parser.parse_args()
    try:
        return asyncio.run(_main(apply=args.apply))
    except SQLAlchemyError as e:
        logger.exception("SQL error: %s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
