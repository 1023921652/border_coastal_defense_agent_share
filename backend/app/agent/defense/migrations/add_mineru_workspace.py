"""prod 迁移脚本：Mineru Workspace 扩展（文件夹 + visibility + owner_user_id）。

dev 环境：lifespan 的 Base.metadata.create_all 自动处理（drop 旧表重启即可）。
prod 环境：手动执行此脚本。

变更内容：
1. CREATE TABLE mineru_folders（新表，self FK parent_folder_id + FK→mineru_categories CASCADE）
2. ALTER mineru_categories ADD COLUMN visibility/owner_user_id
3. ALTER mineru_documents ADD COLUMN visibility/owner_user_id/folder_id
4. 新增 3 个索引：ix_mineru_cat_eid_vis / ix_mineru_doc_eid_vis / ix_mineru_doc_eid_folder
5. 新增 3 个 CHECK：ck_mineru_cat_visibility_enum / ck_mineru_doc_visibility_enum / ck_mineru_folder_visibility_enum

用法：
    uv run python -m app.agent.defense.migrations.add_mineru_workspace            # dry-run
    uv run python -m app.agent.defense.migrations.add_mineru_workspace --apply    # 真正执行

幂等性：每步都先 information_schema 探测，已存在则跳过；可重跑。

回滚（手动）：
    ALTER TABLE mineru_documents DROP COLUMN folder_id, DROP COLUMN visibility, DROP COLUMN owner_user_id;
    ALTER TABLE mineru_categories DROP COLUMN visibility, DROP COLUMN owner_user_id;
    DROP TABLE mineru_folders;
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
async def _step_create_mineru_folders(s, apply: bool) -> None:
    """Step 1: 建 mineru_folders 表（self FK + CASCADE 到 categories）。"""
    if await _table_exists(s, "mineru_folders"):
        logger.info("[skip] mineru_folders 已存在")
        return

    ddl = """
    CREATE TABLE mineru_folders (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        category_id BIGINT NOT NULL,
        parent_folder_id BIGINT NULL,
        name VARCHAR(128) NOT NULL,
        sort_order INT NOT NULL DEFAULT 0,
        visibility VARCHAR(10) NOT NULL DEFAULT 'private',
        owner_user_id BIGINT NULL,
        created_by_user_id BIGINT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY ux_mineru_folder_eid_cat_parent_name
            (enterprise_id, category_id, parent_folder_id, name),
        KEY ix_mineru_folder_eid_cat_parent (enterprise_id, category_id, parent_folder_id),
        CONSTRAINT ck_mineru_folder_eid_pos CHECK (enterprise_id > 0),
        CONSTRAINT ck_mineru_folder_visibility_enum
            CHECK (visibility IN ('public','private')),
        CONSTRAINT fk_mineru_folder_category
            FOREIGN KEY (category_id) REFERENCES mineru_categories(id) ON DELETE CASCADE,
        CONSTRAINT fk_mineru_folder_parent
            FOREIGN KEY (parent_folder_id) REFERENCES mineru_folders(id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[mineru_folders] 准备建表（含 1 UQ + 1 IX + 2 CHECK + 2 FK）")
    if apply:
        await s.execute(text(ddl))


async def _step_add_category_columns(s, apply: bool) -> None:
    """Step 2: ALTER mineru_categories ADD visibility + owner_user_id。"""
    if not await _column_exists(s, "mineru_categories", "visibility"):
        logger.info("[mineru_categories] ADD COLUMN visibility VARCHAR(10) NOT NULL DEFAULT 'private'")
        if apply:
            await s.execute(text(
                "ALTER TABLE mineru_categories "
                "ADD COLUMN visibility VARCHAR(10) NOT NULL "
                "DEFAULT 'private' COMMENT 'public/private'"
            ))
    else:
        logger.info("[skip] mineru_categories.visibility 已存在")

    if not await _column_exists(s, "mineru_categories", "owner_user_id"):
        logger.info("[mineru_categories] ADD COLUMN owner_user_id BIGINT NULL")
        if apply:
            await s.execute(text(
                "ALTER TABLE mineru_categories "
                "ADD COLUMN owner_user_id BIGINT NULL "
                "COMMENT '所有者；private 时仅此 user 可见'"
            ))
    else:
        logger.info("[skip] mineru_categories.owner_user_id 已存在")


async def _step_add_document_columns(s, apply: bool) -> None:
    """Step 3: ALTER mineru_documents ADD visibility + owner_user_id + folder_id。"""
    cols = [
        ("visibility", "VARCHAR(10) NOT NULL DEFAULT 'private' COMMENT 'public/private'"),
        ("owner_user_id", "BIGINT NULL COMMENT '所有者；private 时仅此 user 可见'"),
        ("folder_id", "BIGINT NULL COMMENT '所属文件夹（删文件夹 SET NULL）'"),
    ]
    for col_name, col_def in cols:
        if not await _column_exists(s, "mineru_documents", col_name):
            logger.info("[mineru_documents] ADD COLUMN %s %s", col_name, col_def.split()[0])
            if apply:
                await s.execute(text(
                    f"ALTER TABLE mineru_documents ADD COLUMN {col_name} {col_def}"
                ))
        else:
            logger.info("[skip] mineru_documents.%s 已存在", col_name)


async def _folder_fk_exists(s) -> bool:
    """探测 mineru_documents.folder_id → mineru_folders.id 的 FK 是否已存在。

    dev 环境 SQLAlchemy naming_convention 自动生成 `fk_mineru_documents_folder_id_mineru_folders`，
    prod 迁移脚本用裸名 `fk_mineru_doc_folder`。按 referenced_table 名匹配兼容两种。
    """
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.referential_constraints "
            "WHERE constraint_schema = DATABASE() "
            "AND unique_constraint_schema = DATABASE() "
            "AND referenced_table_name = 'mineru_folders'"
        )
    )
    return int(rows.scalar() or 0) > 0


