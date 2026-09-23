"""prod 迁移脚本：创建 notifications 表（消息系统）。

dev 环境：lifespan 的 Base.metadata.create_all 自动处理（drop 旧表重启即可）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_chat_notifications            # dry-run
    uv run python -m app.agent.defense.migrations.add_chat_notifications --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    - 索引/约束已存在 → 跳过 ADD
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE notifications;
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
async def _step_create_notifications(s, apply: bool) -> None:
    """建 notifications 表（一次 CREATE TABLE 含所有索引与约束）。"""
    if await _table_exists(s, "notifications"):
        logger.info("[skip] notifications 已存在")
        return

    ddl = """
    CREATE TABLE notifications (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        category VARCHAR(32) NOT NULL,
        severity VARCHAR(16) NOT NULL,
        code VARCHAR(64) NOT NULL,
        title VARCHAR(128) NOT NULL,
        body TEXT NULL,
        related_type VARCHAR(32) NULL,
        related_id BIGINT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'unread',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        pushed_at DATETIME NULL,
        read_at DATETIME NULL,
        archived_at DATETIME NULL,
        trace_id VARCHAR(64) NULL,
        payload_json TEXT NULL,
        PRIMARY KEY (id),
        KEY ix_notif_user_status_created (enterprise_id, user_id, status, created_at),
        KEY ix_notif_severity_created (severity, created_at),
        CONSTRAINT ck_notif_severity CHECK (severity IN ('info','success','warning','error','critical')),
        CONSTRAINT ck_notif_category CHECK (category IN ('document','system')),
        CONSTRAINT ck_notif_status CHECK (status IN ('unread','read','archived')),
        CONSTRAINT ck_notif_eid_positive CHECK (enterprise_id > 0),
        CONSTRAINT ck_notif_uid_positive CHECK (user_id > 0)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[notifications] 准备建表（含 2 索引 + 5 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：表 + 2 索引 + 5 约束全部存在。"""
    assert await _table_exists(s, "notifications"), "notifications missing"
    for idx in ("ix_notif_user_status_created", "ix_notif_severity_created"):
        assert await _index_exists(s, "notifications", idx), f"index {idx} missing"
    for ck in (
        "ck_notif_severity", "ck_notif_category",
        "ck_notif_status", "ck_notif_eid_positive", "ck_notif_uid_positive",
    ):
        assert await _constraint_exists(s, "notifications", ck), f"CHECK {ck} missing"
    logger.info("verify OK：notifications 表/索引/约束全部就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_notifications(s, apply)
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
