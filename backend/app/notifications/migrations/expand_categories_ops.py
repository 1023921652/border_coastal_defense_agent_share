"""prod 迁移脚本：扩展 notifications.category CHECK 约束到 6 类（新增 'ops'）。

背景：
    旧约束：category IN ('auth','workspace','chat','document','system')
    新约束：category IN ('auth','workspace','chat','document','system','ops')

    'ops' 承载运维通知（基础设施 MySQL/Milvus/MinerU/Redis 异常 + 后端 500），
    前端消息中心「运维」tab 专查；用户消息三 tab（全部/未读/严重）默认排除。
    无论当前库处于 2 类旧版还是 5 类版，本脚本一律升级到 6 类版。

dev 环境（注意）：
    lifespan 的 Base.metadata.create_all 已注释掉（不会重建已存在表），
    必须手动跑此脚本更新 CHECK。

prod 环境：
    手动执行此脚本。

用法：
    uv run python -m app.notifications.migrations.expand_categories_ops            # dry-run
    uv run python -m app.notifications.migrations.expand_categories_ops --apply    # 真正执行

幂等性：
    - 探测现有 CHECK 的 DEFINITION 是否已含 'ops' → 已是新版跳过
    - 未含 → DROP 旧 CHECK + ADD 新 CHECK

回滚（手动）：
    ALTER TABLE notifications DROP CHECK ck_notif_category;
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notif_category
      CHECK (category IN ('auth','workspace','chat','document','system'));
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


CONSTRAINT_NAME = "ck_notif_category"
NEW_CHECK_VALUES = "('auth','workspace','chat','document','system','ops')"


async def _table_exists(s) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'notifications'"
        ),
    )
    return int(rows.scalar() or 0) > 0


async def _find_category_check(s) -> tuple[str, str] | None:
    """定位 notifications 表上针对 category 列的 CHECK。

    约束名不能硬编码——naming_convention 会给显式名再包表名前缀
    （实际名如 ck_notifications_ck_notif_category）。按 check_clause
    内容含 "category" 探测（eid/severity/status 等 CHECK 子句不含该词，
    可唯一定位）。返回 (constraint_name, check_clause_lower) 或 None。
    """
    rows = await s.execute(
        text(
            # check_constraints 表无 table_schema 列（只有 constraint_schema），
            # JOIN 须按 constraint_schema 关联——table_constraints 两列都有
            "SELECT tc.constraint_name, cc.check_clause "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.check_constraints cc "
            "  ON cc.constraint_name = tc.constraint_name "
            "  AND cc.constraint_schema = tc.constraint_schema "
            "WHERE tc.table_schema = DATABASE() "
            "  AND tc.table_name = 'notifications' "
            "  AND tc.constraint_type = 'CHECK'"
        ),
    )
    for name, clause in rows:
        cl = (clause or "").lower()
        if "category" in cl:
            return str(name), cl
    return None


async def _verify(s, *, is_new: bool) -> None:
    """迁移后核对。"""
    found = await _find_category_check(s)
    if found is None:
        logger.warning("verify：未探测到 category CHECK（请人工 SHOW CREATE TABLE 核对）")
        return
    name, clause = found
    if is_new:
        assert "ops" in clause, f"new CHECK definition missing 'ops': {clause!r}"
    logger.info("verify OK：%s = %s", name, clause.strip())


async def _step_upgrade(s, apply: bool) -> str:
    """DROP 旧 CHECK + ADD 新 CHECK；返回 'applied' / 'skipped' / 'dry_run'。"""
    if not await _table_exists(s):
        logger.warning("[skip] notifications 表不存在，请先建表")
        return "skipped"

    found = await _find_category_check(s)
    if found is None:
        logger.warning(
            "[skip] 当前 DB 无 category CHECK（可能 MySQL 版本旧或已手动删过）；仅 ADD 新约束",
        )
        if apply:
            await s.execute(text(
                f"ALTER TABLE notifications "
                f"ADD CONSTRAINT {CONSTRAINT_NAME} "
                f"CHECK (category IN {NEW_CHECK_VALUES})"
            ))
        return "applied"

    name, current = found
    if "ops" in current:
        logger.info("[skip] %s 已是新约束（含 ops）", name)
        return "skipped"

    logger.info("[upgrade] %s: %r → 6 类新版（含 ops）", name, current)
    if not apply:
        return "dry_run"

    # MySQL 8.0+：DROP CHECK + ADD CHECK 沿用探测到的原约束名（保持命名约定一致）
    await s.execute(text(f"ALTER TABLE notifications DROP CHECK {name}"))
    await s.execute(text(
        f"ALTER TABLE notifications "
        f"ADD CONSTRAINT {name} "
        f"CHECK (category IN {NEW_CHECK_VALUES})"
    ))
    return "applied"


async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                result = await _step_upgrade(s, apply)
        async with async_session_factory() as s:
            async with s.begin():
                await _verify(s, is_new=(result == "applied"))
        logger.info("done: %s", result)
        return 0
    finally:
        try:
            await engine.dispose()
        except Exception as e:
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
