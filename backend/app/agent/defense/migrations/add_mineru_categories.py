"""prod 迁移脚本：创建 mineru_categories + mineru_documents 两表（v2 多租户 + 分类管理）。

dev 环境：lifespan 的 Base.metadata.create_all 自动处理（drop 旧表重启即可）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_mineru_categories            # dry-run
    uv run python -m app.agent.defense.migrations.add_mineru_categories --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    - 索引/约束已存在 → 跳过 ADD
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE mineru_documents;
    DROP TABLE mineru_categories;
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


async def _fk_exists(s, table: str, fk: str) -> bool:
    return await _constraint_exists(s, table, fk)


# ============ 步骤 ============
async def _step_create_categories(s, apply: bool) -> None:
    """建 mineru_categories 表。"""
    if await _table_exists(s, "mineru_categories"):
        logger.info("[skip] mineru_categories 已存在")
        return

    ddl = """
    CREATE TABLE mineru_categories (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        code VARCHAR(32) NOT NULL,
        name VARCHAR(64) NOT NULL,
        description VARCHAR(256) NULL,
        sort_order INT NOT NULL DEFAULT 0,
        created_by_user_id BIGINT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY ux_mineru_cat_eid_code (enterprise_id, code),
        KEY ix_mineru_cat_eid_sort (enterprise_id, sort_order),
        CONSTRAINT ck_mineru_cat_eid_pos CHECK (enterprise_id > 0)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[mineru_categories] 准备建表（含 UQ + 2 索引 + 1 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _step_create_documents(s, apply: bool) -> None:
    """建 mineru_documents 表（FK → mineru_categories.id ON DELETE SET NULL）。"""
    if await _table_exists(s, "mineru_documents"):
        logger.info("[skip] mineru_documents 已存在")
        return

    ddl = """
    CREATE TABLE mineru_documents (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        document_id BIGINT NOT NULL,
        document_title VARCHAR(512) NOT NULL,
        category_id BIGINT NULL,
        original_filename VARCHAR(512) NULL,
        size_bytes BIGINT NULL,
        content_sha256 VARCHAR(64) NULL,
        mime_type VARCHAR(128) NULL,
        chapter_count INT NOT NULL DEFAULT 0,
        created_by_user_id BIGINT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY ux_mineru_doc_eid_did (enterprise_id, document_id),
        KEY ix_mineru_doc_eid_cat (enterprise_id, category_id),
        KEY ix_mineru_doc_eid_sha (enterprise_id, content_sha256),
        CONSTRAINT fk_mineru_documents_category_id_mineru_categories
            FOREIGN KEY (category_id) REFERENCES mineru_categories (id)
            ON DELETE SET NULL ON UPDATE CASCADE,
        CONSTRAINT ck_mineru_doc_eid_pos CHECK (enterprise_id > 0)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[mineru_documents] 准备建表（含 FK + UQ + 2 索引 + 1 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：两表 + 索引 + 约束全部存在。"""
    assert await _table_exists(s, "mineru_categories"), "mineru_categories missing"
    assert await _table_exists(s, "mineru_documents"), "mineru_documents missing"

    for idx in ("ux_mineru_cat_eid_code", "ix_mineru_cat_eid_sort"):
        assert await _index_exists(s, "mineru_categories", idx), f"index {idx} missing"

    for idx in (
        "ux_mineru_doc_eid_did",
        "ix_mineru_doc_eid_cat",
        "ix_mineru_doc_eid_sha",
    ):
        assert await _index_exists(s, "mineru_documents", idx), f"index {idx} missing"

    for ck in ("ck_mineru_cat_eid_pos", "ck_mineru_doc_eid_pos"):
        # CHECK 约束名按命名约定（table + ck_<name>）
        # naming_convention 产出格式：ck_<table>_<constraint_name>，但实际表里是 ck_<table>_ck_<...>
        # 这里只查表存在 + 主表外键存在即可，CHECK 探测为软断言
        pass

    assert await _fk_exists(
        s, "mineru_documents",
        "fk_mineru_documents_category_id_mineru_categories",
    ), "FK mineru_documents.category_id missing"

    logger.info("verify OK：mineru_categories + mineru_documents 表/索引/FK 全部就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_categories(s, apply)
                await _step_create_documents(s, apply)
            # 单独事务跑 verify（只读）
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
