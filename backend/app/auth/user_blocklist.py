"""Redis 维护的用户级强制登出时间戳（方案 A）。

策略：
- 触发点（改密码 / 重置密码 / refresh 重放）调 `mark_user_tokens_revoked`：
  写当前时间戳，TTL = access_token 寿命。
- `get_current_user` / `refresh_tokens` 比对 `token.iat < revoke_ts` → 拒绝。
- Redis 故障 fail-open（与 `token_blocklist.py` 一致）。
- TTL=`access_token_expire_minutes * 60`：超过这段时间旧 token 自然过期，
  Redis 条目同步清理，不堆积。

键命名空间：`auth:user_revoke:{user_id}`（与 jti 黑名单 `auth:blk:{jti}` 隔离）。

事务边界：
- 本模块的写入通常在 MySQL 事务**提交前**发生（replay/change_password/reset_password
  都在 `async with session.begin():` 块内调 `revoke_all_user_tokens`）。
- 若 COMMIT 失败 MySQL 回滚，Redis 已写，会让该用户 ≤30min 内被误锁。
  这与强制登出本身的用户体验一致（必须重新登录），可接受。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger(__name__)

_blocklist = str_redis_client
# 存储的是user（改密码 / 重置密码 / replay）修改时的具体UTC时间，之前签发的access_token如果比这个时间小
# 说明是修改（改密码 / 重置密码 / replay）之前签发的，统一拦截掉
_KEY_PREFIX = "auth:user_revoke:"


async def mark_user_tokens_revoked(user_id: int) -> None:
    """标记某用户所有已签发 access_token 失效。

    写入当前 UTC 时间戳；所有 `iat < ts` 的 token 在校验时被拒绝。
    TTL = access_token 寿命，到期自动清理（旧 token 早已自然过期）。
    """
    ttl = settings.access_token_expire_minutes * 60
    ts = int(datetime.now(timezone.utc).timestamp())
    try:
        await _blocklist.setex(f"{_KEY_PREFIX}{user_id}", ttl, str(ts))
    except Exception:
        logger.exception("redis user_blocklist write failed; user_id=%s", user_id)


async def get_user_revoke_timestamp(user_id: int) -> int | None:
    """返回用户撤销时间戳；未撤销或 Redis 故障返回 None（fail-open）。"""
    try:
        v = await _blocklist.get(f"{_KEY_PREFIX}{user_id}")
        return int(v) if v else None
    except Exception:
        logger.warning("redis user_blocklist lookup failed; fail-open", exc_info=True)
        return None
