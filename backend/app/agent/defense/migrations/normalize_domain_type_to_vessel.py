"""prod 一次性迁移脚本：defense_zones + defense_devices 的 domain_type 'sea' → 'vessel'。

业务背景：
    项目历史遗留 domain_type 取值不一致 —— DefenseTarget.domain 已 vessel 化，
    DefenseDevice/DefenseZone.domain_type 仍是 sea。本次改造从源头统一为 vessel，
    消除跨表语义不一致。

    dev：lifespan Base.metadata.create_all 自动建新 schema（vessel）；
         旧库需 drop_all+create_all 一次。
    prod：跑本脚本（幂等）。

7 步幂等顺序：
    1. 查 information_schema 拿 defense_zones_domain_ck 现状
    2. 查 information_schema 拿 defense_devices_domain_ck 现状
    3. 若 zone CK 仍是旧 sea 形态 → DROP CONSTRAINT
    4. 若 device CK 仍是旧 sea 形态 → DROP CONSTRAINT
    5. UPDATE defense_zones SET domain_type='vessel' WHERE domain_type='sea'
    6. UPDATE defense_devices SET domain_type='vessel' WHERE domain_type='sea'
    7. 若 zone/device CK 不存在或已 drop → ADD CONSTRAINT 新 vessel 形态

幂等性：每步检查当前状态；CK 不存在/已存在均安全跳过；
       UPDATE 影响 0 行也安全（已是 vessel 的数据不动）。

用法：
    uv run python -m app.agent.defense.migrations.normalize_domain_type_to_vessel           # dry-run
    uv run python -m app.agent.defense.migrations.normalize_domain_type_to_vessel --apply   # 执行

风险：
    - CK 约束名在不同 MySQL 版本下可能被截断（57 字符限制）。本脚本按名查询，
      名不存在时打印 WARN 但继续（兼容已 drop 状态）。
    - domain_type='joint' 数据（仅 zone 表）不动；新 CK 仍允许 joint。
    - 短事务（< 1s），prod 跑可低峰期执行；InnoDB 行锁不阻塞读。

回滚（手动）：
    反向操作：DROP CONSTRAINT 新 vessel CK → UPDATE vessel→sea → ADD CONSTRAINT 旧 sea CK。
    一般不需要回滚（用户决策已统一 vessel）。
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)


# ============ 迁移规范 ============
ZONE_CK_NAME = "defense_zones_domain_ck"
DEVICE_CK_NAME = "defense_devices_domain_ck"

# 旧（sea）/新（vessel）CHECK 表达式
OLD_ZONE_CK = "domain_type IN ('border','sea','air','joint')"
NEW_ZONE_CK = "domain_type IN ('border','vessel','air','joint')"
OLD_DEVICE_CK = "domain_type IN ('border','sea','air')"
NEW_DEVICE_CK = "domain_type IN ('border','vessel','air')"


async def _get_check_constraint(session, table_name: str, ck_name: str) -> str | None:
    """从 information_schema 取当前 CK 表达式；不存在返 None。"""
    sql = text(
        """
        SELECT CHECK_CLAUSE
        FROM information_schema.CHECK_CONSTRAINTS
        WHERE CONSTRAINT_SCHEMA = DATABASE()
          AND CONSTRAINT_NAME = :name
        """
    )
    r = await session.execute(sql, {"name": ck_name})
    row = r.first()
    return row[0] if row else None


async def _count_rows_with_domain(session, table_name: str, value: str) -> int:
    """统计 table 中 domain_type == value 的行数。"""
    sql = text(
        f"SELECT COUNT(*) FROM {table_name} WHERE domain_type = :v"
    )
    r = await session.execute(sql, {"v": value})
    return int(r.scalar() or 0)


async def _run_step(session, sql_str: str, *, apply: bool, desc: str) -> None:
    """执行或打印 SQL，统一日志格式。"""
    if apply:
        logger.info("[APPLY] %s", desc)
        await session.execute(text(sql_str))
    else:
        logger.info("[DRY-RUN] %s", desc)
        logger.info("  SQL: %s", sql_str)


async def _migrate(*, apply: bool) -> None:
    """主迁移流程。"""
    logger.info("=" * 60)
    logger.info("normalize_domain_type_to_vessel: apply=%s", apply)
    logger.info("=" * 60)

    async with async_session_factory() as session:
        # 步骤 1-2：查现状（dry-run 也跑，便于显示影响面）
        zone_ck = await _get_check_constraint(session, "defense_zones", ZONE_CK_NAME)
        device_ck = await _get_check_constraint(session, "defense_devices", DEVICE_CK_NAME)
        zone_sea_count = await _count_rows_with_domain(session, "defense_zones", "sea")
        device_sea_count = await _count_rows_with_domain(session, "defense_devices", "sea")
        zone_vessel_count = await _count_rows_with_domain(session, "defense_zones", "vessel")
        device_vessel_count = await _count_rows_with_domain(session, "defense_devices", "vessel")

        logger.info("现状：")
        logger.info("  defense_zones.domain_ck = %s", zone_ck or "(不存在)")
        logger.info("  defense_devices.domain_ck = %s", device_ck or "(不存在)")
        logger.info("  defense_zones: sea=%d / vessel=%d", zone_sea_count, zone_vessel_count)
        logger.info("  defense_devices: sea=%d / vessel=%d", device_sea_count, device_vessel_count)

        # 步骤 3-4：DROP 旧 CK（仅当存在时；expression 字符串可能因 MySQL 版本微差，
        # 这里用"以 sea 字面量为判定"更稳健：CK 存在且含 'sea' → 旧）
        zone_ck_is_old = zone_ck and "'sea'" in zone_ck
        device_ck_is_old = device_ck and "'sea'" in device_ck

        if zone_ck_is_old:
            await _run_step(
                session,
                f"ALTER TABLE defense_zones DROP CONSTRAINT {ZONE_CK_NAME}",
                apply=apply,
                desc=f"DROP zone CK ({ZONE_CK_NAME})",
            )
        else:
            logger.info("zone CK 已是新形态或不存在，跳过 DROP")

        if device_ck_is_old:
            await _run_step(
                session,
                f"ALTER TABLE defense_devices DROP CONSTRAINT {DEVICE_CK_NAME}",
                apply=apply,
                desc=f"DROP device CK ({DEVICE_CK_NAME})",
            )
        else:
            logger.info("device CK 已是新形态或不存在，跳过 DROP")

        # 步骤 5-6：UPDATE 数据 sea → vessel
        if zone_sea_count > 0:
            await _run_step(
                session,
                "UPDATE defense_zones SET domain_type='vessel' WHERE domain_type='sea'",
                apply=apply,
                desc=f"UPDATE defense_zones sea→vessel（影响 {zone_sea_count} 行）",
            )
        else:
            logger.info("defense_zones 无 sea 行，跳过 UPDATE")

        if device_sea_count > 0:
            await _run_step(
                session,
                "UPDATE defense_devices SET domain_type='vessel' WHERE domain_type='sea'",
                apply=apply,
                desc=f"UPDATE defense_devices sea→vessel（影响 {device_sea_count} 行）",
            )
        else:
            logger.info("defense_devices 无 sea 行，跳过 UPDATE")

        # 步骤 7：ADD 新 CK（仅当 CK 当前不存在时；存在但已是新形态跳过）
        zone_ck_after = None
        device_ck_after = None
        if apply:
            # apply 模式下重新查（dry-run 模式下 DDL 未执行，跳过）
            zone_ck_after = await _get_check_constraint(session, "defense_zones", ZONE_CK_NAME)
            device_ck_after = await _get_check_constraint(session, "defense_devices", DEVICE_CK_NAME)

        zone_ck_needs_add = (zone_ck_is_old and apply) or (zone_ck is None)
        device_ck_needs_add = (device_ck_is_old and apply) or (device_ck is None)

        if zone_ck_needs_add:
            await _run_step(
                session,
                f"ALTER TABLE defense_zones ADD CONSTRAINT {ZONE_CK_NAME} "
                f"CHECK ({NEW_ZONE_CK})",
                apply=apply,
                desc=f"ADD zone CK ({ZONE_CK_NAME}) vessel 形态",
            )
        else:
            logger.info("zone CK 已存在且为新形态，跳过 ADD")

        if device_ck_needs_add:
            await _run_step(
                session,
                f"ALTER TABLE defense_devices ADD CONSTRAINT {DEVICE_CK_NAME} "
                f"CHECK ({NEW_DEVICE_CK})",
                apply=apply,
                desc=f"ADD device CK ({DEVICE_CK_NAME}) vessel 形态",
            )
        else:
            logger.info("device CK 已存在且为新形态，跳过 ADD")

        if apply:
            await session.commit()
            logger.info("=" * 60)
            logger.info("迁移完成（已 commit）")
            # 验证：重新查状态
            zone_ck_final = await _get_check_constraint(session, "defense_zones", ZONE_CK_NAME)
            device_ck_final = await _get_check_constraint(session, "defense_devices", DEVICE_CK_NAME)
            logger.info("最终：zone_ck=%s", zone_ck_final or "(缺失!)")
            logger.info("最终：device_ck=%s", device_ck_final or "(缺失!)")
            logger.info(
                "提示：如有需要，可重跑本脚本验证幂等性（应全为'跳过'）"
            )
        else:
            logger.info("=" * 60)
            logger.info("DRY-RUN 完成（未提交）。--apply 后才真正执行。")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Normalize domain_type from 'sea' to 'vessel' (defense_zones + defense_devices)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行迁移（默认 dry-run 仅打印）",
    )
    args = parser.parse_args()

    try:
        asyncio.run(_migrate(apply=args.apply))
    except SQLAlchemyError as e:
        logger.exception("迁移失败（DB 错误）：%s", e)
        raise SystemExit(2) from e
    except Exception as e:
        logger.exception("迁移失败（未知错误）： %s", e)
        raise SystemExit(1) from e


if __name__ == "__main__":
    main()
