"""prod 迁移脚本：创建 chat_messages + chat_message_keywords 两表，并给 chat_sessions 加 4 管理字段。

dev 环境：lifespan 的 Base.metadata.create_all 自动处理（drop 旧表重启即可）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_chat_messages_and_keywords --apply

参数：
    --apply / --dry-run    --dry-run（默认）仅打印 SQL，--apply 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    - 列已存在 → 跳过 ADD COLUMN
    - 索引/约束已存在 → 跳过 ADD INDEX/CONSTRAINT
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE chat_message_keywords;
    DROP TABLE chat_messages;
    ALTER TABLE chat_sessions
        DROP COLUMN title_edited,
        DROP COLUMN tags,
        DROP COLUMN pinned,
        DROP COLUMN archived;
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
async def _table_exists(s, table: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :n"
        ),
        {"n": table},
    )
    return int(rows.scalar() or 0) > 0


async def _column_exists(s, table: str, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return int(rows.scalar() or 0) > 0


async def _index_exists(s, table: str, index: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = :t AND index_name = :i"
        ),
        {"t": table, "i": index},
    )
    return int(rows.scalar() or 0) > 0


async def _constraint_exists(s, table: str, constraint: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.table_constraints "
            "WHERE table_schema = DATABASE() AND table_name = :t AND constraint_name = :c"
        ),
        {"t": table, "c": constraint},
    )
    return int(rows.scalar() or 0) > 0


# ============ 步骤 ============
async def _step_create_chat_messages(s, apply: bool) -> None:
    if await _table_exists(s, "chat_messages"):
        logger.info("[skip] chat_messages 已存在")
        return
    ddl = """
    CREATE TABLE chat_messages (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        thread_id VARCHAR(128) NOT NULL,
        message_uuid VARCHAR(128) NOT NULL,
        role VARCHAR(16) NOT NULL,
        content_text TEXT NOT NULL,
        raw_payload JSON NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY uq_chat_messages_thread_uuid (thread_id, message_uuid),
        KEY ix_chat_messages_thread_time (enterprise_id, user_id, thread_id, created_at),
        KEY ix_chat_messages_tid_time (thread_id, created_at),
        CONSTRAINT ck_chat_messages_eid CHECK (enterprise_id > 0),
        CONSTRAINT ck_chat_messages_role CHECK (role IN ('user','assistant','tool'))
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[chat_messages] 准备建表")
    if apply:
        await s.execute(text(ddl))


async def _step_create_keywords(s, apply: bool) -> None:
    if await _table_exists(s, "chat_message_keywords"):
        logger.info("[skip] chat_message_keywords 已存在")
        return
    ddl = """
    CREATE TABLE chat_message_keywords (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        keyword VARCHAR(64) NOT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        KEY ix_chat_msg_kw_search (keyword, message_id),
        KEY ix_chat_msg_kw_message (message_id),
        CONSTRAINT ck_chat_msg_kw_eid CHECK (enterprise_id > 0),
        CONSTRAINT ck_chat_msg_kw_len CHECK (CHAR_LENGTH(keyword) BETWEEN 2 AND 64)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[keywords] 准备建表")
    if apply:
        await s.execute(text(ddl))


async def _step_extend_chat_sessions(s, apply: bool) -> None:
    """chat_sessions 加 4 字段：title_edited/tags/pinned/archived + 索引。"""
    cols = [
        ("title_edited", "BOOLEAN NOT NULL DEFAULT 0"),
        ("tags", "JSON NULL"),
        ("pinned", "BOOLEAN NOT NULL DEFAULT 0"),
        ("archived", "BOOLEAN NOT NULL DEFAULT 0"),
    ]
    for name, ddl in cols:
        if await _column_exists(s, "chat_sessions", name):
            logger.info("[skip] chat_sessions.%s 已存在", name)
            continue
        stmt = f"ALTER TABLE chat_sessions ADD COLUMN {name} {ddl};"
        logger.info("[chat_sessions] %s", stmt)
        if apply:
            await s.execute(text(stmt))

    # 复合索引（user + pinned，加速 list 排序）
    if not await _index_exists(s, "chat_sessions", "ix_chat_sessions_user_pinned"):
        stmt = (
            "CREATE INDEX ix_chat_sessions_user_pinned ON chat_sessions "
            "(user_id, pinned);"
        )
        logger.info("[chat_sessions] %s", stmt)
        if apply:
            await s.execute(text(stmt))


async def _verify(s) -> None:
    """迁移后核对：表/字段/索引存在。"""
    assert await _table_exists(s, "chat_messages"), "chat_messages missing"
    assert await _table_exists(s, "chat_message_keywords"), "keywords missing"
    for c in ("title_edited", "tags", "pinned", "archived"):
        assert await _column_exists(s, "chat_sessions", c), f"chat_sessions.{c} missing"
    logger.info("verify OK：表/字段全部就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    async with async_session_factory() as s:
        async with s.begin():
            await _step_create_chat_messages(s, apply)
            await _step_create_keywords(s, apply)
            await _step_extend_chat_sessions(s, apply)
        # 单独事务跑 verify（只读）
        async with s.begin():
            await _verify(s)
    logger.info("done")
    return 0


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
    finally:
        asyncio.run(engine.dispose())


if __name__ == "__main__":
    sys.exit(main())
