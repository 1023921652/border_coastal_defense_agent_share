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
# target — 伪装目标（检索入口）
#
#   ┌───────────────┬────────┬──────────────────────────────────────────────────────────────────────────────────────────────────┐
#   │     字段      │  类型  │                                               含义                                               │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ enterprise_id │ int    │ 租户隔离属性（全部 5 个 tag 共有，查询时 Python 侧过滤，跨租户整条丢弃）                         │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ target_type   │ string │ 目标类型：ship / vehicle / person                                                                │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ name          │ string │ 目标名称（如 SEA GULL、闽A12345 重型厢式货车）                                                   │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ disguise_id   │ string │ 表面标识：当前对外挂的 MMSI / 车牌 / 证件号（/profile 的匹配入口，建有索引 idx_target_disguise） │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ real_id       │ string │ 真实标识：穿透套牌链后的最早真实登记；空串 = 无更早身份可回溯                                    │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ flag          │ string │ 国籍/船旗国代码（CN / PA / BZ / KH / SG…，识别方便旗）                                           │
#   ├───────────────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ notes         │ string │ 自由备注                                                                                         │
#   └───────────────┴────────┴──────────────────────────────────────────────────────────────────────────────────────────────────┘
#
#   person — 人员
#
#   ┌────────────┬────────┬───────────────────────────────────────────────────────────────────────┐
#   │    字段    │  类型  │                                 含义                                  │
#   ├────────────┼────────┼───────────────────────────────────────────────────────────────────────┤
#   │ name       │ string │ 姓名（脱敏式，如 林某某）                                             │
#   ├────────────┼────────┼───────────────────────────────────────────────────────────────────────┤
#   │ id_card    │ string │ 证件号（掩码存储，如 3502********0011）                               │
#   ├────────────┼────────┼───────────────────────────────────────────────────────────────────────┤
#   │ role       │ string │ 在团伙中的角色：代理人 / 白手套 / 幕后控制人 / 运输骨干 / 岸上接应 等 │
#   ├────────────┼────────┼───────────────────────────────────────────────────────────────────────┤
#   │ risk_level │ string │ 风险等级：low / medium / high / critical                              │
#   ├────────────┼────────┼───────────────────────────────────────────────────────────────────────┤
#   │ notes      │ string │ 备注（如 壳公司挂名法人（不知情））                                   │
#   └────────────┴────────┴───────────────────────────────────────────────────────────────────────┘
#
#   organization — 组织/团伙
#
#   ┌──────────────┬────────┬─────────────────────────────────────────────────────────────────┐
#   │     字段     │  类型  │                              含义                               │
#   ├──────────────┼────────┼─────────────────────────────────────────────────────────────────┤
#   │ org_name     │ string │ 组织名称（如 南海油料走私网络）                                 │
#   ├──────────────┼────────┼─────────────────────────────────────────────────────────────────┤
#   │ org_type     │ string │ 组织类型：smuggling_ring（走私团伙）/ shell_company（空壳公司）等 │
#   ├──────────────┼────────┼─────────────────────────────────────────────────────────────────┤
#   │ threat_level │ string │ 威胁等级：medium / critical 等（同 risk_level 量级）            │
#   ├──────────────┼────────┼─────────────────────────────────────────────────────────────────┤
#   │ notes        │ string │ 备注（如 5 人核心团伙，涉燃料与海砂走私）                       │
#   └──────────────┴────────┴─────────────────────────────────────────────────────────────────┘
#
#   location — 地点
#
#   ┌───────────┬────────┬──────────────────────────────────────────────────────────────────────┐
#   │   字段    │  类型  │                                 含义                                 │
#   ├───────────┼────────┼──────────────────────────────────────────────────────────────────────┤
#   │ loc_name  │ string │ 地点名（如 甲海峡夜间航道、乙无名码头）                              │
#   ├───────────┼────────┼──────────────────────────────────────────────────────────────────────┤
#   │ loc_type  │ string │ 地点类型：sea_area（海域）/ port（港口）/ border_point（边境通道）等 │
#   ├───────────┼────────┼──────────────────────────────────────────────────────────────────────┤
#   │ lon / lat │ double │ 经纬度（供 geo_pattern 地缘规律聚合出图）                            │
#   ├───────────┼────────┼──────────────────────────────────────────────────────────────────────┤
#   │ risk_flag │ bool   │ 是否高风险点标记                                                     │
#   └───────────┴────────┴──────────────────────────────────────────────────────────────────────┘
#
#   event — 历史事件
#
#   ┌─────────────┬────────┬───────────────────────────────────────────────────────────────────┐
#   │    字段     │  类型  │                               含义                                │
#   ├─────────────┼────────┼───────────────────────────────────────────────────────────────────┤
#   │ event_type  │ string │ 事件类型：illegal_activity（违法犯罪）等                          │
#   ├─────────────┼────────┼───────────────────────────────────────────────────────────────────┤
#   │ title       │ string │ 事件标题（如 虚开渔业发票案）                                     │
#   ├─────────────┼────────┼───────────────────────────────────────────────────────────────────┤
#   │ occurred_at │ string │ 发生时间（string 而非 date，兼容 2023-05 这类精度不一的情报日期） │
#   ├─────────────┼────────┼───────────────────────────────────────────────────────────────────┤
#   │ severity    │ string │ 严重程度：low / medium / high 等                                  │
#   └─────────────┴────────┴───────────────────────────────────────────────────────────────────┘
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
# controlled_by — 控制链（src → dst：target→person 或 person→person）
#
#   供 /profile 的 controllers 穿透路径使用，路径 confidence 沿此字段连乘。
#
#   ┌────────────┬────────┬────────────────────────────────────────────────────────────────────────────┐
#   │    字段    │  类型  │                                    含义                                    │
#   ├────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
#   │ confidence │ double │ 该控制关系的可信度（0~1，如 0.90）；路径上各边连乘得 aggregated_confidence │
#   ├────────────┼────────┼────────────────────────────────────────────────────────────────────────────┤
#   │ since      │ string │ 控制关系起始时间（如 2024-11）                                             │
#   └────────────┴────────┴────────────────────────────────────────────────────────────────────────────┘
#
#   affiliated_with — 组织归属（person → organization）
#
#   供 organizations 团伙网络使用（正向查归属、反向拉全成员）。
#
#   ┌───────┬────────┬──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
#   │ 字段  │  类型  │                                                       含义                                                       │
#   ├───────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ role  │ string │ 该成员在组织中的角色（在边上而非点上）：头目 / 资金操盘 / 挂名代理 / 运输骨干 / 岸上接应 / 实际受益人 / 挂名法人 │
#   ├───────┼────────┼──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ since │ string │ 加入组织时间（如 2021-02）                                                                                       │
#   └───────┴────────┴──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
#
#   sleeve_swap — 套牌/换装链（target → target，按时间指向新身份）
#
#   供 sleeve_timeline 使用：正向（改装去向）+ 反向（还原前身）合并去重还原完整时间线。
#
#   ┌────────────┬────────┬──────────────────────────────────────┐
#   │    字段    │  类型  │                 含义                 │
#   ├────────────┼────────┼──────────────────────────────────────┤
#   │ old_id     │ string │ 换装前的旧标识（如 4128830）         │
#   ├────────────┼────────┼──────────────────────────────────────┤
#   │ new_id     │ string │ 换装后的新标识（如 2317789）         │
#   ├────────────┼────────┼──────────────────────────────────────┤
#   │ swapped_at │ string │ 换装时间（如 2024-11，按此排时间线） │
#   └────────────┴────────┴──────────────────────────────────────┘
#
#   frequents — 常出没规律（target → location）
#
#   供 geo_pattern 地缘聚合使用（frequency 降序）。
#
#   ┌─────────────┬────────┬────────────────────────────────────────────────────────────┐
#   │    字段     │  类型  │                            含义                            │
#   ├─────────────┼────────┼────────────────────────────────────────────────────────────┤
#   │ frequency   │ int    │ 出没频次（如 45，排序权重）                                │
#   ├─────────────┼────────┼────────────────────────────────────────────────────────────┤
#   │ time_window │ string │ 活跃时段（如 02:00-05:00——情报价值在「夜间活动」这类规律） │
#   ├─────────────┼────────┼────────────────────────────────────────────────────────────┤
#   │ last_seen   │ string │ 最后发现日期（如 2025-08-17，判断情报时效）                │
#   └─────────────┴────────┴────────────────────────────────────────────────────────────┘
#
#   involved_in — 涉案关系（target/person → event）
#
#   关联历史案件（含套牌改装被单独建为 sleeve_swap 类型 event 留档）。
#
#   ┌──────┬────────┬────────────────────────────────────────────────────────────────────────────────────────────────────────┐
#   │ 字段 │  类型  │                                                  含义                                                  │
#   ├──────┼────────┼────────────────────────────────────────────────────────────────────────────────────────────────────────┤
#   │ role │ string │ 在该事件中的角色：运输工具 / 主犯 / 从犯 / 受益人 / 改装前身份 / 改装后身份 / 伪装身份 / 挂名责任人 等 │
#   └──────┴────────┴────────────────────────────────────────────────────────────────────────────────────────────────────────┘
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
