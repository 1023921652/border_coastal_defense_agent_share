"""NebulaGraph ConnectionPool 进程级单例 + async 执行入口（graph_rag 子包用）。

工业级要点：
- 连接池 threading.Lock 双检单例（仿 mineru_rag/milvus_client.py；懒加载，
  不挂 lifespan——服务不可达时路由层 _ensure_ready 翻 503，不拖垮应用启动）。
- nebula3-python 全同步：一律 asyncio.to_thread 包装（项目 async 约定）。
- session 非线程安全：每次执行借新 session，try/finally 保证 release（防泄漏）。
- 慢查询观测：耗时超 graph_rag_slow_query_ms 记 WARNING（含截断 nGQL）。
- 只读查询瞬时连接失败重试 graph_rag_read_retry 次（指数退避）；
  写路径（INSERT/DELETE/DDL）恒不重试，快速失败防重复写入。
- 全部配置来自全局 settings（子包零本地 config，用户约定）。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from nebula3.Config import Config
from nebula3.gclient.net.ConnectionPool import ConnectionPool

from app.agent.rag.graph_rag.exceptions import (
    GraphQueryError,
    GraphSchemaNotReadyError,
    GraphUnavailableError,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def escape_ngql_str(value: str) -> str:
    """转义用户输入进 nGQL 双引号字符串（注入防护的第一道闸）。

    转义反斜杠与双引号、单引号。调用方拼接形如 `"{escaped}"`。
    """
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("'", "\\'")


def _build_configs() -> Config:
    configs = Config()
    configs.timeout = settings.graph_rag_execute_timeout_ms
    configs.max_connection_pool_size = settings.graph_rag_max_conn_per_addr
    configs.min_connection_pool_size = min(2, settings.graph_rag_max_conn_per_addr)
    return configs


def get_pool() -> ConnectionPool:
    """取（或首次创建）进程级连接池；不可达抛 GraphUnavailableError。"""
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is None:
            pool = ConnectionPool()
            ok = pool.init(
                [(settings.nebula_graph_host, settings.nebula_graph_port)],
                _build_configs(),
            )
            if not ok:
                raise GraphUnavailableError(
                    f"NebulaGraph pool init failed: "
                    f"{settings.nebula_graph_host}:{settings.nebula_graph_port}"
                )
            logger.info(
                "NebulaGraph pool ready (%s:%s, space=%s)",
                settings.nebula_graph_host,
                settings.nebula_graph_port,
                settings.graph_rag_space,
            )
            _pool = pool
    return _pool


def reset_pool() -> None:
    """关闭并清空连接池单例（测试用：切换连接参数后重建）。"""
    global _pool
    with _pool_lock:
        if _pool is not None:
            try:
                _pool.close()
            except Exception:  # noqa: BLE001 - close 失败不影响重置语义
                logger.warning("NebulaGraph pool close raised, ignored")
        _pool = None


def _execute_sync(ngql: str, *, use_space: bool = True) -> list[dict[str, Any]]:
    """同步执行一条 nGQL：借 session →（可选 USE space）→ execute → 解析 → 还 session。

    use_space=False 供管理语句（CREATE SPACE / SHOW SPACES）在全局上下文执行。
    返回按行展开的 dict 列表（列名 → 原生 Python 值）。异常分类见模块 docstring。
    """
    pool = get_pool()
    started = time.perf_counter()
    try:
        session = pool.get_session(
            settings.nebula_graph_user, settings.nebula_graph_password
        )
    except Exception as e:  # 网络断 / 认证失败 / 池耗尽 → 统一 503 语义
        raise GraphUnavailableError(
            f"get_session failed: {type(e).__name__}: {e}", cause=e
        ) from e
    try:
        if use_space:
            use_result = session.execute(f'USE `{settings.graph_rag_space}`')
            if not use_result.is_succeeded():
                err = use_result.error_msg()
                if "SpaceNotFound" in err:
                    raise GraphSchemaNotReadyError(
                        f"space `{settings.graph_rag_space}` not found, "
                        "run ensure-schema first"
                    )
                raise GraphQueryError(
                    f"USE {settings.graph_rag_space} failed: {err}"
                )
        result = session.execute(ngql)
        if not result.is_succeeded():
            raise GraphQueryError(
                f"nGQL execute failed: {result.error_msg()}",
            )
    finally:
        # session 非线程安全且数量受池约束——借出后无论如何都要还
        session.release()

    elapsed_ms = (time.perf_counter() - started) * 1000
    if elapsed_ms > settings.graph_rag_slow_query_ms:
        logger.warning(
            "graph_rag slow query %.0fms: %s",
            elapsed_ms,
            ngql[:200],
        )

    rows: list[dict[str, Any]] = []
    keys = result.keys()
    for i in range(result.row_size()):
        rows.append(_row_to_dict(keys, result.row_values(i)))
    return rows


def _row_to_dict(keys: list[str], row: list[Any]) -> dict[str, Any]:
    return {k: _to_py(v) for k, v in zip(keys, row)}


def _to_py(value: Any) -> Any:
    """nebula3 Value 包装类型 → 原生 Python 值。

    Node/Relationship/Path 保持原对象（repository 层按需解析），
    标量与 List 拆包为原生 Python 值。
    """
    if value.is_null():
        return None
    if value.is_string():
        return value.as_string()
    if value.is_int():
        return value.as_int()
    if value.is_double():
        return value.as_double()
    if value.is_bool():
        return value.as_bool()
    if value.is_list():
        return [_to_py(v) for v in value.as_list()]
    if value.is_set():
        return [_to_py(v) for v in value.as_set()]
    if value.is_map():
        return {k: _to_py(v) for k, v in value.as_map().items()}
    # Node / Relationship / Path：拆出领域对象，repository 层按需解析
    if value.is_vertex():
        return value.as_node()
    if value.is_edge():
        return value.as_edge()
    if value.is_path():
        return value.as_path()
    return value


async def aexecute(
    ngql: str, *, read_only: bool = True, use_space: bool = True
) -> list[dict[str, Any]]:
    """异步执行一条 nGQL（全子包统一入口）。

    read_only=True：瞬时连接失败（GraphUnavailableError）按
    graph_rag_read_retry 次指数退避重试；False（写/DDL）：恒不重试。
    use_space=False：管理语句（CREATE SPACE / SHOW SPACES）不 USE。
    """
    attempts = 1 + (settings.graph_rag_read_retry if read_only else 0)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            return await asyncio.to_thread(_execute_sync, ngql, use_space=use_space)
        # GraphUnavailableError（瞬时连接失败——网络闪断 / get_session 借不到 / 池耗尽）
        except GraphUnavailableError as e:
            last_exc = e
            if attempt + 1 < attempts:
                backoff = 0.2 * (2**attempt)
                logger.warning(
                    "graph_rag transient failure (attempt %d/%d), retry in %.1fs: %s",
                    attempt + 1, attempts, backoff, e.message,
                )
                await asyncio.sleep(backoff)
    assert last_exc is not None
    raise last_exc


async def aping() -> float:
    """健康探测：执行 `YIELD 1` 并返回延迟（毫秒）；不可达抛 GraphUnavailableError。"""
    started = time.perf_counter()
    await asyncio.to_thread(_ping_sync)
    return (time.perf_counter() - started) * 1000


def _ping_sync() -> None:
    pool = get_pool()
    try:
        session = pool.get_session(
            settings.nebula_graph_user, settings.nebula_graph_password
        )
    except Exception as e:
        raise GraphUnavailableError(
            f"get_session failed: {type(e).__name__}: {e}", cause=e
        ) from e
    try:
        result = session.execute("YIELD 1")
        if not result.is_succeeded():
            raise GraphUnavailableError(f"ping failed: {result.error_msg()}")
    finally:
        session.release()
