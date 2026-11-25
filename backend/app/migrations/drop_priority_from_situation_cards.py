"""prod 迁移脚本：situation_cards 删除 priority 列（V1.0 契约残留清列）。

P0/P1/P2 定级已随 V1.0 契约全链退役（卡片 JSON 载荷/返回值/前端均无
priority），本迁移把 DB 层最后残留一并移除：
  1. CHECK 约束 ck_sitcard_priority（priority IN ('P0','P1','P2')）
  2. 索引 ix_sitcard_eid_priority（enterprise_id, priority）
  3. 列 priority VARCHAR(8) NOT NULL（应用侧靠写死 'P2' 占位续命）

删除顺序（先约束/索引后列）：MySQL 8.0.16+ 的 CHECK 引用被删列会拒绝
DROP COLUMN，索引含该列同理——逐对象独立事务 + 幂等跳过，二次执行全 [skip]。

部署顺序铁律（双向不兼容，必须停机窗口执行）：
  新代码 INSERT 不含 priority——列还在（NOT NULL 无默认）则写库全挂；
  先删列旧代码还在跑则 Unknown column。故：停 backend → 本脚本 --apply
  → 起新代码（单 pod 拓扑，无滚动发布窗口问题）。

用法：
    uv run python -m app.migrations.drop_priority_from_situation_cards            # dry-run
    uv run python -m app.migrations.drop_priority_from_situation_cards --apply    # 真正执行

回滚（手动，如需恢复旧版代码）：
    ALTER TABLE situation_cards
      ADD COLUMN priority VARCHAR(8) NOT NULL DEFAULT 'P2',
      ADD CHECK CONSTRAINT ck_sitcard_priority CHECK (priority IN ('P0','P1','P2')),
      ADD INDEX ix_sitcard_eid_priority (enterprise_id, priority);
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

_TABLE = "situation_cards"

# (对象类型, 对象名, DDL)。顺序敏感：CHECK → INDEX → COLUMN
_DROPS: tuple[tuple[str, str, str], ...] = (
    ("CHECK", "ck_sitcard_priority",
     f"ALTER TABLE {_TABLE} DROP CHECK ck_sitcard_priority"),
    ("INDEX", "ix_sitcard_eid_priority",
     f"ALTER TABLE {_TABLE} DROP INDEX ix_sitcard_eid_priority"),
    ("COLUMN", "priority",
     f"ALTER TABLE {_TABLE} DROP COLUMN priority"),
)


async def _column_exists(s, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": _TABLE, "c": column},
    )
    return int(rows.scalar() or 0) > 0


async def _index_exists(s, index: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = :t AND index_name = :i"
        ),
        {"t": _TABLE, "i": index},
    )
    return int(rows.scalar() or 0) > 0


async def _check_exists(s, constraint: str) -> bool:
    """MySQL 8.0.16+ 的 CHECK 约束登记在 table_constraints（table_schema
    需显式过滤——CONSTRAINT_TYPE 过滤下空 schema 会跨库误命中同名约束）。"""
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.table_constraints "
            "WHERE table_schema = DATABASE() AND table_name = :t "
            "AND constraint_type = 'CHECK' AND constraint_name = :c"
        ),
        {"t": _TABLE, "c": constraint},
    )
    return int(rows.scalar() or 0) > 0


async def _exists(s, kind: str, name: str) -> bool:
    if kind == "COLUMN":
        return await _column_exists(s, name)
    if kind == "INDEX":
        return await _index_exists(s, name)
    return await _check_exists(s, name)


async def _verify(s) -> None:
    for kind, name, _ddl in _DROPS:
        assert not await _exists(s, kind, name), \
            f"{_TABLE} 的 {kind} {name} 仍存在（删除未生效）"
    logger.info("verify OK：situation_cards 的 priority 列/索引/CHECK 已全部移除")


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        for kind, name, ddl in _DROPS:
            async with async_session_factory() as s:
                async with s.begin():
                    if not await _exists(s, kind, name):
                        logger.info("[skip] %s %s.%s 已不存在", kind, _TABLE, name)
                        continue
                    logger.info("[drop-priority] 准备删除 %s %s.%s", kind, _TABLE, name)
                    if apply:
                        await s.execute(text(ddl))
        if apply:
            async with async_session_factory() as s:
                async with s.begin():
                    await _verify(s)
        logger.info("done")
        return 0
    finally:
        # 同一 event loop 内 dispose，避免 Windows asyncio "Event loop is closed"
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
