"""graph_rag 编排层：目标背景检索报告组装 + 写入 / 浏览 / 运维入口。

并发策略：控制人穿透与套牌链两条互不依赖的 GO 遍历 asyncio.gather 并行；
后续团伙 / 地缘依赖前两者结果串行展开。

租户隔离：所有检索路径上的点经 tenant_filter_infos 强制 enterprise_id 校验
（跨租户路径整条丢弃 + WARN）；写入端点注入 ctx 的 enterprise_id。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agent.rag.graph_rag import repository as repo
from app.agent.rag.graph_rag.exceptions import (
    GraphRagError,
    GraphTargetNotFoundError,
    GraphVertexExistsError,
)
from app.agent.rag.graph_rag.nebula_client import aping
from app.agent.rag.graph_rag.schemas import (
    ControllerPath,
    EdgeCreate,
    GeoPoint,
    GraphHealthOut,
    OrganizationDetail,
    PathStep,
    PersonBrief,
    SleeveSwapRecord,
    SurfaceIdentity,
    TargetBackgroundReport,
    VertexCreate,
)
from app.agent.rag.graph_rag.schema import aensure_schema
from app.core.config import settings

logger = logging.getLogger(__name__)

_LABEL_KEYS = {
    "target": "name",
    "person": "name",
    "organization": "org_name",
    "location": "loc_name",
    "event": "title",
}


def _require_enterprise_id(enterprise_id: int | None) -> int:
    if not enterprise_id or int(enterprise_id) <= 0:
        raise GraphRagError("enterprise_id 缺失或非法")
    return int(enterprise_id)


def _kind_of(info: dict[str, Any]) -> str:
    tags = info.get("tags") or []
    return tags[0] if tags else "unknown"


def _step(
    vid: str, infos: dict[str, dict[str, Any]],
    edge: dict[str, Any] | None = None,
) -> PathStep:
    info = infos.get(vid, {})
    props = info.get("props", {})
    kind = _kind_of(info)
    return PathStep(
        vid=vid,
        kind=kind,
        label=props.get(_LABEL_KEYS.get(kind, "")),
        role=props.get("role"),
        edge=edge["edge"] if edge else None,
        edge_props=edge["eprops"] if edge else {},
    )


def _edge_confidence(edge: dict[str, Any]) -> float:
    v = (edge.get("eprops") or {}).get("confidence")
    return float(v) if isinstance(v, (int, float)) else 1.0


# ==========================================
# 目标背景检索（主链路）
# ==========================================

async def aprofile(
    *, enterprise_id: int, identifier: str,
    target_type: str | None = None, max_hops: int | None = None,
) -> TargetBackgroundReport:
    """穿透目标表面伪装：真实控制人 / 团伙网络 / 套牌史 / 地缘规律 一站式报告。"""
    eid = _require_enterprise_id(enterprise_id)
    hops = min(max_hops or settings.graph_rag_controller_max_hops,settings.graph_rag_controller_max_hops)

    # 1. 起点解析（表面标识 → vid；跨租户等同不存在）
    start = await repo.afind_target_by_identifier(identifier, eid=eid, target_type=target_type)
    if start is None:
        raise GraphTargetNotFoundError(f"target with identifier {identifier!r} not found")
    start_vid = start["vid"]

    # 2. 控制链 / 套牌链（正向改装去向 + 反向还原前身身份）并行遍历（互不依赖）
    # 字典结构{'src':, 'dst':, 'eprops':,'edge':}
    controller_edges, sleeve_fwd, sleeve_rev = await asyncio.gather(
        repo.ago_edges([start_vid], "controlled_by", hops),
        repo.ago_edges([start_vid], "sleeve_swap", settings.graph_rag_sleeve_max_steps),
        repo.ago_edges(
            [start_vid], "sleeve_swap", settings.graph_rag_sleeve_max_steps, reversely=True
        ),
    )
    # 伪装目标的套牌记录
    sleeve_edges: list[dict[str, Any]] = []
    _seen_sleeve: set[tuple[str, str]] = set()
    for e in sleeve_fwd + sleeve_rev:
        if (e["src"], e["dst"]) not in _seen_sleeve:
            _seen_sleeve.add((e["src"], e["dst"]))
            sleeve_edges.append(e)

    # 3. 批量取点属性并按租户过滤（路径证据渲染 + 隔离防线）
    involved = {start_vid}
    for e in controller_edges + sleeve_edges:
        involved.add(e["src"])
        involved.add(e["dst"])
    # 所有点的tag和其属性
    # infos为["vid"] = {
    #                 "tags": [],
    #                 "props": {},
    #             }
    infos = repo.tenant_filter_infos(involved, await repo.afetch_vertices(involved), eid)
    if start_vid not in infos:  # 起点本身被过滤（理论不可能，防御）
        raise GraphTargetNotFoundError(f"target {identifier!r} not found")

    # 4. 控制人穿透路径（1..hops 全前缀；路径任一点跨租户则整条丢弃）
    controllers: list[ControllerPath] = []
    controller_terminal_persons: list[str] = []
    for path in repo.build_paths(controller_edges, start_vid, hops):
        chain_vids = [start_vid] + [e["dst"] for e in path]
        if any(v not in infos for v in chain_vids):
            continue
        steps: list[PathStep] = [_step(start_vid, infos)]
        for e in path:
            steps.append(_step(e["dst"], infos, edge=e))
        conf = 1.0
        for e in path:
            conf *= _edge_confidence(e)
        terminal = steps[-1]
        controllers.append(ControllerPath(
            hops=len(path),
            aggregated_confidence=round(conf, 6),
            steps=steps,
            controller=terminal,
        ))
        if terminal.kind == "person":
            controller_terminal_persons.append(terminal.vid)
    # 拿到的是整个控制链上的人排序，最总控制人在第一个
    controllers.sort(key=lambda c: (-c.hops, c.controller.vid))

    # 5. 团伙网络：控制链全体 person 的归属组织 + 组织全成员
    chain_persons = [s.vid for c in controllers for s in c.steps if s.kind == "person"]
    organizations: list[OrganizationDetail] = []
    via_map: dict[str, set[str]] = {}
    if chain_persons:
        out_edges = await repo.ago_edges(chain_persons, "affiliated_with", 1)
        # src 侧 person 已在控制链上（租户已验）；org 侧由 org_infos 租户过滤把关
        out_edges = [e for e in out_edges if e["src"] in infos]
        org_vids = sorted({e["dst"] for e in out_edges})
        if org_vids:
            in_edges = await repo.ago_edges(org_vids, "affiliated_with", 1, reversely=True)
            org_involved = set(org_vids) | {e["src"] for e in in_edges}
            org_infos = repo.tenant_filter_infos(
                org_involved, await repo.afetch_vertices(org_involved), eid
            )
            for e in out_edges:
                via_map.setdefault(e["dst"], set()).add(e["src"])
            for ov in org_vids:
                oinfo = org_infos.get(ov)
                if not oinfo:
                    continue
                oprops = oinfo["props"]
                members = [
                    PersonBrief(
                        vid=e["src"],
                        name=(org_infos.get(e["src"], {}).get("props") or {}).get("name"),
                        role=(e.get("eprops") or {}).get("role"),
                        risk_level=(org_infos.get(e["src"], {}).get("props") or {}).get("risk_level"),
                    )
                    for e in in_edges
                    if e["dst"] == ov and e["src"] in org_infos
                ]
                organizations.append(OrganizationDetail(
                    vid=ov,
                    org_name=oprops.get("org_name"),
                    org_type=oprops.get("org_type"),
                    threat_level=oprops.get("threat_level"),
                    members=members,
                    via_persons=sorted(via_map.get(ov, set())),
                ))

    # 6. 套牌时间线（边按 swapped_at 升序展平；链上全部身份进入地缘聚合）
    sleeve_timeline = [
        SleeveSwapRecord(
            swapped_at=(e.get("eprops") or {}).get("swapped_at"),
            old_id=(e.get("eprops") or {}).get("old_id"),
            new_id=(e.get("eprops") or {}).get("new_id"),
            from_vid=e["src"],
            to_vid=e["dst"],
            to_name=(infos.get(e["dst"], {}).get("props") or {}).get("name"),
        )
        for e in sleeve_edges
        if e["src"] in infos and e["dst"] in infos
    ]
    sleeve_timeline.sort(key=lambda r: (r.swapped_at or "", r.to_vid))

    # 7. 地缘规律：起点 + 套牌链全部身份的 frequents 聚合
    geo_pattern: list[GeoPoint] = []
    identity_vids = sorted(
        {start_vid} | {r.to_vid for r in sleeve_timeline} | {r.from_vid for r in sleeve_timeline}
    )
    freq_edges = await repo.ago_edges(identity_vids, "frequents", 1)
    if freq_edges:
        loc_vids = sorted({e["dst"] for e in freq_edges})
        loc_infos = repo.tenant_filter_infos(
            loc_vids, await repo.afetch_vertices(loc_vids), eid
        )
        agg: dict[str, dict[str, Any]] = {}
        for e in freq_edges:
            lv = e["dst"]
            if lv not in loc_infos or e["src"] not in infos:
                continue
            p = e.get("eprops") or {}
            a = agg.setdefault(lv, {
                "total_frequency": 0, "time_windows": set(),
                "last_seen": None, "visited_by": set(),
            })
            a["total_frequency"] += int(p.get("frequency") or 0)
            if p.get("time_window"):
                a["time_windows"].add(str(p["time_window"]))
            if p.get("last_seen"):
                if a["last_seen"] is None or str(p["last_seen"]) > a["last_seen"]:
                    a["last_seen"] = str(p["last_seen"])
            a["visited_by"].add(e["src"])
        for lv, a in agg.items():
            lprops = loc_infos[lv]["props"]
            geo_pattern.append(GeoPoint(
                vid=lv,
                loc_name=lprops.get("loc_name"),
                loc_type=lprops.get("loc_type"),
                lon=lprops.get("lon"),
                lat=lprops.get("lat"),
                risk_flag=lprops.get("risk_flag"),
                total_frequency=a["total_frequency"],
                time_windows=sorted(a["time_windows"]),
                last_seen=a["last_seen"],
                visited_by=sorted(a["visited_by"]),
            ))
        geo_pattern.sort(key=lambda g: (-g.total_frequency, g.vid))

    # 8. 报告组装
    sprops = infos[start_vid]["props"]
    return TargetBackgroundReport(
        surface_identity=SurfaceIdentity(vid=start_vid, **{
            k: v for k, v in sprops.items() if k != "enterprise_id"
        }),
        controllers=controllers,
        organizations=organizations,
        sleeve_timeline=sleeve_timeline,
        geo_pattern=geo_pattern,
    )


# ==========================================
# 浏览 / 写入 / 运维
# ==========================================

async def aget_vertex_detail(*, enterprise_id: int, vid: str) -> dict[str, Any]:
    eid = _require_enterprise_id(enterprise_id)
    return await repo.aget_vertex_detail(vid, eid=eid)


async def alist_targets(
    *, enterprise_id: int, target_type: str | None = None,
    limit: int = 50, offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    eid = _require_enterprise_id(enterprise_id)
    return await repo.alist_targets(
        eid=eid, target_type=target_type, limit=limit, offset=offset
    )


async def acreate_vertex(*, enterprise_id: int, payload: VertexCreate) -> dict[str, Any]:
    """写入顶点：注入企业归属；已存在（同 vid）→ 409。"""
    eid = _require_enterprise_id(enterprise_id)
    vid = repo.validate_identifier(payload.vid)
    if await repo.avertex_exists(vid, eid=eid):
        raise GraphVertexExistsError(f"vertex {vid} already exists")
    props = {**payload.props, "enterprise_id": eid}
    await repo.acreate_vertex(vid, payload.tag, props)
    return {"vid": vid, "tag": payload.tag}


async def acreate_edge(*, enterprise_id: int, payload: EdgeCreate) -> dict[str, Any]:
    """写入边：端点必须已存在且属于当前企业（否则 404，不泄露存在性）。"""
    eid = _require_enterprise_id(enterprise_id)
    src = repo.validate_identifier(payload.src_vid)
    dst = repo.validate_identifier(payload.dst_vid)
    for v in (src, dst):
        if not await repo.avertex_exists(v, eid=eid):
            raise GraphTargetNotFoundError(f"vertex {v} not found")
    await repo.acreate_edge(src, payload.edge_type, dst, payload.props)
    return {"src_vid": src, "dst_vid": dst, "edge_type": payload.edge_type}


async def aensure_schema_wrapped() -> dict[str, Any]:
    return await aensure_schema()


async def aseed_enterprise(*, enterprise_id: int) -> dict[str, Any]:
    """seed（dev 演示）：幂等清空重插。复用 seed.py 数据常量。"""
    from app.agent.rag.graph_rag.seed import _EID1_EDGES, _EID1_VERTICES, _EID2_EDGES, _EID2_VERTICES
    eid = _require_enterprise_id(enterprise_id)
    vertices = _EID1_VERTICES if eid == 1 else _EID2_VERTICES
    edges = _EID1_EDGES if eid == 1 else _EID2_EDGES
    await aensure_schema()
    deleted = await repo.aclear_enterprise(eid)
    for vid, tag, props in vertices:
        await repo.acreate_vertex(vid, tag, props)
    for src, edge, dst, props in edges:
        await repo.acreate_edge(src, edge, dst, props)
    logger.info("graph_rag seeded enterprise %d (%d vertices, %d edges)", eid, len(vertices), len(edges))
    return {"enterprise_id": eid, "vertices": len(vertices), "edges": len(edges), "deleted_stale": deleted}


async def ahealth() -> GraphHealthOut:
    latency = await aping()
    return GraphHealthOut(space=settings.graph_rag_space, latency_ms=round(latency, 1))
