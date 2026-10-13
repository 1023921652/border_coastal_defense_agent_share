"""prod 迁移脚本：创建 situation_cards 表（态势卡片存储 + 方案关联）。

dev 环境：lifespan 的 create_all 已禁用（v3 约定），dev 也走本脚本。

用法：
    uv run python -m app.migrations.add_situation_cards            # dry-run
    uv run python -m app.migrations.add_situation_cards --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE situation_cards;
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

async def _step_create_situation_cards(s, apply: bool) -> None:
    """建 situation_cards 表（一次 CREATE TABLE 含索引与约束）。"""
    if await _table_exists(s, "situation_cards"):
        logger.info("[skip] situation_cards 已存在")
        return

    ddl = """
    CREATE TABLE situation_cards (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        situation_id VARCHAR(16) NOT NULL,
        priority VARCHAR(8) NOT NULL,
        headline VARCHAR(128) NOT NULL,
        generated_at DATETIME NOT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        card_json JSON NOT NULL,
        coa_md TEXT NULL,
        coa_generated_at DATETIME NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uq_sitcard_sid (situation_id),
        KEY ix_sitcard_eid_created (enterprise_id, created_at),
        KEY ix_sitcard_eid_priority (enterprise_id, priority),
        CONSTRAINT ck_sitcard_priority CHECK (priority IN ('P0','P1','P2')),
        CONSTRAINT ck_sitcard_eid_positive CHECK (enterprise_id > 0)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[situation_cards] 准备建表（含 1 unique + 2 索引 + 2 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：表 + 索引 + 约束全部存在。"""
    assert await _table_exists(s, "situation_cards"), "situation_cards missing"
    for idx in ("uq_sitcard_sid", "ix_sitcard_eid_created", "ix_sitcard_eid_priority"):
        assert await _index_exists(s, "situation_cards", idx), f"index {idx} missing"
    for ck in ("ck_sitcard_priority", "ck_sitcard_eid_positive"):
        assert await _constraint_exists(s, "situation_cards", ck), f"CHECK {ck} missing"
    logger.info("verify OK：situation_cards 表/索引/约束全部就位")


# ============ main ============

async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_situation_cards(s, apply)
            # dry-run 不执行 DDL，表不存在，verify 只在 apply 后跑
            if apply:
                async with s.begin():
                    await _verify(s)
        logger.info("done")
        return 0
    finally:
        try:
            await engine.dispose()
        except Exception as e:  # noqa: BLE001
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
