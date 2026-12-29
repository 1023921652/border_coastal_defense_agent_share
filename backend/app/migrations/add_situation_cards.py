"""prod 迁移脚本：创建 situation_cards 表（态势卡片存储 + 方案关联）。

dev 环境：lifespan 的 create_all 已禁用（v3 约定），dev 也走本脚本。

用法：
    uv run python -m app.migrations.add_situation_cards            # dry-run
    uv run python -m app.migrations.add_situation_cards --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE，但做「ORM 列差集自愈」：对比现行 SituationCard
      ORM 列与 information_schema 实际列，缺失列逐个 ADD COLUMN（类型从 ORM
      编译，不手抄 DDL）。历史旧卷的表若早于某些列加入 models（如 coa_structured_json
      三列——全新库走 init_base_tables 直出全列，无任何增量迁移负责补存量表），
      跑本脚本即收敛，防 1054 Unknown column。
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE situation_cards;
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateColumn

from app.db.mysql.session import async_session_factory, engine
from app.situation.models import SituationCardRecord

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

async def _heal_missing_columns(s, apply: bool) -> None:
    """ORM 列差集自愈：存量表缺列（现行 models 有、表里没有）则 ADD COLUMN。

    类型经 CreateColumn 从 ORM 编译（MySQL 方言），列位置不指定（追加尾部）；
    现行缺失场景的列均可空或带 server_default，ADD COLUMN 无默认值兼容存量行。"""
    existing = set(await s.run_sync(lambda sync_s: {
        c["name"] for c in inspect(sync_s.get_bind()).get_columns("situation_cards")
    }))
    expected = SituationCardRecord.__table__.columns
    missing = [c for c in expected if c.name not in existing]
    if not missing:
        logger.info("[skip] situation_cards 已存在且列齐全")
        return
    for col in missing:
        col_ddl = str(CreateColumn(col).compile(dialect=engine.dialect))
        logger.info("[heal] situation_cards 缺列补齐：%s %s", col.name, col_ddl)
        if apply:
            await s.execute(
                text(f"ALTER TABLE situation_cards ADD COLUMN {col_ddl}")
            )
    if not apply:
        logger.info("dry-run：以上补列未执行")


async def _step_create_situation_cards(s, apply: bool) -> None:
    """建 situation_cards 表（一次 CREATE TABLE 含索引与约束）。"""
    if await _table_exists(s, "situation_cards"):
        await _heal_missing_columns(s, apply)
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
    """迁移后核对：表 + 索引 + 约束存在。

    ix_sitcard_eid_priority / ck_sitcard_priority 不作硬断言——priority 已随
    V1.0 契约退役（drop_priority_from_situation_cards 负责删）；全新库经
    init_base_tables 按现行 models 建表本就无此列此索引，旧库则随后续退役
    迁移移除。"""
    assert await _table_exists(s, "situation_cards"), "situation_cards missing"
    for idx in ("uq_sitcard_sid", "ix_sitcard_eid_created"):
        assert await _index_exists(s, "situation_cards", idx), f"index {idx} missing"
    assert await _constraint_exists(s, "situation_cards", "ck_sitcard_eid_positive"), (
        "CHECK ck_sitcard_eid_positive missing"
    )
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
