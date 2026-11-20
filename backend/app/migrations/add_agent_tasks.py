"""prod 迁移脚本：创建 agent_tasks 表（V1.0 6.4 任务链：指控下发任务 → 简报回填）。

dev 环境：lifespan 的 create_all 已禁用（v3 约定），dev 也走本脚本。

用法:
    uv run python -m app.migrations.add_agent_tasks            # dry-run
    uv run python -m app.migrations.add_agent_tasks --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE agent_tasks;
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

async def _step_create_agent_tasks(s, apply: bool) -> None:
    """建 agent_tasks 表（一次 CREATE TABLE 含索引与约束）。"""
    if await _table_exists(s, "agent_tasks"):
        logger.info("[skip] agent_tasks 已存在")
        return

    ddl = """
    CREATE TABLE agent_tasks (
        id BIGINT NOT NULL AUTO_INCREMENT,
        enterprise_id BIGINT NOT NULL,
        task_id VARCHAR(64) NOT NULL,
        situation_id VARCHAR(16) NOT NULL,
        plan_json JSON NOT NULL,
        create_time DATETIME NOT NULL,
        report_md TEXT NULL,
        report_at DATETIME NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY uq_agent_task_tid (task_id),
        KEY ix_agent_task_sid (situation_id),
        CONSTRAINT ck_agent_task_eid_positive CHECK (enterprise_id > 0)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[agent_tasks] 准备建表（含 1 unique + 1 索引 + 1 CHECK）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：表 + 索引 + 约束全部存在。"""
    assert await _table_exists(s, "agent_tasks"), "agent_tasks missing"
    for idx in ("uq_agent_task_tid", "ix_agent_task_sid"):
        assert await _index_exists(s, "agent_tasks", idx), f"index {idx} missing"
    assert await _constraint_exists(s, "agent_tasks", "ck_agent_task_eid_positive"), (
        "CHECK ck_agent_task_eid_positive missing"
    )
    logger.info("verify OK：agent_tasks 表/索引/约束全部就位")


# ============ main ============

async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_agent_tasks(s, apply)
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
