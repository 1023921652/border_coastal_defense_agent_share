"""graph_rag 数据访问层（nGQL DAO，全 async）。

遍历策略（工业级决策）：
- 多跳遍历用 GO（`GO 1 TO n STEPS ... YIELD src(edge), dst(edge), properties(edge)`），
  **不依赖 MATCH**——MATCH 的 tag 起步扫描依赖 SUBMIT JOB STATS 时效，插入后不自动
  更新会导致检索空结果；GO 实时遍历无此问题。
- 起点解析用 LOOKUP（disguise_id 走 string 索引，实时生效）。
  注意：本服务端 LOOKUP WHERE 不支持 int 属性等值（SemanticError: not supported yet），
  enterprise_id 过滤一律 YIELD 回 Python 侧执行。
- 点属性用 FETCH PROP 单独批量取（与边遍历解耦，避免 GO 正/反向 $^/$$ 语义混淆）。

租户隔离：遍历原语不感知租户（纯边集），**enterprise_id 过滤统一在调用侧完成**
（afetch_vertices + same_tenant：跨租户点直接丢弃 + WARN，不抛 403 泛存在性）。

注入防护：validate_identifier 拒绝危险字符（支持中文车牌等合法标识）+
escape_ngql_str 转义双保险；写入列白名单 TAG_COLUMNS/EDGE_COLUMNS。
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any, Iterable

from app.agent.rag.graph_rag.exceptions import GraphTargetNotFoundError
from app.agent.rag.graph_rag.nebula_client import aexecute, escape_ngql_str
from app.core.config import settings

logger = logging.getLogger(__name__)

# ==========================================
# 注入防护与列白名单
# ==========================================

# 标识符（identifier / vid）禁止字符：引号/反斜杠/分号/反引号/空白——nGQL 注入面
_IDENTIFIER_FORBIDDEN = set("\"'\\;`\n\r\t")

TAG_NAMES: tuple[str, ...] = ("target", "person", "organization", "location", "event")
EDGE_NAMES: tuple[str, ...] = (
    "controlled_by", "affiliated_with", "sleeve_swap", "frequents", "involved_in",
)


def validate_identifier(value: str) -> str:
    """校验用户输入的标识符（identifier / vid）。非法抛 ValueError（路由层 422）。"""
    if not value or len(value) > 64:
        raise ValueError(f"identifier 长度须在 1-64 之间: {value!r}")
    if value.strip() != value or any(ch in _IDENTIFIER_FORBIDDEN for ch in value):
        raise ValueError(f"identifier 含非法字符: {value!r}")
    return value


# 写入列白名单（与 schema.py DDL 对齐；超出白名单的 key 拒绝，防任意列写入。
# enterprise_id 由 service 层注入，所有 tag 均含此列）
TAG_COLUMNS: dict[str, frozenset[str]] = {
    "target": frozenset(
        {"enterprise_id", "target_type", "name", "disguise_id", "real_id", "flag", "notes"}
    ),
    "person": frozenset(
        {"enterprise_id", "name", "id_card", "role", "risk_level", "notes"}
    ),
    "organization": frozenset(
        {"enterprise_id", "org_name", "org_type", "threat_level", "notes"}
    ),
    "location": frozenset(
        {"enterprise_id", "loc_name", "loc_type", "lon", "lat", "risk_flag"}
    ),
    "event": frozenset(
        {"enterprise_id", "event_type", "title", "occurred_at", "severity"}
    ),
}
EDGE_COLUMNS: dict[str, frozenset[str]] = {
    "controlled_by": frozenset({"confidence", "since"}),
    "affiliated_with": frozenset({"role", "since"}),
    "sleeve_swap": frozenset({"old_id", "new_id", "swapped_at"}),
    "frequents": frozenset({"frequency", "time_window", "last_seen"}),
    "involved_in": frozenset({"role"}),
}


# ==========================================
# nGQL 语句构造（seed.py 复用）
# ==========================================

def _lit(value: Any) -> str:
    """Python 标量 → nGQL 字面量。"""
    if isinstance(value, str):
        return f'"{escape_ngql_str(value)}"'
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def build_vertex_insert(vid: str, tag: str, props: dict[str, Any]) -> str:
    keys = ", ".join(props.keys())
    vals = ", ".join(_lit(v) for v in props.values())
    return f'INSERT VERTEX {tag}({keys}) VALUES "{escape_ngql_str(vid)}": ({vals})'


def build_edge_insert(src: str, edge: str, dst: str, props: dict[str, Any]) -> str:
    keys = ", ".join(props.keys())
    vals = ", ".join(_lit(v) for v in props.values())
    return (
        f'INSERT EDGE {edge}({keys}) VALUES "{escape_ngql_str(src)}" -> '
        f'"{escape_ngql_str(dst)}": ({vals})'
    )


# ==========================================
# 遍历与取属性原语
# ==========================================

async def ago_edges(
    from_vids: Iterable[str], edge: str, max_steps: int, *, reversely: bool = False
) -> list[dict[str, Any]]:
    """GO 变长遍历取边集（1..max_steps 跳内全部边，实时不依赖 stats）。

    行结构：{src, dst, eprops, edge}——src/dst 恒为边本身的源/终点（与遍历方向无关）。
    """
    vids = [validate_identifier(v) for v in from_vids]
    if not vids:
        return []
    src_list = ", ".join(f'"{escape_ngql_str(v)}"' for v in vids)
    direction = " REVERSELY" if reversely else ""
    ngql = (
        f"GO 1 TO {int(max_steps)} STEPS FROM {src_list} OVER {edge}{direction} "
        "YIELD src(edge) AS src, dst(edge) AS dst, properties(edge) AS eprops"
    )
    rows = await aexecute(ngql)
    # (src,dst) 去重（变长 GO 不同跳数会重复返回同一条边）
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        dedup.setdefault((r["src"], r["dst"]), {**r, "edge": edge})
    return list(dedup.values())


def _unwrap_value(v: Any) -> Any:
    if v.is_null():
        return None
    if v.is_string():
        return v.as_string()
    if v.is_int():
        return v.as_int()
    if v.is_double():
        return v.as_double()
    if v.is_bool():
        return v.as_bool()
    return str(v)


async def afetch_vertices(vids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """FETCH PROP ON * 批量取点属性。返回 {vid: {"tags": [...], "props": {...}}}。"""
    vids = [validate_identifier(v) for v in vids]
    if not vids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    batch = 100
    for i in range(0, len(vids), batch):
        chunk = ", ".join(f'"{escape_ngql_str(v)}"' for v in vids[i : i + batch])
        rows = await aexecute(
            f"FETCH PROP ON * {chunk} YIELD id(vertex) AS vid, vertex AS v"
        )
        for r in rows:
            node = r["v"]  # Node 对象（_to_py 不拆包，见 nebula_client）
            tags = list(node.tags())
            raw = node.properties(tags[0]) if tags else {}
            out[r["vid"]] = {
                "tags": tags,
                "props": {k: _unwrap_value(v) for k, v in raw.items()},
            }
    return out


def same_tenant(info: dict[str, Any] | None, eid: int) -> bool:
    """点信息归属校验（缺失/跨租户均 False）。"""
    if info is None:
        return False
    return info["props"].get("enterprise_id") == eid


def tenant_filter_infos(
    vids: Iterable[str], infos: dict[str, dict[str, Any]], eid: int
) -> dict[str, dict[str, Any]]:
    """按企业过滤点信息表；跨租户点丢弃 + WARN（脏数据观测，不阻断检索）。"""
    kept: dict[str, dict[str, Any]] = {}
    for vid in vids:
        info = infos.get(vid)
        if same_tenant(info, eid):
            kept[vid] = info
        else:
            logger.warning("graph_rag drop cross-tenant vertex %s (eid=%d)", vid, eid)
    return kept


# ==========================================
# 公开 API（service 层调用）
# ==========================================

async def afind_target_by_identifier(
    identifier: str, *, eid: int, target_type: str | None = None
) -> dict[str, Any] | None:
    """按表面标识（MMSI/车牌/证件）找起点 target。跨租户等同不存在（返回 None）。"""
    identifier = validate_identifier(identifier)
    rows = await aexecute(
        "LOOKUP ON target WHERE target.disguise_id == "
        f'"{escape_ngql_str(identifier)}" '
        "YIELD id(vertex) AS vid, properties(vertex) AS props"
    )
    for r in rows:
        props = r["props"] or {}
        if props.get("enterprise_id") != eid:
            continue
        if target_type and props.get("target_type") != target_type:
            continue
        return {"vid": r["vid"], "props": props}
    return None


def build_paths(
    edges: list[dict[str, Any]], start: str, max_depth: int
) -> list[list[dict[str, Any]]]:
    """从边集 DFS 重建 start 出发的全部路径（1..max_depth 跳，含全部前缀路径）。

    返回 [[edge1], [edge1, edge2], ...]；同 (src,dst) 去重防环。
    """
    adj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in edges:
        adj[e["src"]].append(e)
    paths: list[list[dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()

    def dfs(node: str, path: list[dict[str, Any]]) -> None:
        if path:
            paths.append(list(path))
        if len(path) >= max_depth:
            return
        for e in adj.get(node, []):
            key = (e["src"], e["dst"])
            if key in seen:
                continue
            seen.add(key)
            dfs(e["dst"], path + [e])
            seen.discard(key)

    dfs(start, [])
    return paths


async def aget_vertex_detail(
    vid: str, *, eid: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """单点详情 + 一度邻居（全部边型，出/入双向）。跨租户抛 GraphTargetNotFoundError。"""
    vid = validate_identifier(vid)
    infos = await afetch_vertices([vid])
    info = infos.get(vid)
    if not same_tenant(info, eid):
        raise GraphTargetNotFoundError(f"vertex {vid} not found")
    neighbors: list[dict[str, Any]] = []
    for edge in EDGE_NAMES:
        for e in await ago_edges([vid], edge, 1):
            neighbors.append(
                {"vid": e["dst"], "edge": edge, "direction": "out", "eprops": e["eprops"]}
            )
        for e in await ago_edges([vid], edge, 1, reversely=True):
            neighbors.append(
                {"vid": e["src"], "edge": edge, "direction": "in", "eprops": e["eprops"]}
            )
    # 邻居点属性补齐（跨租户过滤）
    n_vids = [n["vid"] for n in neighbors]
    n_infos = tenant_filter_infos(n_vids, await afetch_vertices(n_vids), eid)
    for n in neighbors:
        n["props"] = n_infos.get(n["vid"], {}).get("props", {})
    return info, [n for n in neighbors if n["vid"] in n_infos]


async def alist_targets(
    *, eid: int, target_type: str | None = None, limit: int = 50, offset: int = 0
) -> tuple[int, list[dict[str, Any]]]:
    """按企业浏览 target（Python 侧过滤 + 分页）。返回 (total, items)。"""
    rows = await aexecute(
        "LOOKUP ON target YIELD id(vertex) AS vid, properties(vertex) AS props"
    )
    items = [
        {"vid": r["vid"], "props": r["props"] or {}}
        for r in rows
        if (r["props"] or {}).get("enterprise_id") == eid
        and (target_type is None or (r["props"] or {}).get("target_type") == target_type)
    ]
    items.sort(key=lambda x: x["vid"])
    total = len(items)
    return total, items[offset : offset + limit]


async def avertex_exists(vid: str, *, eid: int) -> bool:
    """点存在且属于当前企业。"""
    infos = await afetch_vertices([vid])
    return same_tenant(infos.get(vid), eid)


async def acreate_vertex(vid: str, tag: str, props: dict[str, Any]) -> None:
    """写入顶点（调用方负责 eid 注入与存在性检查）。列白名单外 key 抛 ValueError。"""
    extra = set(props.keys()) - TAG_COLUMNS[tag]
    if extra:
        raise ValueError(f"tag {tag} 不支持的属性列: {sorted(extra)}")
    await aexecute(build_vertex_insert(vid, tag, props), read_only=False)


async def acreate_edge(src: str, edge: str, dst: str, props: dict[str, Any]) -> None:
    """写入边（调用方负责端点归属检查）。列白名单外 key 抛 ValueError。"""
    extra = set(props.keys()) - EDGE_COLUMNS[edge]
    if extra:
        raise ValueError(f"edge {edge} 不支持的属性列: {sorted(extra)}")
    await aexecute(build_edge_insert(src, edge, dst, props), read_only=False)


async def aclear_enterprise(eid: int) -> int:
    """清空企业全部图数据（seed 幂等用）。返回删除点数。"""
    vids: list[str] = []
    for tag in TAG_NAMES:
        rows = await aexecute(
            f"LOOKUP ON {tag} YIELD id(vertex) AS vid, {tag}.enterprise_id AS eid"
        )
        vids.extend(str(r["vid"]) for r in rows if r.get("eid") == eid)
    if not vids:
        return 0
    batch = 200
    for i in range(0, len(vids), batch):
        chunk = ", ".join(f'"{escape_ngql_str(v)}"' for v in vids[i : i + batch])
        await aexecute(f"DELETE VERTEX {chunk} WITH EDGE", read_only=False)
    return len(vids)
