"""prod/容器全新库基础表初始化：create_all 只建缺失表（幂等）。

背景：lifespan 的 dev 模式 create_all 已禁用（app/core/lifespan.py 注释段），
迁移脚本清单只覆盖业务表的增量变更——auth 12 表等基础表在全新库上没有任何
建表入口（compose 起全新 MySQL 时 add_token_usages_table 查 auth_permissions
直接 1146）。本脚本把 lifespan 注释掉的建表逻辑一次性执行：

    uv run python -m app.migrations.init_base_tables            # dry-run（仅探测缺表）
    uv run python -m app.migrations.init_base_tables --apply    # 真正执行

语义：`Base.metadata.create_all` 内部逐表 IF NOT EXISTS——已存在的表（含
迁移脚本已加过列的表）原样保留，只补缺失表；**不做任何 ALTER/DROP**，
列级变更仍归各增量迁移脚本管（先跑本脚本再跑增量清单）。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import inspect

from app.db.mysql.base import Base
from app.db.mysql.session import engine

# 模型 import 清单镜像 app/core/lifespan.py 的 RBAC DB 引擎初始化段——
# 确保全部表元数据注册进 Base.metadata（新增模型须两处同步）
from app.auth import models  # noqa: F401
from app.chat import models as chat_models  # noqa: F401
from app.agent.rag.mineru_rag import models as mineru_rag_models  # noqa: F401
from app.notifications import models as notif_models  # noqa: F401
from app.agent.llm.token_usage import models as token_usage_models  # noqa: F401
from app.situation import models as situation_models  # noqa: F401
from app.trace import models as trace_models  # noqa: F401

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


async def _main(apply: bool) -> int:
    try:
        async with engine.connect() as conn:
            existing = await conn.run_sync(
                lambda c: set(inspect(c).get_table_names())
            )
        all_tables = set(Base.metadata.tables.keys())
        missing = sorted(all_tables - existing)
        if not missing:
            logger.info("verify OK：基础表全部就位（共 %d 张），无需初始化", len(all_tables))
            return 0
        logger.info(
            "mode: %s，缺失基础表 %d 张：%s",
            "APPLY" if apply else "DRY-RUN",
            len(missing),
            ", ".join(missing),
        )
        if apply:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            logger.info("create_all 完成（已存在的表原样保留，只补缺失表）")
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
    args = parser.parse_args()
    return asyncio.run(_main(apply=args.apply))


if __name__ == "__main__":
    sys.exit(main())
