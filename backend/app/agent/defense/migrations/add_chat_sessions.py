"""一次性迁移：创建 chat_sessions 表（幂等）。

使用：
    # dry-run（默认，仅检查表是否存在）
    uv run python -m app.agent.defense.migrations.add_chat_sessions

    # 真正执行 CREATE TABLE IF NOT EXISTS
    uv run python -m app.agent.defense.migrations.add_chat_sessions --apply

设计：
- dev 模式 lifespan 自动 Base.metadata.create_all 即可建表，本脚本主要用于 prod
- 幂等：检查 information_schema.tables，已存在则跳过
- 显式 --apply flag，避免误操作
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import text

from app.chat.models import ChatSession  # noqa: F401  注册表元数据
from app.db.mysql.base import Base
from app.db.mysql.session import engine

logger = logging.getLogger(__name__)


async def _check_exists() -> bool:
    async with engine.connect() as conn:
        r = await conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = DATABASE() "
                "AND table_name = 'chat_sessions'"
            )
        )
        return int(r.scalar() or 0) > 0


async def _apply() -> None:
    logger.info("=== START create chat_sessions table ===")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all, tables=[ChatSession.__table__]
        )
    logger.info("=== MIGRATION COMPLETE ===")


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create chat_sessions table (idempotent)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行建表（默认 dry-run，仅检查）",
    )
    args = parser.parse_args()

    exists = await _check_exists()
    if exists:
        logger.info("chat_sessions already exists; no action needed")
        return

    if args.apply:
        await _apply()
    else:
        logger.info(
            "=== DRY-RUN: chat_sessions does not exist; "
            "re-run with --apply to create ==="
        )

    await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    asyncio.run(main())
