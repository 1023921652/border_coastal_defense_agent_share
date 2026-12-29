"""prod 迁移脚本：situation_cards 加 task_id 列（agent_tasks 表退役，任务链归一卡上）。

接口文档 6.4 修订（2026-12-23）：指控下发任务时必调 /api/v1/agent/coa-post，
taskId 由指控生成——backend 按 situation_id 定位卡行更新 task_id 与
coa_override_json；任务终结与简报链路改按 task_id 查卡，简报回填卡的
report_md / report_generated_at 列。agent_tasks 表退役（后续已由
drop_agent_tasks 迁移物理删除，代码零引用）。

  1. task_id             最近下发的任务 id（指控侧生成；NULL=未下发）
  2. report_md           任务简报 markdown（兜底补列——旧迁移加过 DB 列）
  3. report_generated_at 简报最近一次生成时间（兜底补列）

task_id 为普通索引非唯一：同 taskId 重推同一 situation_id 幂等覆盖；
 ORDER BY id DESC LIMIT 1 取最新行兜底理论多行。

用法：
    uv run python -m app.migrations.add_task_id_to_situation_cards            # dry-run
    uv run python -m app.migrations.add_task_id_to_situation_cards --apply    # 真正执行

回滚（手动）：
    ALTER TABLE situation_cards DROP COLUMN task_id;
    DROP INDEX ix_situation_cards_task_id ON situation_cards;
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

_COLUMNS: tuple[tuple[str, str], ...] = (
    ("task_id", "VARCHAR(64) NULL COMMENT '最近下发的任务 id（指控侧生成；NULL=未下发）'"),
    # 兜底补列：ORM 重新读写 report 列，防 dev 老库没跑过 add_report_columns 迁移
    ("report_md", "TEXT NULL COMMENT '任务简报 markdown（NULL=未生成）'"),
    ("report_generated_at", "DATETIME NULL COMMENT '任务简报最近一次生成时间'"),
)

# 与 Base naming convention（ix_%(column_0_label)s）对齐，模型 index=True 同名
_INDEX_NAME = "ix_situation_cards_task_id"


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


async def _verify(s) -> None:
    for col, _ddl in _COLUMNS:
        assert await _column_exists(s, "situation_cards", col), f"situation_cards.{col} 不存在"
    assert await _index_exists(s, "situation_cards", _INDEX_NAME), f"索引 {_INDEX_NAME} 不存在"
    logger.info(
        "verify OK：situation_cards 三列+索引就位（%s + %s）",
        ", ".join(c for c, _ in _COLUMNS), _INDEX_NAME,
    )


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        for col, ddl in _COLUMNS:
            async with async_session_factory() as s:
                async with s.begin():
                    if await _column_exists(s, "situation_cards", col):
                        logger.info("[skip] situation_cards.%s 已存在", col)
                        continue
                    logger.info("[task-id] 准备加列 situation_cards.%s", col)
                    if apply:
                        await s.execute(
                            text(f"ALTER TABLE situation_cards ADD COLUMN {col} {ddl}")
                        )
        async with async_session_factory() as s:
            async with s.begin():
                if await _index_exists(s, "situation_cards", _INDEX_NAME):
                    logger.info("[skip] 索引 %s 已存在", _INDEX_NAME)
                else:
                    logger.info("[task-id] 准备建索引 %s", _INDEX_NAME)
                    if apply:
                        await s.execute(
                            text(f"CREATE INDEX {_INDEX_NAME} ON situation_cards (task_id)")
                        )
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
