"""prod 迁移脚本：situation_cards 加任务简报与专家评审四列。

任务终结闭环（指控通知任务完成 → 拉执行日志 → 文书与报告生成智能体 →
简报推送指挥端 → 专家打分纠错回传）的持久化支撑：
  1. report_md            任务简报 markdown（文书与报告生成智能体产出）
  2. report_generated_at  简报最近一次生成时间
  3. expert_review        专家评审 JSON（score/annotations/comment 等）
  4. expert_reviewed_at   评审最近一次提交时刻

四列均可空、与态势同行（后写赢），槽位被新态势顶替时由 save_card upsert
置空（旧简报/评审不得串到新态势）。

用法：
    uv run python -m app.migrations.add_report_columns_to_situation_cards            # dry-run
    uv run python -m app.migrations.add_report_columns_to_situation_cards --apply    # 真正执行

回滚（手动）：
    ALTER TABLE situation_cards
      DROP COLUMN report_md, DROP COLUMN report_generated_at,
      DROP COLUMN expert_review, DROP COLUMN expert_reviewed_at;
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
    ("report_md", "TEXT NULL COMMENT '任务简报 markdown（NULL=未生成）'"),
    ("report_generated_at", "DATETIME NULL COMMENT '任务简报最近一次生成时间'"),
    ("expert_review", "JSON NULL COMMENT '专家评审（score/annotations/comment；NULL=未评审）'"),
    ("expert_reviewed_at", "DATETIME NULL COMMENT '专家评审最近一次提交时刻'"),
)


async def _column_exists(s, table: str, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return int(rows.scalar() or 0) > 0


async def _verify(s) -> None:
    for col, _ddl in _COLUMNS:
        assert await _column_exists(s, "situation_cards", col), f"situation_cards.{col} 不存在"
    logger.info("verify OK：situation_cards 四列就位（%s）", ", ".join(c for c, _ in _COLUMNS))


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        for col, ddl in _COLUMNS:
            async with async_session_factory() as s:
                async with s.begin():
                    if await _column_exists(s, "situation_cards", col):
                        logger.info("[skip] situation_cards.%s 已存在", col)
                        continue
                    logger.info("[report-cols] 准备加列 situation_cards.%s", col)
                    if apply:
                        await s.execute(
                            text(f"ALTER TABLE situation_cards ADD COLUMN {col} {ddl}")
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
