"""prod 迁移脚本：notifications 表加 displayed_at 列（toast 弹出记录）。

背景：
    修复「消息中心一次性弹出全部历史通知」bug：原 toast 去重仅靠前端内存
    `_seenIds`，刷新/重登录后丢失 → 历史消息全部重弹。改为 MySQL `displayed_at`
    作为弹出真相源（NULL=未弹过），前端 toast 展示后上报 POST /displayed 落库。

    SEVERE（warning/error/critical）弹过但未人工处理（status 仍 unread）时，
    登录 catch-up 重新弹出（GET /pending-popups?include_severe_undismissed=true）。

dev 环境：
    drop_all + create_all 重建 schema 后自动含此列；旧 dev 库需手动跑本脚本。

prod 环境：
    手动执行本脚本（加列 DATETIME NULL，无数据回填，秒级完成，不锁写路径）。

用法：
    uv run python -m app.notifications.migrations.add_displayed_at            # dry-run
    uv run python -m app.notifications.migrations.add_displayed_at --apply    # 真正执行

幂等性：
    information_schema.COLUMNS 探测列已存在 → 跳过。

回滚（手动，会丢失弹出记录导致重弹）：
    ALTER TABLE notifications DROP COLUMN displayed_at;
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

TABLE = "notifications"
COLUMN = "displayed_at"


async def _table_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": TABLE},
    )
    return int(rows.scalar() or 0) > 0


async def _column_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": TABLE, "c": COLUMN},
    )
    return int(rows.scalar() or 0) > 0


async def _step_add_column(s, apply: bool) -> str:
    """加 displayed_at DATETIME NULL；返回 'applied' / 'skipped' / 'dry_run'。"""
    if not await _table_exists(s):
        logger.warning("[skip] %s 表不存在，请先建表", TABLE)
        return "skipped"

    if await _column_exists(s):
        logger.info("[skip] %s.%s 列已存在", TABLE, COLUMN)
        return "skipped"

    ddl = (
        f"ALTER TABLE {TABLE} "
        f"ADD COLUMN {COLUMN} DATETIME NULL "
        "COMMENT '首次 toast 弹出时间；NULL=未弹过' "
        "AFTER status"
    )
    logger.info("[upgrade] %s", ddl)
    if not apply:
        return "dry_run"
    await s.execute(text(ddl))
    return "applied"


async def _verify(s) -> None:
    """迁移后核对列存在。"""
    assert await _column_exists(s), f"{TABLE}.{COLUMN} missing after migration"
    logger.info("verify OK：%s.%s 已存在", TABLE, COLUMN)


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                result = await _step_add_column(s, apply)
        if result == "applied":
            async with async_session_factory() as s:
                async with s.begin():
                    await _verify(s)
        logger.info("done: %s", result)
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
