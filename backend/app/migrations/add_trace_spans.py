"""prod 迁移脚本：创建 trace_spans 表（全链路 Trace span 持久化，见 app/trace/）。

dev 环境：lifespan 的 create_all 已禁用（v3 约定），dev 也走本脚本。

用法：
    uv run python -m app.migrations.add_trace_spans            # dry-run
    uv run python -m app.migrations.add_trace_spans --apply    # 真正执行

幂等性：
    - 表已存在 → 跳过 CREATE
    每步都先 information_schema 探测。

回滚（手动）：
    DROP TABLE trace_spans;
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


# ============ 步骤 ============

async def _step_create_trace_spans(s, apply: bool) -> None:
    """建 trace_spans 表（一次 CREATE TABLE 含索引）。"""
    if await _table_exists(s, "trace_spans"):
        logger.info("[skip] trace_spans 已存在")
        return

    ddl = """
    CREATE TABLE trace_spans (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        trace_id VARCHAR(64) NULL,
        stage_no TINYINT UNSIGNED NOT NULL,
        agent VARCHAR(16) NOT NULL,
        interface VARCHAR(48) NOT NULL,
        name VARCHAR(96) NOT NULL,
        target_id VARCHAR(32) NULL,
        task_id VARCHAR(16) NULL,
        ok TINYINT(1) NOT NULL DEFAULT 1,
        duration_ms INT UNSIGNED NULL,
        input_summary VARCHAR(384) NULL,
        output_summary VARCHAR(384) NULL,
        payload_json JSON NULL,
        error_text VARCHAR(600) NULL,
        ts DATETIME NOT NULL,
        enterprise_id BIGINT UNSIGNED NOT NULL,
        PRIMARY KEY (id),
        KEY idx_trace (trace_id, id),
        KEY idx_ts (ts),
        KEY idx_agent_id (agent, id),
        KEY idx_target (target_id, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
    """
    logger.info("[trace_spans] 准备建表（含 4 索引）")
    if apply:
        await s.execute(text(ddl))


async def _verify(s) -> None:
    """迁移后核对：表 + 索引全部存在。"""
    assert await _table_exists(s, "trace_spans"), "trace_spans missing"
    for idx in ("idx_trace", "idx_ts", "idx_agent_id", "idx_target"):
        assert await _index_exists(s, "trace_spans", idx), f"index {idx} missing"
    logger.info("verify OK：trace_spans 表/索引全部就位")


# ============ main ============

async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_trace_spans(s, apply)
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