async def _step_add_folder_fk(s, apply: bool) -> None:
    """Step 4: ADD FK mineru_documents.folder_id → mineru_folders.id ON DELETE SET NULL。

    必须在 mineru_folders 表已建 + mineru_documents.folder_id 列已加 后执行。
    """
    fk_name = "fk_mineru_doc_folder"
    if await _folder_fk_exists(s):
        logger.info("[skip] FK mineru_documents.folder_id → mineru_folders.id 已存在")
        return
    logger.info("[mineru_documents] ADD CONSTRAINT %s (folder_id → mineru_folders.id SET NULL)", fk_name)
    if apply:
        await s.execute(text(
            "ALTER TABLE mineru_documents "
            "ADD CONSTRAINT fk_mineru_doc_folder "
            "FOREIGN KEY (folder_id) REFERENCES mineru_folders(id) ON DELETE SET NULL"
        ))


async def _step_add_indexes(s, apply: bool) -> None:
    """Step 5: ADD INDEX（幂等）。"""
    indexes = [
        ("mineru_categories", "ix_mineru_cat_eid_vis", "enterprise_id, visibility"),
        ("mineru_documents", "ix_mineru_doc_eid_vis", "enterprise_id, visibility"),
        ("mineru_documents", "ix_mineru_doc_eid_folder", "enterprise_id, folder_id"),
    ]
    for table, idx, cols in indexes:
        if await _index_exists(s, table, idx):
            logger.info("[skip] INDEX %s.%s 已存在", table, idx)
            continue
        logger.info("[%s] ADD INDEX %s (%s)", table, idx, cols)
        if apply:
            await s.execute(text(
                f"ALTER TABLE {table} ADD INDEX {idx} ({cols})"
            ))


async def _check_constraint_exists_by_suffix(s, table: str, suffix: str) -> bool:
    """按后缀模糊匹配 CHECK 约束名。

    dev 环境下 SQLAlchemy create_all 用 naming_convention 渲染约束名
    （ck_<table>_<constraint_name>，多一层 table 前缀），与迁移脚本里写的裸名
    （ck_<constraint_name>）不一致。这里用 LIKE 兼容两种命名。
    """
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.table_constraints "
            "WHERE table_schema = DATABASE() "
            "AND table_name = :t AND constraint_type = 'CHECK' "
            "AND constraint_name LIKE :p"
        ),
        {"t": table, "p": f"%{suffix}"},
    )
    return int(rows.scalar() or 0) > 0


