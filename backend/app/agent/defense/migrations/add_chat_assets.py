"""prod 迁移脚本：创建 chat_assets 表（Phase 2 图片资产存储）。

dev 环境：lifespan 的 Base.metadata.create_all 自动处理（drop 旧表重启即可）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_chat_assets            # dry-run
    uv run python -m app.agent.defense.migrations.add_chat_assets --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    - 索引/约束已存在 → 跳过 ADD
    每步都先 information_schema 探测。

回滚（手动，注意先清理 StorageBackend 文件）：
    DROP TABLE chat_assets;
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
async def _step_create_chat_assets(s, apply: bool) -> None:
    """建 chat_assets 表（一次 CREATE TABLE 含所有索引与约束）。

    字段说明见 ORM（app/chat/history/models.py::ChatAsset）。
    关键约定：
    - id VARCHAR(32) 主键（secrets.token_urlsafe(22)，不可枚举）
    - (enterprise_id, sha256) UQ：同租户同 sha 复用一行（ref_count 累加）
    - message_uuid NULL=未绑定；非空=已绑定
    """
    if await _table_exists(s, "chat_assets"):
        logger.info("[skip] chat_assets 已存在")
        return

    ddl = """
    CREATE TABLE chat_assets (
        id VARCHAR(32) NOT NULL,
        enterprise_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        thread_id VARCHAR(128) NOT NULL,
        message_uuid VARCHAR(64) NULL,
        sha256 VARCHAR(64) NOT NULL,
        mime VARCHAR(64) NOT NULL,
        size_bytes BIGINT NOT NULL,
        width INT NULL,
        height INT NULL,
        duration_ms INT NULL,
        thumb_small VARCHAR(32) NULL,
        thumb_large VARCHAR(32) NULL,
        ref_count INT NOT NULL DEFAULT 1,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        last_access_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY uq_assets_tenant_sha (enterprise_id, sha256),
        KEY ix_assets_thread (enterprise_id, thread_id),
        KEY ix_assets_msg (enterprise_id, message_uuid),
        KEY ix_assets_lru (enterprise_id, last_access_at),
        KEY ix_assets_user (enterprise_id, user_id),
        CONSTRAINT ck_chat_assets_chat_assets_tenant_positive_ck CHECK (enterprise_id > 0),
        CONSTRAINT ck_chat_assets_chat_assets_size_positive_ck CHECK (size_bytes > 0),
        CONSTRAINT ck_chat_assets_chat_assets_refcount_ck CHECK (ref_count >= 0),
        CONSTRAINT ck_chat_assets_chat_assets_sha256_ck CHECK (CHAR_LENGTH(sha256) = 64)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[chat_assets] 准备建表（含 4 索引 + 4 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：表 + 4 索引 + 4 约束全部存在。"""
    assert await _table_exists(s, "chat_assets"), "chat_assets missing"
    for idx in (
        "uq_assets_tenant_sha", "ix_assets_thread",
        "ix_assets_msg", "ix_assets_lru", "ix_assets_user",
    ):
        assert await _index_exists(s, "chat_assets", idx), f"index {idx} missing"
    for ck in (
        "ck_chat_assets_chat_assets_tenant_positive_ck",
        "ck_chat_assets_chat_assets_size_positive_ck",
        "ck_chat_assets_chat_assets_refcount_ck",
        "ck_chat_assets_chat_assets_sha256_ck",
    ):
        assert await _constraint_exists(s, "chat_assets", ck), f"CHECK {ck} missing"
    logger.info("verify OK：chat_assets 表/索引/约束全部就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_chat_assets(s, apply)
            # 单独事务跑 verify（只读）
            async with s.begin():
                await _verify(s)
        logger.info("done")
        return 0
    finally:
        # 同一 event loop 内 dispose，避免 Windows asyncio "Event loop is closed"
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
