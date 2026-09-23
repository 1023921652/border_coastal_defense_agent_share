"""prod 迁移脚本：扩展 notifications.category CHECK 约束到 5 类。

背景：
    旧约束：category IN ('document','system')
    新约束：category IN ('auth','workspace','chat','document','system')

    配合 v2 全局 ElMessage → Notification 改造：5 类分类（auth/workspace/chat/document/system）。
    severity 列 CHECK 不动（5 类一直支持）。

dev 环境：
    `Base.metadata.create_all` 不会重建已存在表；需手动跑此脚本更新 CHECK，
    或 dev 直接 drop 表让 lifespan 重建（dev 数据可丢）。

prod 环境：
    手动执行此脚本。

用法：
    uv run python -m app.notifications.migrations.expand_categories            # dry-run
    uv run python -m app.notifications.migrations.expand_categories --apply    # 真正执行

幂等性：
    - 探测现有 CHECK 的 DEFINITION 是否已含 'auth' → 已是新版跳过
    - 未含 → DROP 旧 CHECK + ADD 新 CHECK

回滚（手动）：
    ALTER TABLE notifications DROP CHECK ck_notif_category;
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notif_category CHECK (category IN ('document','system'));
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


CONSTRAINT_NAME = "ck_notif_category"
NEW_CHECK_VALUES = "('auth','workspace','chat','document','system')"
OLD_CHECK_VALUES = "('document','system')"


async def _table_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'notifications'"
        ),
    )
    return int(rows.scalar() or 0) > 0


async def _current_check_definition(s) -> str | None:
    """查 ck_notif_category 当前 CHECK 表达式（小写）；不存在返 None。

    MySQL 8.0+ information_schema.CHECK_CONSTRAINTS.CHECK_CLAUSE 含原始表达式。
    """
    rows = await s.execute(
        text(
            "SELECT cc.check_clause "
            "FROM information_schema.check_constraints cc "
            "JOIN information_schema.table_constraints tc "
            "  ON cc.constraint_name = tc.constraint_name "
            "  AND cc.constraint_schema = tc.constraint_schema "
            "WHERE tc.table_schema = DATABASE() "
            "  AND tc.table_name = 'notifications' "
            "  AND tc.constraint_name = :n"
        ),
        {"n": CONSTRAINT_NAME},
    )
    row = rows.first()
    if row is None:
        return None
    return str(row[0]).lower() if row[0] else ""


async def _constraint_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.table_constraints "
            "WHERE table_schema = DATABASE() "
            "  AND table_name = 'notifications' "
            "  AND constraint_name = :c"
        ),
        {"c": CONSTRAINT_NAME},
    )
    return int(rows.scalar() or 0) > 0


async def _verify(s, *, is_new: bool) -> None:
    """迁移后核对。"""
    exists = await _constraint_exists(s)
    assert exists, f"{CONSTRAINT_NAME} missing after migration"
    definition = await _current_check_definition(s) or ""
    if is_new:
        assert "auth" in definition and "workspace" in definition, \
            f"new CHECK definition missing categories: {definition!r}"
    logger.info("verify OK：ck_notif_category = %s", definition.strip() or "(read from SHOW CREATE)")


async def _step_upgrade(s, apply: bool) -> str:
    """DROP 旧 CHECK + ADD 新 CHECK；返回 'applied' / 'skipped'。"""
    if not await _table_exists(s):
        logger.warning("[skip] notifications 表不存在，请先跑 add_chat_notifications.py")
        return "skipped"

    current = await _current_check_definition(s)
    if current is None:
        logger.warning(
            "[skip] 当前 DB 无 %s 约束（可能 MySQL 版本旧或已手动删过）；仅 ADD 新约束",
            CONSTRAINT_NAME,
        )
        if apply:
            await s.execute(text(
                f"ALTER TABLE notifications "
                f"ADD CONSTRAINT {CONSTRAINT_NAME} "
                f"CHECK (category IN {NEW_CHECK_VALUES})"
            ))
        return "applied"

    if "auth" in current and "workspace" in current:
        logger.info("[skip] %s 已是新约束（含 auth/workspace/chat）", CONSTRAINT_NAME)
        return "skipped"

    logger.info("[upgrade] %s: %r → 5 类新版", CONSTRAINT_NAME, current)
    if not apply:
        return "dry_run"

    # MySQL 8.0+：DROP CHECK + ADD CHECK 同一名字
    await s.execute(text(f"ALTER TABLE notifications DROP CHECK {CONSTRAINT_NAME}"))
    await s.execute(text(
        f"ALTER TABLE notifications "
        f"ADD CONSTRAINT {CONSTRAINT_NAME} "
        f"CHECK (category IN {NEW_CHECK_VALUES})"
    ))
    return "applied"


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                result = await _step_upgrade(s, apply)
        async with async_session_factory() as s:
            async with s.begin():
                await _verify(s, is_new=(result != "skipped"))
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