async def _step_add_check_constraints(s, apply: bool) -> None:
    """Step 6: ADD CHECK visibility IN ('public','private')（幂等）。

    dev 环境 SQLAlchemy naming_convention 会给约束名加 table 前缀
    （ck_mineru_folders_ck_mineru_folder_visibility_enum），prod 迁移脚本用裸名
    （ck_mineru_folder_visibility_enum）。两者后缀唯一，用 LIKE 兼容。
    """
    checks = [
        ("mineru_categories", "ck_mineru_cat_visibility_enum"),
        ("mineru_documents", "ck_mineru_doc_visibility_enum"),
        ("mineru_folders", "ck_mineru_folder_visibility_enum"),
    ]
    for table, ck in checks:
        if await _check_constraint_exists_by_suffix(s, table, ck):
            logger.info("[skip] CHECK %s.*%s 已存在", table, ck)
            continue
        logger.info("[%s] ADD CONSTRAINT %s CHECK (visibility IN ('public','private'))", table, ck)
        if apply:
            await s.execute(text(
                f"ALTER TABLE {table} "
                f"ADD CONSTRAINT {ck} CHECK (visibility IN ('public','private'))"
            ))


async def _step_backfill_folder_visibility(s, apply: bool) -> None:
    """Step 7: 一次性回填 folder.visibility = category.visibility（继承语义）。

    新数据由 service.acreate_folder_workspace 强制写入继承值；
    历史数据（迁移前已存在的 folder）需此步回填，避免脏数据。
    """
    logger.info("[mineru_folders] UPDATE visibility = category.visibility（继承回填）")
    if apply:
        result = await s.execute(text(
            "UPDATE mineru_folders f "
            "JOIN mineru_categories c "
            "ON f.category_id = c.id AND f.enterprise_id = c.enterprise_id "
            "SET f.visibility = c.visibility, "
            "    f.owner_user_id = c.owner_user_id, "
            "    f.updated_at = NOW() "
            "WHERE f.visibility != c.visibility "
            "   OR (f.owner_user_id IS NULL AND c.owner_user_id IS NOT NULL) "
            "   OR (f.owner_user_id IS NOT NULL AND c.owner_user_id IS NULL)"
        ))
        logger.info("[mineru_folders] 回填影响行数: %d", result.rowcount or 0)


async def _verify(s) -> None:
    """迁移后核对：表 + 列 + 索引 + CHECK 全部就位。"""
    assert await _table_exists(s, "mineru_folders"), "mineru_folders missing"

    for col in ("visibility", "owner_user_id"):
        assert await _column_exists(s, "mineru_categories", col), \
            f"mineru_categories.{col} missing"
    for col in ("visibility", "owner_user_id", "folder_id"):
        assert await _column_exists(s, "mineru_documents", col), \
            f"mineru_documents.{col} missing"

    for table, idx in (
        ("mineru_categories", "ix_mineru_cat_eid_vis"),
        ("mineru_documents", "ix_mineru_doc_eid_vis"),
        ("mineru_documents", "ix_mineru_doc_eid_folder"),
        ("mineru_folders", "ix_mineru_folder_eid_cat_parent"),
    ):
        assert await _index_exists(s, table, idx), f"INDEX {table}.{idx} missing"

    for table, ck in (
        ("mineru_categories", "ck_mineru_cat_visibility_enum"),
        ("mineru_documents", "ck_mineru_doc_visibility_enum"),
        ("mineru_folders", "ck_mineru_folder_visibility_enum"),
    ):
        assert await _check_constraint_exists_by_suffix(s, table, ck), \
            f"CHECK {table}.{ck} missing"

    logger.info("verify OK：mineru_workspace 扩展全部就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            # DDL 隐式提交：每个 ALTER 走独立事务
            async with s.begin():
                await _step_create_mineru_folders(s, apply)
            async with s.begin():
                await _step_add_category_columns(s, apply)
            async with s.begin():
                await _step_add_document_columns(s, apply)
            async with s.begin():
                await _step_add_folder_fk(s, apply)
            async with s.begin():
                await _step_add_indexes(s, apply)
            async with s.begin():
                await _step_add_check_constraints(s, apply)
            async with s.begin():
                await _step_backfill_folder_visibility(s, apply)
            # verify 只读；dry-run 时跳过（约束尚未应用，必然失败）
            if apply:
                async with s.begin():
                    await _verify(s)
            else:
                logger.info("dry-run：跳过 verify（约束未应用，重跑 --apply 后再核对）")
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
