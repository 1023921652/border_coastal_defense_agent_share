"""异步 SQLAlchemy 引擎与 session 工厂。

- engine：连接池 size=10，pool_recycle=3600s（MySQL 默认 wait_timeout 28800s，留余量）
- connect_args init_command=SET time_zone='+08:00'：每条连接强制北京时区，
  让 NOW() / func.now() 与应用层 now_bj_naive() 一致
- async_sessionmaker：每请求一个 AsyncSession
- get_session：FastAPI 依赖；yield session 后 close
- verify_mysql_timezone：启动期校验时区设置（dev 警告 / prod 拒绝启动）
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

logger = logging.getLogger(__name__)

# aiomysql init_command：每条连接建立时执行 SET time_zone
# 这样 NOW() / CURRENT_TIMESTAMP / func.now() 全部返回北京 wall time
engine = create_async_engine(
    settings.database_url,
    pool_size=10,
    max_overflow=20,
    pool_recycle=3600,
    pool_pre_ping=True,
    echo=settings.db_echo,
    connect_args={
        "init_command": "SET time_zone = '+08:00'",
    },
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：每请求一个 AsyncSession。"""
    async with async_session_factory() as session:
        yield session


async def verify_mysql_timezone() -> None:
    """启动期校验：MySQL @@session.time_zone 必须为 '+08:00'，且 NOW() 比 UTC_TIMESTAMP() 大 8h。

    异常处理：
    - dev 模式：WARN 日志，继续启动（开发方便）
    - prod 模式：raise RuntimeError，拒绝启动（生产安全）

    Raises:
        RuntimeError: prod 环境且时区不一致
    """
    expected_tz = "+08:00"
    expected_diff_seconds = 28800  # 8h

    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT @@session.time_zone, NOW(), UTC_TIMESTAMP()")
        )
        row = result.first()
        if row is None:
            msg = "MySQL timezone verify failed: empty result set"
            if settings.env == "prod":
                raise RuntimeError(msg)
            logger.warning("[dev] %s", msg)
            return

        tz_name, now_session, now_utc = row
        # MySQL DATETIME 减法返回 timedelta
        diff_seconds = (now_session - now_utc).total_seconds()

    if tz_name != expected_tz or diff_seconds != expected_diff_seconds:
        msg = (
            f"MySQL session time_zone mismatch: expected tz={expected_tz}, "
            f"actual tz={tz_name}; expected NOW()-UTC()={expected_diff_seconds}s, "
            f"actual={diff_seconds}s. "
            f"Check connect_args init_command='SET time_zone=+08:00' effectiveness."
        )
        if settings.env == "prod":
            raise RuntimeError(msg)
        logger.warning("[dev] %s", msg)
    else:
        logger.info(
            "mysql session time_zone verified: tz=%s, NOW()-UTC()=%ss",
            tz_name, diff_seconds,
        )
