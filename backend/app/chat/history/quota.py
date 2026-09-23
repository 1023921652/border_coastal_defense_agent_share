"""用户存储配额（Phase 2）。

设计：
- 默认 500MB / 用户（settings.chat_asset_user_quota_bytes）
- 检查时 SUM(size_bytes) WHERE enterprise_id+user_id
- 重复资产命中（ref_count+=1）不消耗额外配额（同 sha 复用）

并发安全：
- check_quota 是预检（SELECT SUM），race 可能两个并发请求同时通过
- 真正防御：DB 唯一键 + INSERT 失败时 fallback；超额是软限制，超一点可接受
- 严格强一致需要 SELECT ... FOR UPDATE 锁用户行（auth_users），本期不做
"""
from __future__ import annotations

import logging

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.history.exceptions import QuotaExceededError
from app.chat.history.models import ChatAsset
from app.core.config import settings

logger = logging.getLogger(__name__)


async def aget_user_usage(
    s: AsyncSession, enterprise_id: int, user_id: int,
) -> int:
    """返回当前用户已用字节（含未绑定 message 的孤儿资产）。

    注：ref_count 复用不算重复占用（DB 一行 ref_count=N 还是只算一份 size_bytes）。
    """
    stmt = select(func.coalesce(func.sum(ChatAsset.size_bytes), 0)).where(
        ChatAsset.enterprise_id == enterprise_id,
        ChatAsset.user_id == user_id,
    )
    used = int((await s.execute(stmt)).scalar() or 0)
    return used


async def acheck_quota(
    s: AsyncSession,
    enterprise_id: int,
    user_id: int,
    add_bytes: int,
) -> None:
    """预检配额。

    入参 add_bytes 是即将写入的字节数。
    超额抛 QuotaExceededError（routes 层翻译为 413 + code=quota_exceeded）。

    例外：caller 已确认 sha 命中（ref_count+=1，不增 size_bytes）时不应调本函数。
    """
    if add_bytes <= 0:
        return
    quota = settings.chat_asset_user_quota_bytes
    used = await aget_user_usage(s, enterprise_id, user_id)
    if used + add_bytes > quota:
        logger.info(
            "quota exceeded: user=%d/%d used=%s add=%s quota=%s",
            enterprise_id, user_id, used, add_bytes, quota,
        )
        raise QuotaExceededError(
            f"storage quota exceeded: used={used} bytes, "
            f"add={add_bytes} bytes, quota={quota} bytes"
        )
