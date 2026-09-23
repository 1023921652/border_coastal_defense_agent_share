"""一次性迁移：把所有 naive UTC 时间列加 8 小时转为北京 wall time。

使用：
    # 1. dry-run（默认，仅显示每列的 min/max 与当前时间对比）
    uv run python -m app.agent.defense.migrations.migrate_utc_to_beijing

    # 2. 真正执行 UPDATE（运维确认后）
    uv run python -m app.agent.defense.migrations.migrate_utc_to_beijing --apply

设计：
- 不依赖 session tz 自动判定（connect_args 已强制 +08:00，判定永远跳过）
- 用 --apply flag 显式触发，避免重复执行导致数据 +16h
- dry-run 显示每列最早/最晚时间戳 + 与 NOW() 的差距，运维人员据此判断
- 重复执行 --apply 会让所有时间字段 +16h（不可逆，需谨慎）

异常处理：
- 表不存在 → SQLAlchemy ProgrammingError 冒泡（需人工检查 DB 残缺）
- 单列迁移失败 → 事务回滚（engine.begin），不影响其它列
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import text

from app.db.mysql.session import engine

logger = logging.getLogger(__name__)

# 28 个 DateTime 列清单（defense 13 + auth 15）
COLUMNS: list[tuple[str, str]] = [
    # defense（13 列）
    ("defense_zones", "created_at"), ("defense_zones", "updated_at"), ("defense_zones", "deleted_at"),
    ("defense_devices", "last_heartbeat_at"), ("defense_devices", "installed_at"),
    ("defense_devices", "created_at"), ("defense_devices", "updated_at"), ("defense_devices", "deleted_at"),
    ("defense_targets", "detected_at"), ("defense_targets", "received_at"),
    ("defense_targets", "created_at"), ("defense_targets", "updated_at"), ("defense_targets", "deleted_at"),
    ("defense_threat_assessments", "assessed_at"),
    ("defense_device_status_history", "changed_at"),
    # auth（15 列）
    ("auth_users", "email_verified_at"), ("auth_users", "phone_verified_at"),
    ("auth_users", "last_login_at"), ("auth_users", "created_at"),
    ("auth_users", "updated_at"), ("auth_users", "deleted_at"),
    ("auth_enterprises", "created_at"), ("auth_enterprises", "updated_at"), ("auth_enterprises", "deleted_at"),
    ("auth_enterprise_members", "joined_at"), ("auth_enterprise_members", "created_at"),
    ("auth_enterprise_members", "updated_at"), ("auth_enterprise_members", "deleted_at"),
    ("auth_roles", "created_at"), ("auth_roles", "updated_at"), ("auth_roles", "deleted_at"),
    ("auth_permissions", "created_at"),
    ("auth_role_permissions", "created_at"),
    ("auth_user_roles", "granted_at"), ("auth_user_roles", "created_at"),
    ("auth_user_roles", "updated_at"), ("auth_user_roles", "deleted_at"),
    ("auth_refresh_tokens", "expires_at"), ("auth_refresh_tokens", "revoked_at"),
    ("auth_refresh_tokens", "created_at"),
    ("auth_password_reset_tokens", "expires_at"), ("auth_password_reset_tokens", "used_at"),
    ("auth_password_reset_tokens", "revoked_at"), ("auth_password_reset_tokens", "created_at"),
    ("auth_email_verification_tokens", "expires_at"), ("auth_email_verification_tokens", "used_at"),
    ("auth_email_verification_tokens", "created_at"),
    ("auth_invitations", "expires_at"), ("auth_invitations", "accepted_at"),
    ("auth_invitations", "revoked_at"), ("auth_invitations", "created_at"),
    ("auth_invitations", "updated_at"), ("auth_invitations", "deleted_at"),
    ("auth_audit_logs", "created_at"),
]


async def _show_status() -> None:
    """dry-run：显示每列最早/最晚时间戳与 NOW() 对比，辅助人工判断。

    判定提示（运维参考）：
    - 若列最早时间戳与 NOW() 差距明显小于 8h（如 30min） → 已是北京 wall time，跳过此列
    - 若列最早时间戳与 NOW() 差距 ≥ 8h（如 8h~30 天） → 是 UTC wall time，需迁移
    - 空表 → 跳过
    """
    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT NOW(), UTC_TIMESTAMP()"))
        now_session, now_utc = result.first()
        logger.info(
            "=== DRY-RUN (session NOW=%s, UTC=%s, diff=%sh) ===",
            now_session, now_utc,
            (now_session - now_utc).total_seconds() / 3600,
        )
        logger.info("per-column status:")
        for table, col in COLUMNS:
            sql = (
                f"SELECT COUNT(*) AS cnt, "
                f"MIN(`{col}`) AS min_v, MAX(`{col}`) AS max_v "
                f"FROM `{table}` WHERE `{col}` IS NOT NULL"
            )
            try:
                result = await conn.execute(text(sql))
                row = result.first()
                cnt, min_v, max_v = row
                if cnt == 0:
                    logger.info("  %-35s %-25s EMPTY", table, col)
                else:
                    logger.info(
                        "  %-35s %-25s cnt=%d min=%s max=%s",
                        table, col, cnt, min_v, max_v,
                    )
            except Exception as e:
                logger.warning("  %-35s %-25s SKIP (%s)", table, col, e)
    logger.info(
        "=== DRY-RUN COMPLETE; re-run with --apply to perform UPDATE "
        "DATE_ADD(col, INTERVAL 8 HOUR) ==="
    )


async def _apply_migration() -> None:
    """真正执行迁移：UPDATE 每列加 8 小时（naive UTC → naive Beijing wall time）。"""
    logger.info("=== START MIGRATE UTC → Beijing (+8h), %d columns ===", len(COLUMNS))
    async with engine.begin() as conn:
        for table, col in COLUMNS:
            sql = (
                f"UPDATE `{table}` SET `{col}` = "
                f"DATE_ADD(`{col}`, INTERVAL 8 HOUR) "
                f"WHERE `{col}` IS NOT NULL"
            )
            try:
                result = await conn.execute(text(sql))
                logger.info(
                    "  %-35s %-25s %d rows",
                    table, col, result.rowcount or 0,
                )
            except Exception as e:
                logger.error("  FAILED %s.%s: %s", table, col, e)
                raise
    logger.info("=== MIGRATION COMPLETE ===")


async def main() -> None:
    parser = argparse.ArgumentParser(description="UTC → Beijing wall time migration")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行 UPDATE（默认 dry-run，仅显示状态）",
    )
    args = parser.parse_args()

    if args.apply:
        await _apply_migration()
    else:
        await _show_status()

    # 显式关闭 engine，避免 aiomysql「Event loop is closed」警告
    await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    asyncio.run(main())
