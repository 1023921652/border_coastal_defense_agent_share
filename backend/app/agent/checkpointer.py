"""LangGraph Redis checkpointer 工厂（主 agent + 子代理命名空间隔离）。

依赖 app.db.redis.clients.state_redis_client（bytes 模式）。
任一 namespace 构造失败 → 返回 None，agent 退化为无状态（不阻塞 lifespan）。

设计：
- 主 agent 用 settings.redis_checkpoint_namespace_main（默认 "main_agent"，始终启用）
- 子代理用 "subagent:<name>" namespace（按 settings.subagent_checkpointer_enabled 决定）
- 单例缓存：同 namespace 复用 AsyncRedisSaver 实例（避免重复 setup）
- TTL：所有 namespace 共享 settings.redis_checkpoint_ttl_minutes
"""
from __future__ import annotations

import logging
from typing import Optional

from app.core.config import settings
from app.db.redis.clients import state_redis_client

logger = logging.getLogger(__name__)

# 进程级单例缓存（namespace → AsyncRedisSaver）
_saver_cache: dict[str, "AsyncRedisSaver"] = {}


async def get_redis_checkpointer(
    namespace: str,
) -> Optional["AsyncRedisSaver"]:
    """构造/复用 AsyncRedisSaver。

    Args:
        namespace: Redis key 前缀。
                   主 agent 用 "main_agent"；
                   子代理用 "subagent:<name>"（如 "subagent:intel_query"）。

    Returns:
        AsyncRedisSaver 单例；构造失败返回 None（agent 退化为无状态）。

    异常路径（全部不抛，返回 None）：
        - langgraph-checkpoint-redis 未安装 → ImportError（理论上模块加载期就抛，安全兜底）
        - Redis 连接失败 / asetup() 失败 → 返回 None + EXCEPTION 日志
        - asetup() 部分失败（RediSearch 未加载但 saver 已构造）→ 仍返回 saver 不阻塞
    """
    if namespace in _saver_cache:
        return _saver_cache[namespace]

    try:
        # 延迟 import：理论上 langgraph-checkpoint-redis 是必备依赖，但保留 import 兜底
        from langgraph.checkpoint.redis.aio import AsyncRedisSaver

        saver = AsyncRedisSaver(
            redis_client=state_redis_client,
            checkpoint_prefix=namespace,
            ttl={
                "default_ttl": settings.redis_checkpoint_ttl_minutes,
                "refresh_on_read": True,
            },
        )
        try:
            await saver.asetup()
        except Exception as setup_err:
            # asetup 失败（如 RediSearch 模块未加载 / 索引已存在 / Redis 版本不支持 FT）
            # saver 已构造，写入时可能再次报错；这里不阻塞 agent 构建
            logger.warning(
                "checkpointer asetup failed (namespace=%s): %s; "
                "state persistence may not work at runtime",
                namespace, setup_err,
            )
        _saver_cache[namespace] = saver
        logger.info("redis checkpointer ready (namespace=%s)", namespace)
        return saver
    except Exception as e:
        logger.exception(
            "redis checkpointer init failed (namespace=%s); "
            "agent degrades to stateless: %s",
            namespace, e,
        )
        # 运维通知：Redis 不可达。lifespan 期（主 agent）无用户上下文仅
        # critical 日志；子代理 checkpointer 懒加载于请求期，contextvar
        # 可取到真实接收人。内层 asetup warning 分支不报（saver 已构造）
        from app.notifications.ops_alert import areport_service_error

        await areport_service_error("redis", "checkpointer_init", e)
        return None


async def get_main_checkpointer() -> Optional["AsyncRedisSaver"]:
    """主 agent 专用：始终启用，namespace=settings.redis_checkpoint_namespace_main。"""
    return await get_redis_checkpointer(
        namespace=settings.redis_checkpoint_namespace_main,
    )


async def get_subagent_checkpointer(
    name: str,
) -> Optional["AsyncRedisSaver"]:
    """子代理专用：根据 settings.subagent_checkpointer_enabled 决定是否启用。

    Args:
        name: 子代理短名（intel_query / rag_search / weather / emergency_response）

    Returns:
        启用且构造成功 → AsyncRedisSaver（namespace=f"subagent:{name}"）
        禁用（默认，prod 安全）→ None
        启用但构造失败 → None（agent 退化为无状态）
    """
    if not settings.subagent_checkpointer_enabled:
        return None
    return await get_redis_checkpointer(namespace=f"checkpoints:subagent:{name}")


def reset_all_checkpointers() -> None:
    """测试用：清空所有缓存的 checkpointer 单例。

    autouse fixture 调一次，保证测试隔离。
    生产代码不要调用。
    """
    _saver_cache.clear()
