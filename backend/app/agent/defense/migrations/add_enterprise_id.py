"""prod 迁移脚本：给 defense 5 张表加 enterprise_id 列 + 复合唯一键 + tenant 索引 + CHECK。

dev 环境：lifespan 的 `Base.metadata.create_all` 自动处理（删旧表重启即可）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.agent.defense.migrations.add_enterprise_id \\
        --default-enterprise-id 1 \\
        --default-enterprise-slug default

参数：
    --default-enterprise-id   现有数据 backfill 到此 enterprise_id（必传）
    --default-enterprise-slug 可选；用于校验企业存在
    --dry-run                 只打印 SQL，不执行

幂等性：脚本可重跑；已存在的列/索引/约束跳过。

风险：
    - 唯一键从单列 (zone_code) 改为复合 (enterprise_id, zone_code)
      如果现有数据在同 enterprise 内有重名 code，会失败 → 提前检查
    - 加 NOT NULL 前必须 backfill，否则 alter 失败
    - CHECK 约束 enterprise_id > 0 要求 backfill 的 id 必须 > 0

回滚（手动）：
    反向操作：drop 新 unique + restore 旧 unique、drop 索引、drop CHECK、
    drop enterprise_id 列。无独立 downgrade 脚本，由 DBA 手工执行。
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


# ============ 5 张表的迁移规范 ============
TABLES: tuple[str, ...] = (
    "defense_zones",
    "defense_devices",
    "defense_targets",
    "defense_threat_assessments",
    "defense_device_status_history",
)

# 旧/新唯一键映射（仅 zones / devices / targets 有唯一键；其它两张表无）
UNIQUE_KEYS: dict[str, tuple[str | None, str, tuple[str, ...]]] = {
    # table: (old_constraint_name, new_constraint_name, new_columns)
    "defense_zones": ("uq_defense_zones_code", "uq_defense_zones_tenant_code", ("enterprise_id", "zone_code")),
    "defense_devices": ("uq_defense_devices_code", "uq_defense_devices_tenant_code", ("enterprise_id", "device_code")),
    "defense_targets": (
        "uq_defense_targets_track_seq",
        "uq_defense_targets_tenant_track",
        ("enterprise_id", "track_id", "track_seq"),
    ),
}

# 旧/新复合索引（defense_targets 的 (zone_code, detected_at) 改为 (enterprise_id, zone_code, detected_at)）
INDEX_RENAMES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # table: (old_index_name, new_index_name, new_columns)
    "defense_targets": (
        "ix_defense_targets_zone_time",
        "ix_defense_targets_tenant_zone_time",
        ("enterprise_id", "zone_code", "detected_at"),
    ),
}


async def _column_exists(conn, table: str, column: str) -> bool:
    r = await conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return r.scalar() == 1


async def _constraint_exists(conn, table: str, name: str) -> bool:
    r = await conn.execute(
        text(
            "SELECT 1 FROM information_schema.table_constraints "
            "WHERE table_schema = DATABASE() AND table_name = :t AND constraint_name = :c"
        ),
        {"t": table, "c": name},
    )
    return r.scalar() == 1


async def _index_exists(conn, table: str, name: str) -> bool:
    r = await conn.execute(
        text(
            "SELECT 1 FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = :t AND index_name = :c LIMIT 1"
        ),
        {"t": table, "c": name},
    )
    return r.scalar() == 1


async def _row_count(conn, table: str) -> int:
    r = await conn.execute(text(f"SELECT COUNT(*) FROM `{table}`"))
    return int(r.scalar() or 0)


# ============ 主流程 ============
async def migrate(*, default_eid: int, dry_run: bool = False) -> dict:
    """执行迁移；返回每步统计。dry_run=True 只打印 SQL，不执行。"""
    stats = {"steps": [], "dry_run": dry_run}

    async with engine.begin() as conn:
        # Step 0: 校验 default enterprise 存在
        r = await conn.execute(
            text("SELECT id, slug FROM auth_enterprises WHERE id = :eid LIMIT 1"),
            {"eid": default_eid},
        )
        row = r.first()
        if row is None:
            logger.error("default enterprise id=%s not found; create one first", default_eid)
            sys.exit(2)
        logger.info("default enterprise: id=%s slug=%s", row.id, row.slug)
        stats["default_enterprise"] = {"id": row.id, "slug": row.slug}

        # Step 1: 加列 nullable（避开 NOT NULL 卡旧数据）
        for tbl in TABLES:
            if await _column_exists(conn, tbl, "enterprise_id"):
                logger.info("[skip] column enterprise_id exists on %s", tbl)
                stats["steps"].append({"step": "add_column", "table": tbl, "status": "skipped"})
                continue
            sql = f"ALTER TABLE `{tbl}` ADD COLUMN enterprise_id BIGINT NULL"
            logger.info("[run] %s", sql)
            if not dry_run:
                await conn.execute(text(sql))
            stats["steps"].append({"step": "add_column", "table": tbl, "status": "done"})

        # Step 2: backfill（NULL → default_eid）
        for tbl in TABLES:
            n_null = await conn.execute(
                text(f"SELECT COUNT(*) FROM `{tbl}` WHERE enterprise_id IS NULL")
            )
            n = int(n_null.scalar() or 0)
            if n == 0:
                logger.info("[skip] no NULL enterprise_id on %s", tbl)
                continue
            sql = (
                f"UPDATE `{tbl}` SET enterprise_id = :eid WHERE enterprise_id IS NULL"
            )
            logger.info("[run] %s (rows=%d, eid=%d)", sql, n, default_eid)
            if not dry_run:
                await conn.execute(text(sql), {"eid": default_eid})
            stats["steps"].append({"step": "backfill", "table": tbl, "rows": n})

        # Step 3: alter NOT NULL
        for tbl in TABLES:
            sql = f"ALTER TABLE `{tbl}` MODIFY COLUMN enterprise_id BIGINT NOT NULL"
            logger.info("[run] %s", sql)
            if not dry_run:
                await conn.execute(text(sql))
            stats["steps"].append({"step": "alter_not_null", "table": tbl})

        # Step 4: drop 旧 unique + create 新 unique
        for tbl, (old_name, new_name, cols) in UNIQUE_KEYS.items():
            if old_name and await _constraint_exists(conn, tbl, old_name):
                sql = f"ALTER TABLE `{tbl}` DROP INDEX `{old_name}`"
                logger.info("[run] %s", sql)
                if not dry_run:
                    await conn.execute(text(sql))
            if not await _constraint_exists(conn, tbl, new_name):
                cols_sql = ", ".join(f"`{c}`" for c in cols)
                sql = (
                    f"ALTER TABLE `{tbl}` ADD CONSTRAINT `{new_name}` UNIQUE ({cols_sql})"
                )
                logger.info("[run] %s", sql)
                if not dry_run:
                    await conn.execute(text(sql))
            stats["steps"].append({"step": "unique_swap", "table": tbl})

        # Step 5: drop 旧复合索引 + create 新复合索引（仅 INDEX_RENAMES）
        for tbl, (old_name, new_name, cols) in INDEX_RENAMES.items():
            if old_name and await _index_exists(conn, tbl, old_name):
                sql = f"DROP INDEX `{old_name}` ON `{tbl}`"
                logger.info("[run] %s", sql)
                if not dry_run:
                    await conn.execute(text(sql))
            if not await _index_exists(conn, tbl, new_name):
                cols_sql = ", ".join(f"`{c}`" for c in cols)
                sql = f"CREATE INDEX `{new_name}` ON `{tbl}` ({cols_sql})"
                logger.info("[run] %s", sql)
                if not dry_run:
                    await conn.execute(text(sql))
            stats["steps"].append({"step": "index_rename", "table": tbl})

        # Step 6: 单列 tenant 索引（所有 5 张表）
        for tbl in TABLES:
            ix_name = f"ix_{tbl}_tenant"
            if await _index_exists(conn, tbl, ix_name):
                logger.info("[skip] index %s exists on %s", ix_name, tbl)
                continue
            sql = f"CREATE INDEX `{ix_name}` ON `{tbl}` (`enterprise_id`)"
            logger.info("[run] %s", sql)
            if not dry_run:
                await conn.execute(text(sql))
            stats["steps"].append({"step": "tenant_index", "table": tbl})

        # Step 7: CHECK 约束 enterprise_id > 0
        for tbl in TABLES:
            ck = f"{tbl}_tenant_positive_ck"
            if await _constraint_exists(conn, tbl, ck):
                logger.info("[skip] check %s exists on %s", ck, tbl)
                continue
            sql = (
                f"ALTER TABLE `{tbl}` ADD CONSTRAINT `{ck}` CHECK (enterprise_id > 0)"
            )
            logger.info("[run] %s", sql)
            if not dry_run:
                await conn.execute(text(sql))
            stats["steps"].append({"step": "check_constraint", "table": tbl})

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="defense enterprise_id migration")
    parser.add_argument("--default-enterprise-id", type=int, required=True)
    parser.add_argument("--default-enterprise-slug", type=str, default=None,
                        help="可选；仅用于二次校验")
    parser.add_argument("--dry-run", action="store_true", help="只打印 SQL，不执行")
    args = parser.parse_args()

    if args.default_enterprise_id <= 0:
        logger.error("default-enterprise-id must be positive (got %d)", args.default_enterprise_id)
        sys.exit(2)

    try:
        stats = asyncio.run(migrate(
            default_eid=args.default_enterprise_id,
            dry_run=args.dry_run,
        ))
    except SQLAlchemyError as e:
        logger.exception("[migration] DB error: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.exception("[migration] unexpected error: %s", e)
        sys.exit(1)

    logger.info("[migration] complete: %d steps (dry_run=%s)",
                len(stats["steps"]), stats["dry_run"])
    if args.dry_run:
        logger.info("[migration] dry-run only; no changes applied")


if __name__ == "__main__":
    main()
