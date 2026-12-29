"""prod 迁移脚本：DROP TABLE agent_tasks（6.4 退役收尾，物理删表）。

背景：6.4 修订（2026-12-23）任务链归一 situation_cards（task_id 落卡行），
agent_tasks 的 ORM / DAO / 旧迁移文件已全部删除，当时决策「DB 表残留不
drop（同 defense_* 惯例）」。本脚本推翻该决策：表内 3 行均为旧 e2e 测试
残留，无保留价值，DROP 丢弃（数据不可恢复；回滚须按历史 add_agent_tasks
DDL 手工重建表结构）。

用法：
    uv run python -m app.migrations.drop_agent_tasks            # dry-run
    uv run python -m app.migrations.drop_agent_tasks --apply    # 真正执行

幂等：表不存在时 [skip] 直接通过，重复执行安全。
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

_TABLE = "agent_tasks"


async def _table_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": _TABLE},
    )
    return int(rows.scalar() or 0) > 0


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                if not await _table_exists(s):
                    logger.info("[skip] 表 %s 不存在（可能已删除）", _TABLE)
                else:
                    logger.info("[drop] 准备删除表 %s（表内数据一并丢弃）", _TABLE)
                    if apply:
                        await s.execute(text(f"DROP TABLE {_TABLE}"))
        if apply:
            async with async_session_factory() as s:
                async with s.begin():
                    assert not await _table_exists(s), f"表 {_TABLE} 仍存在"
            logger.info("verify OK：%s 已删除", _TABLE)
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
    parser.add_argument("--dry-run", action="store_true", help="仅打印（默认）")
    args = parser.parse_args()
    try:
        return asyncio.run(_main(apply=args.apply))
    except SQLAlchemyError as e:
        logger.exception("SQL error: %s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
