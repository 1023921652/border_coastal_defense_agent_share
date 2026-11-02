"""prod 迁移脚本：situation_cards 表加 3 列（方案结构化 + 指挥员修改后方案）。

新增列：
- coa_structured_json JSON NULL：operator PlanGenerationOutput 去 plan_text 的结构化
  快照（生成时同行回填，作为指挥员编辑 diff 对比的真相源）
- coa_override_json JSON NULL：指挥员修改后方案（同行覆盖；NULL=未修改）
- coa_override_at DATETIME NULL：修改后方案最近一次提交时刻

dev 环境：lifespan 的 Base.metadata.create_all 已禁用（v3 约定），dev 既有库
也需手动跑此脚本（或 drop_all + create_all 重启）。
prod 环境：手动执行此脚本。

用法：
    uv run python -m app.migrations.add_situation_coa_structured            # dry-run
    uv run python -m app.migrations.add_situation_coa_structured --apply    # 真正执行

幂等性：
    - 各列已存在 → 跳过 ALTER
    每步都先 information_schema 探测。

回滚（手动）：
    ALTER TABLE situation_cards
      DROP COLUMN coa_structured_json,
      DROP COLUMN coa_override_json,
      DROP COLUMN coa_override_at;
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
async def _column_exists(s, table: str, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return int(rows.scalar() or 0) > 0


# ============ 步骤 ============
async def _step_add_column(s, apply: bool, column: str, ddl_type: str) -> None:
    """situation_cards 加指定列（幂等：存在跳过）。"""
    if await _column_exists(s, "situation_cards", column):
        logger.info("[skip] situation_cards.%s 已存在", column)
        return
    ddl = f"ALTER TABLE situation_cards ADD COLUMN {column} {ddl_type}"
    logger.info("[%s] 准备加列：situation_cards.%s %s", column, column, ddl_type)
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：三列均存在。"""
    for col in ("coa_structured_json", "coa_override_json", "coa_override_at"):
        assert await _column_exists(s, "situation_cards", col), f"situation_cards.{col} missing"
    logger.info("verify OK：situation_cards 三列就位")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_add_column(s, apply, "coa_structured_json", "JSON NULL")
                await _step_add_column(s, apply, "coa_override_json", "JSON NULL")
                await _step_add_column(s, apply, "coa_override_at", "DATETIME NULL")
            # dry-run 不执行 DDL，列不存在，verify 只在 apply 后跑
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
