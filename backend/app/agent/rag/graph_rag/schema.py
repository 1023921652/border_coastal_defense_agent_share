"""战术知识图谱 nGQL schema：DDL 定义 + 幂等初始化。

图模型（穿透目标伪装的背景检索）：
- 点：target（伪装目标）/ person（控制人）/ organization（涉案团伙）/ location（地缘）/ event（事件）
- 边：controlled_by（实际控制链）/ affiliated_with（团伙归属）/ sleeve_swap（套牌改装链）
      / frequents（常出没地缘）/ involved_in（涉案关联）
- 多租户：所有 tag 带 enterprise_id 属性，查询层 WHERE 强制过滤（与 MySQL/Milvus 约定一致）。

幂等性：全部 CREATE ... IF NOT EXISTS；重复调用无副作用。
DDL 后需等 storage 心跳（默认 ~10s）才对数据操作生效——本模块统一轮询等待。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agent.rag.graph_rag.exceptions import (
    GraphQueryError,
    GraphSchemaNotReadyError,
)
from app.agent.rag.graph_rag.nebula_client import aexecute
from app.core.config import settings

logger = logging.getLogger(__name__)

# VID 业务前缀（代码约定，非运行配置）
TARGET_PREFIX = "t_"
PERSON_PREFIX = "p_"
ORG_PREFIX = "o_"
LOCATION_PREFIX = "l_"
EVENT_PREFIX = "e_"

TAG_NAMES = ("target", "person", "organization", "location", "event")
EDGE_NAMES = ("controlled_by", "affiliated_with", "sleeve_swap", "frequents", "involved_in")

_SPACE_DDL = (
    "CREATE SPACE IF NOT EXISTS `{space}` (vid_type = FIXED_STRING(64))"
)

_TAGS_DDL: tuple[str, ...] = (
    # 伪装目标：disguise_id 是表面标识（MMSI/车牌/证件），real_id 是穿透后的真实标识
    """
    CREATE TAG IF NOT EXISTS target(
        enterprise_id int,
        target_type string,
        name string,
        disguise_id string,
        real_id string,
        flag string,
        notes string
    )
    """.strip(),
    """
    CREATE TAG IF NOT EXISTS person(
        enterprise_id int,
        name string,
        id_card string,
        role string,
        risk_level string,
        notes string
    )
    """.strip(),
    """
    CREATE TAG IF NOT EXISTS organization(
        enterprise_id int,
        org_name string,
        org_type string,
        threat_level string,
        notes string
    )
    """.strip(),
    """
    CREATE TAG IF NOT EXISTS location(
        enterprise_id int,
        loc_name string,
        loc_type string,
        lon double,
        lat double,
        risk_flag bool
    )
    """.strip(),
    """
    CREATE TAG IF NOT EXISTS event(
        enterprise_id int,
        event_type string,
        title string,
        occurred_at string,
        severity string
    )
    """.strip(),
)

_EDGES_DDL: tuple[str, ...] = (
    """
    CREATE EDGE IF NOT EXISTS controlled_by(
        confidence double,
        since string
    )
    """.strip(),
    """
    CREATE EDGE IF NOT EXISTS affiliated_with(
        role string,
        since string
    )
    """.strip(),
    """
    CREATE EDGE IF NOT EXISTS sleeve_swap(
        old_id string,
        new_id string,
        swapped_at string
    )
    """.strip(),
    """
    CREATE EDGE IF NOT EXISTS frequents(
        frequency int,
        time_window string,
        last_seen string
    )
    """.strip(),
    """
    CREATE EDGE IF NOT EXISTS involved_in(
        role string
    )
    """.strip(),
)

# 5 个 tag 各建 enterprise_id 索引（LOOKUP 主入口）+ target 的 disguise_id 索引（检索入口）
_INDEXES_DDL: tuple[str, ...] = (
    "CREATE TAG INDEX IF NOT EXISTS idx_target_ent ON target(enterprise_id)",
    "CREATE TAG INDEX IF NOT EXISTS idx_person_ent ON person(enterprise_id)",
    "CREATE TAG INDEX IF NOT EXISTS idx_organization_ent ON organization(enterprise_id)",
    "CREATE TAG INDEX IF NOT EXISTS idx_location_ent ON location(enterprise_id)",
    "CREATE TAG INDEX IF NOT EXISTS idx_event_ent ON event(enterprise_id)",
    # string 属性建索引必须显式指定长度（Nebula 约束，≤64）
    "CREATE TAG INDEX IF NOT EXISTS idx_target_disguise ON target(disguise_id(64))",
)


async def _wait_for(predicate_ngql: str, *, what: str) -> None:
    """轮询直到谓词查询返回至少一行（DDL 心跳等待）。

    超时（graph_rag_heartbeat_timeout_sec）抛 GraphSchemaNotReadyError。
    """
    deadline = asyncio.get_running_loop().time() + settings.graph_rag_heartbeat_timeout_sec
    while True:
        rows = await aexecute(predicate_ngql)
        if rows:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise GraphSchemaNotReadyError(
                f"timed out waiting for {what} to be visible "
                f"(>{settings.graph_rag_heartbeat_timeout_sec}s, storage heartbeat?)"
            )
        await asyncio.sleep(2.0)


async def _wait_space_usable() -> None:
    """轮询直到 space 可 USE（CREATE SPACE 后 storage 心跳生效）。"""
    deadline = asyncio.get_running_loop().time() + settings.graph_rag_heartbeat_timeout_sec
    while True:
        try:
            await aexecute("YIELD 1")
            return
        except Exception as e:  # SpaceNotFound / storage 未就绪均重试
            if asyncio.get_running_loop().time() >= deadline:
                raise GraphSchemaNotReadyError(
                    f"space `{settings.graph_rag_space}` not usable after "
                    f"{settings.graph_rag_heartbeat_timeout_sec}s: {e}"
                ) from e
            await asyncio.sleep(2.0)


async def _apply_ddl(ddl: str, *, what: str) -> None:
    """提交一条 DDL，带「串行间隔 + 失败重试」。

    Nebula 的 schema 变更（CREATE TAG/EDGE/INDEX）提交后需等版本经心跳传播
    （默认 ~10s）才能接受下一条 DDL——连续快发会报 `Invalid param!` /
    `No valid schema`。因此：① 每条成功后固定 sleep 让出传播窗口；
    ② 失败按退避重试 3 次（瞬时 schema 版本未追上可自愈）。
    """
    ddl_attempts = 3
    for attempt in range(ddl_attempts):
        try:
            await aexecute(ddl, read_only=False)
            await asyncio.sleep(2.0)
            return
        except GraphQueryError as e:
            if attempt + 1 >= ddl_attempts:
                raise
            backoff = 5.0 * (attempt + 1)
            logger.warning(
                "graph_rag DDL %s failed (attempt %d/%d), retry in %.0fs: %s",
                what, attempt + 1, ddl_attempts, backoff, e.message,
            )
            await asyncio.sleep(backoff)


async def aensure_schema() -> dict[str, Any]:
    """幂等初始化图空间：space → tags → edges → 索引。

    重复调用无副作用（全部 IF NOT EXISTS + 缺啥补啥）。
    返回初始化后的实际状态摘要（tags/edges/indexes 清单）。
    """
    space = settings.graph_rag_space

    # 1. 建 space（全局上下文，不 USE）
    await aexecute(_SPACE_DDL.format(space=space), use_space=False)
    logger.info("graph_rag space ensured: %s", space)

    # 2. 等 space 可用（storage 心跳）
    await _wait_space_usable()

    # 3. tags / edges（space 上下文；_apply_ddl 带串行间隔与重试）
    for ddl in _TAGS_DDL:
        await _apply_ddl(ddl, what="tag")
    for ddl in _EDGES_DDL:
        await _apply_ddl(ddl, what="edge")
    # DDL 提交后心跳生效才能被 DESCRIBE/INSERT 观察——轮询确认
    await _wait_for("SHOW TAGS", what="tags")
    await _wait_for("SHOW EDGES", what="edges")

    # 4. 索引
    for ddl in _INDEXES_DDL:
        await _apply_ddl(ddl, what="index")

    # 5. 统计任务 best-effort（失败不影响 schema 可用性）
    try:
        await aexecute("SUBMIT JOB STATS", read_only=False)
    except Exception as e:  # noqa: BLE001 - best-effort
        logger.warning("SUBMIT JOB STATS failed (non-fatal): %s", e)

    tags = [row.get("Name") for row in await aexecute("SHOW TAGS")]
    edges = [row.get("Name") for row in await aexecute("SHOW EDGES")]
    indexes = [
        row.get("Index Name") for row in await aexecute("SHOW TAG INDEXES")
    ]
    logger.info(
        "graph_rag schema ready (space=%s, tags=%d, edges=%d, indexes=%d)",
        space, len(tags), len(edges), len(indexes),
    )
    return {"space": space, "tags": tags, "edges": edges, "indexes": indexes}
