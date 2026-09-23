"""prod 迁移脚本：token 用量存储重构（auth_users JSON 列 → token_usages 表）。

四步幂等：
  1. 建 token_usages 表（按租户/用户/日期/模型一行，ODKU 原子累加）
  2. 删除 auth_users.token_usage JSON 列（历史数据丢弃，不迁移）
  3. 权限 seed：INSERT auth_permissions 的 usage:enterprise + 给存量
     owner/admin（持有任一非 :read scope 的角色）补 auth_role_permissions
  4. verify：表存在 + 列已删 + 权限行存在 + 授权角色数 > 0

为什么权限要在此 seed：upsert_permissions() 只在建企业/建角色/改角色时执行，
lifespan 无全局 seed；鉴权 scopes 来自 JWT 快照——存量角色不补授权，
老管理员永远拿不到新 scope（且补完后用户需**重新登录**才生效）。

用法：
    uv run python -m app.agent.defense.migrations.add_token_usages_table            # dry-run
    uv run python -m app.agent.defense.migrations.add_token_usages_table --apply    # 真正执行

回滚（手动）：
    DROP TABLE token_usages;
    ALTER TABLE auth_users ADD COLUMN token_usage JSON NULL AFTER preferences;
    DELETE rp FROM auth_role_permissions rp JOIN auth_permissions p ON p.id = rp.permission_id
             WHERE p.scope = 'usage:enterprise';
    DELETE FROM auth_permissions WHERE scope = 'usage:enterprise';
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

_SCOPE = "usage:enterprise"

_DDL = """
CREATE TABLE token_usages (
  id            BIGINT NOT NULL AUTO_INCREMENT,
  enterprise_id BIGINT NOT NULL,
  user_id       BIGINT NOT NULL,
  stat_date     DATE   NOT NULL,
  model_name    VARCHAR(128) NOT NULL,
  input_tokens  BIGINT NOT NULL DEFAULT 0,
  output_tokens BIGINT NOT NULL DEFAULT 0,
  total_tokens  BIGINT NOT NULL DEFAULT 0,
  requests      BIGINT NOT NULL DEFAULT 0,
  last_used_at  DATETIME NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_token_usages_eid_uid_date_model (enterprise_id, user_id, stat_date, model_name),
  INDEX ix_token_usages_eid_date (enterprise_id, stat_date),
  CONSTRAINT ck_token_usages_eid_positive CHECK (enterprise_id > 0),
  CONSTRAINT ck_token_usages_tokens_nonneg CHECK (
      input_tokens >= 0 AND output_tokens >= 0 AND total_tokens >= 0 AND requests >= 0)
) CHARSET=utf8mb4
"""


# ============ 探测函数 ============
async def _table_exists(s, table: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": table},
    )
    return int(rows.scalar() or 0) > 0


async def _column_exists(s, table: str, column: str) -> bool:
    rows = await s.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return int(rows.scalar() or 0) > 0


async def _permission_id(s) -> int | None:
    rows = await s.execute(
        text("SELECT id FROM auth_permissions WHERE scope = :s"), {"s": _SCOPE}
    )
    return rows.scalar()


# ============ 步骤 ============
async def _step_create_table(s, apply: bool) -> None:
    if await _table_exists(s, "token_usages"):
        logger.info("[skip] token_usages 表已存在")
        return
    logger.info("[token_usages] 准备建表（按租户/用户/日期/模型一行）")
    if apply:
        await s.execute(text(_DDL))


async def _step_drop_json_column(s, apply: bool) -> None:
    """删 auth_users.token_usage JSON 列——历史数据按决策直接丢弃。"""
    if not await _column_exists(s, "auth_users", "token_usage"):
        logger.info("[skip] auth_users.token_usage 列已不存在")
        return
    logger.info("[token_usages] 准备删除 auth_users.token_usage JSON 列（数据丢弃）")
    if apply:
        await s.execute(text("ALTER TABLE auth_users DROP COLUMN token_usage"))


async def _step_seed_permission(s, apply: bool) -> None:
    """usage:enterprise 权限 seed + 给存量 owner/admin 角色补授权。

    授权目标 = 当前持有任一非 `:read` 后缀 scope 的角色（等价 owner/admin
    模板，且覆盖自定义管理角色；member 只持 *:read 天然不命中）。
    """
    if await _permission_id(s) is not None:
        logger.info("[skip] auth_permissions 已存在 %s", _SCOPE)
    else:
        logger.info("[token_usages] 准备插入权限 %s", _SCOPE)
        if apply:
            await s.execute(
                text(
                    "INSERT INTO auth_permissions (scope, resource, action, description) "
                    "VALUES (:s, 'usage', 'enterprise', '查看企业级模型用量统计')"
                ),
                {"s": _SCOPE},
            )

    pid = await _permission_id(s)
    if pid is None:  # dry-run：行尚未插入，无法继续授权，仅提示
        logger.info("[dry-run] apply 后将给持有非 :read scope 的角色补授权")
        return

    # 已授权的角色集 → 跳过（幂等）
    granted = {
        int(r[0])
        for r in (
            await s.execute(
                text("SELECT role_id FROM auth_role_permissions WHERE permission_id = :p"),
                {"p": pid},
            )
        ).fetchall()
    }
    # 持有任一非 :read scope 的角色（owner/admin/自定义管理角色）。
    # LIKE 模式必须走绑定参数：text() 会把裸 '%:read' 里的 :read 当绑定参数解析
    admin_like = [
        int(r[0])
        for r in (
            await s.execute(
                text(
                    "SELECT DISTINCT rp.role_id FROM auth_role_permissions rp "
                    "JOIN auth_permissions pp ON pp.id = rp.permission_id "
                    "WHERE pp.scope NOT LIKE :pat"
                ),
                {"pat": "%:read"},
            )
        ).fetchall()
    ]
    targets = [rid for rid in admin_like if rid not in granted]
    if not targets:
        logger.info("[skip] 无需补授权（已授权或无管理角色）")
        return
    logger.info("[token_usages] 准备给 %d 个管理角色补授权 %s", len(targets), _SCOPE)
    if apply:
        for rid in targets:
            await s.execute(
                text(
                    "INSERT INTO auth_role_permissions (role_id, permission_id) "
                    "VALUES (:r, :p)"
                ),
                {"r": rid, "p": pid},
            )


async def _verify(s) -> None:
    assert await _table_exists(s, "token_usages"), "token_usages 表不存在"
    assert not await _column_exists(s, "auth_users", "token_usage"), \
        "auth_users.token_usage 列未删除"
    pid = await _permission_id(s)
    assert pid is not None, f"auth_permissions 缺 {_SCOPE}"
    total_roles = int(
        (
            await s.execute(text("SELECT COUNT(*) FROM auth_roles"))
        ).scalar()
        or 0
    )
    n = int(
        (
            await s.execute(
                text(
                    "SELECT COUNT(*) FROM auth_role_permissions WHERE permission_id = :p"
                ),
                {"p": pid},
            )
        ).scalar()
        or 0
    )
    # 空库（尚无任何角色）不视为失败；有角色却零授权才是异常
    if total_roles > 0:
        assert n > 0, f"{_SCOPE} 无任何角色持有（seed 步骤异常）"
    logger.info(
        "verify OK：token_usages 就位 / JSON 列已删 / %s 已授权 %d 角色（库内角色 %d）",
        _SCOPE, n, total_roles,
    )
    logger.info("提示：存量用户需重新登录，新 scope 才会进入 JWT")


# ============ main ============
async def _main(apply: bool) -> int:
    logger.info("mode: %s", "APPLY" if apply else "DRY-RUN")
    try:
        async with async_session_factory() as s:
            async with s.begin():
                await _step_create_table(s, apply)
            async with s.begin():
                await _step_drop_json_column(s, apply)
            async with s.begin():
                await _step_seed_permission(s, apply)
            # verify 只在 apply 后跑（dry-run 下步骤未执行，断言必然失败）
            if apply:
                async with s.begin():
                    await _verify(s)
        logger.info("done")
        return 0
    finally:
        # 同一 event loop 内 dispose，避免 Windows asyncio "Event loop is closed"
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
