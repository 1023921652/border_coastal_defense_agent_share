"""prod 一次性迁移脚本：mineru_categories 加 (enterprise_id, name) 唯一约束。

背景：
    旧 schema 仅 (enterprise_id, code) 唯一；code 缺省时自动生成随机
    cat_<hex8> 永不碰撞，导致同企业内可创建同名知识库（bug）。
    新代码（models.py ux_mineru_cat_eid_name）已加约束，dev 模式 create_all
    自动生效；prod 存量表需本脚本补建唯一键。

流程：
    1. information_schema 探测 ux_mineru_cat_eid_name 已存在 → 跳过（幂等）
    2. 检测存量同名冲突（GROUP BY enterprise_id, name HAVING COUNT(*) > 1）
       - dry-run：报告冲突企业/名称/数量
       - --apply：有冲突 → exit 2 拒绝（先人工改名再重跑；军事数据不擅动）
    3. 无冲突 → ALTER TABLE mineru_categories ADD UNIQUE KEY

用法：
    uv run python -m app.agent.rag.mineru_rag.migrations.add_category_name_unique            # dry-run
    uv run python -m app.agent.rag.mineru_rag.migrations.add_category_name_unique --apply    # 执行

幂等性：脚本可重跑；约束已存在时直接跳过。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

_CONSTRAINT_NAME = "ux_mineru_cat_eid_name"
_TABLE = "mineru_categories"


async def _constraint_exists(conn) -> bool:
    r = await conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() "
            "AND table_name = :t AND index_name = :idx"
        ),
        {"t": _TABLE, "idx": _CONSTRAINT_NAME},
    )
    return (r.scalar() or 0) > 0


async def _find_name_conflicts(conn) -> list[dict]:
    """同企业内 name 出现 ≥2 次的分组（潜在含前后空白差异，一并按 DB collation 判定）。"""
    r = await conn.execute(
        text(
            "SELECT enterprise_id, name, COUNT(*) AS cnt "
            f"FROM {_TABLE} "
            "GROUP BY enterprise_id, name HAVING COUNT(*) > 1 "
            "ORDER BY enterprise_id, name"
        )
    )
    return [dict(row) for row in r.mappings().all()]


async def _run(apply: bool) -> int:
    async with async_session_factory() as s:
        # s.begin() 返回 AsyncSessionTransaction（无 execute）——一律用 session 本身
        async with s.begin():
            # 表存在性
            r = await s.execute(
                text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = DATABASE() AND table_name = :t"
                ),
                {"t": _TABLE},
            )
            if r.scalar() != 1:
                logger.error("%s table not found; aborting", _TABLE)
                return 2

            # 幂等：约束已存在
            if await _constraint_exists(s):
                logger.info("unique key %s already exists; nothing to do", _CONSTRAINT_NAME)
                return 0

            # 存量冲突检测
            conflicts = await _find_name_conflicts(s)
            if conflicts:
                logger.error(
                    "found %d duplicate name group(s); resolve manually before --apply:",
                    len(conflicts),
                )
                for c in conflicts:
                    logger.error(
                        "  enterprise_id=%s name=%r count=%d",
                        c["enterprise_id"], c["name"], int(c["cnt"]),
                    )
                logger.error("提示：在用户空间手动重命名重复知识库后重跑本脚本")
                return 2

            if not apply:
                logger.info(
                    "[dry-run] no conflicts; would run: "
                    "ALTER TABLE %s ADD UNIQUE KEY %s (enterprise_id, name)",
                    _TABLE, _CONSTRAINT_NAME,
                )
                return 0

            await s.execute(
                text(
                    f"ALTER TABLE {_TABLE} "
                    f"ADD UNIQUE KEY {_CONSTRAINT_NAME} (enterprise_id, name)"
                )
            )
            logger.info("added unique key %s (enterprise_id, name) on %s", _CONSTRAINT_NAME, _TABLE)
            return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="add (enterprise_id, name) unique key to mineru_categories"
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="真正执行迁移；不带此参数为 dry-run",
    )
    args = parser.parse_args()

    try:
        code = asyncio.run(_run(args.apply))
    except (SQLAlchemyError, RuntimeError) as e:
        logger.exception("migration aborted: %s", e)
        sys.exit(1)

    if not args.apply and code == 0:
        logger.info("dry-run 完成；确认无误后加 --apply 执行")
    sys.exit(code)


if __name__ == "__main__":
    main()
