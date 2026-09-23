"""战术知识图谱模拟数据 seed 脚本（NebulaGraph，dev 演示用，prod 禁止）。

金标穿透链（enterprise 1，检索入口 identifier="2317789"）：
  套牌船链：t_MMSI4128830 →(swap 2024-11)→ t_MMSI2317789
            →(swap 2025-06)→ t_MMSI5129967 →(swap 2025-08)→ t_FISH2025011
  控制链：  t_MMSI2317789 →(0.90)→ p_lin（挂名代理）
            →(0.75)→ p_zheng（白手套）→(0.90)→ p_chen（幕后控制人）
            端到端置信度 = 0.9 × 0.75 × 0.9 = 0.6075
  团伙：    o_ring01 走私团伙 5 成员（chen/zheng/lin/wu/huang）
  地缘：    4 个常出没点（frequency 45/28/15/9，夜间时段为主）

幂等性：先 LOOKUP 收集该企业全部 vid → DELETE VERTEX WITH EDGE → 重插。
用法：
    uv run python -m app.agent.rag.graph_rag.seed --enterprise-id 1
    # 企业不存在 → exit 2；--force 跳过企业校验
    uv run python -m app.agent.rag.graph_rag.seed --enterprise-id 999 --force
enterprise-id 2 固定灌入隔离测试小数据（1 target + 1 person + 1 边）。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import select

from app.agent.rag.graph_rag.nebula_client import aexecute, escape_ngql_str
from app.agent.rag.graph_rag.schema import aensure_schema
from app.auth.models import AuthEnterprise
from app.core.tenant import with_tenant_context
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# ============ 点数据：(vid, tag, props)；vid 前缀见 schema.py ============

_EID1_VERTICES: list[tuple[str, str, dict]] = [
    # ----- 套牌船链（同一实体船的 4 个历史身份）-----
    ("t_MMSI4128830", "target", {
        "enterprise_id": 1, "target_type": "ship", "name": "SEA GULL",
        "disguise_id": "4128830", "real_id": "", "flag": "BZ",
        "notes": "伯利兹籍杂货轮（2024-11 前身份）",
    }),
    ("t_MMSI2317789", "target", {
        "enterprise_id": 1, "target_type": "ship", "name": "LUCKY STAR",
        "disguise_id": "2317789", "real_id": "", "flag": "PA",
        "notes": "巴拿马籍货轮（当前检索入口；AIS 与船检档案不一致）",
    }),
    ("t_MMSI5129967", "target", {
        "enterprise_id": 1, "target_type": "ship", "name": "MEKONG TRADER",
        "disguise_id": "5129967", "real_id": "", "flag": "KH",
        "notes": "柬埔寨籍杂货船（2025-06 二次套牌身份）",
    }),
    ("t_FISH2025011", "target", {
        "enterprise_id": 1, "target_type": "ship", "name": "闽渔05117",
        "disguise_id": "FISH2025011", "real_id": "4128830", "flag": "CN",
        "notes": "伪装渔船（终态身份；real_id 回溯到最早真实登记）",
    }),
    # ----- 控制链人物 -----
    ("p_lin", "person", {
        "enterprise_id": 1, "name": "林某某", "id_card": "3502********0011",
        "role": "代理人", "risk_level": "medium",
        "notes": "挂名船东；名下 3 艘船均涉套牌",
    }),
    ("p_zheng", "person", {
        "enterprise_id": 1, "name": "郑某某", "id_card": "4403********0022",
        "role": "白手套", "risk_level": "high",
        "notes": "资金归集与船舶交易实际操盘人",
    }),
    ("p_chen", "person", {
        "enterprise_id": 1, "name": "陈某某", "id_card": "4406********0033",
        "role": "幕后控制人", "risk_level": "critical",
        "notes": "走私网络实际受益人；从不直接持有任何资产",
    }),
    ("p_wu", "person", {
        "enterprise_id": 1, "name": "吴某某", "id_card": "4451********0044",
        "role": "运输骨干", "risk_level": "high", "notes": "海上运输组织者",
    }),
    ("p_huang", "person", {
        "enterprise_id": 1, "name": "黄某某", "id_card": "4453********0055",
        "role": "岸上接应", "risk_level": "high", "notes": "码头卸货与望风",
    }),
    ("p_gao", "person", {
        "enterprise_id": 1, "name": "高某某", "id_card": "3508********0066",
        "role": "代理人", "risk_level": "low", "notes": "壳公司挂名法人（不知情）",
    }),
    # ----- 组织 -----
    ("o_ring01", "organization", {
        "enterprise_id": 1, "org_name": "南海油料走私网络", "org_type": "smuggling_ring",
        "threat_level": "critical", "notes": "5 人核心团伙，涉燃料与海砂走私",
    }),
    ("o_shell01", "organization", {
        "enterprise_id": 1, "org_name": "远洋渔业开发有限公司", "org_type": "shell_company",
        "threat_level": "medium", "notes": "洗钱与资产代持壳",
    }),
    # ----- 地点（经纬度为演示坐标）-----
    ("l_area_alpha", "location", {
        "enterprise_id": 1, "loc_name": "甲海峡夜间航道", "loc_type": "sea_area",
        "lon": 117.68, "lat": 15.32, "risk_flag": True,
    }),
    ("l_port_ghost", "location", {
        "enterprise_id": 1, "loc_name": "乙无名码头", "loc_type": "port",
        "lon": 116.91, "lat": 14.87, "risk_flag": True,
    }),
    ("l_area_beta", "location", {
        "enterprise_id": 1, "loc_name": "丙争议海域集结点", "loc_type": "sea_area",
        "lon": 115.42, "lat": 12.05, "risk_flag": True,
    }),
    ("l_fish_zone", "location", {
        "enterprise_id": 1, "loc_name": "丁渔区", "loc_type": "sea_area",
        "lon": 118.10, "lat": 15.02, "risk_flag": False,
    }),
    ("l_border_x", "location", {
        "enterprise_id": 1, "loc_name": "X 边境便道", "loc_type": "border_point",
        "lon": 106.72, "lat": 22.48, "risk_flag": True,
    }),
    ("l_port_trade", "location", {
        "enterprise_id": 1, "loc_name": "戊贸易港", "loc_type": "port",
        "lon": 113.55, "lat": 22.19, "risk_flag": False,
    }),
    # ----- 事件 -----
    ("e_case2023c", "event", {
        "enterprise_id": 1, "event_type": "illegal_activity",
        "title": "虚开渔业发票案", "occurred_at": "2023-05", "severity": "medium",
    }),
    ("e_case2024a", "event", {
        "enterprise_id": 1, "event_type": "illegal_activity",
        "title": "走私燃料案（涉案 800 吨）", "occurred_at": "2024-07", "severity": "critical",
    }),
    ("e_swap202411", "event", {
        "enterprise_id": 1, "event_type": "sleeve_swap",
        "title": "首次套牌改装（换 MMSI 与船旗）", "occurred_at": "2024-11", "severity": "high",
    }),
    ("e_case2025b", "event", {
        "enterprise_id": 1, "event_type": "illegal_activity",
        "title": "非法开采海砂案", "occurred_at": "2025-03", "severity": "high",
    }),
    ("e_swap202506", "event", {
        "enterprise_id": 1, "event_type": "sleeve_swap",
        "title": "二次改装并伪装渔船", "occurred_at": "2025-06", "severity": "high",
    }),
    # ----- 单跳演示目标 -----
    ("t_PLATE_MINA12345", "target", {
        "enterprise_id": 1, "target_type": "vehicle", "name": "重型厢式货车",
        "disguise_id": "闽A12345", "real_id": "", "flag": "CN",
        "notes": "套牌走私运输车（单跳控制演示）",
    }),
    ("t_PERSON_DING", "target", {
        "enterprise_id": 1, "target_type": "person", "name": "丁某某",
        "disguise_id": "ID_DING", "real_id": "", "flag": "CN",
        "notes": "可疑测绘人员（人员目标演示）",
    }),
]

# ============ 边数据：(src_vid, edge_type, dst_vid, props) ============

_EID1_EDGES: list[tuple[str, str, str, dict]] = [
    # 套牌链（时间线 2024-11 / 2025-06 / 2025-08）
    ("t_MMSI4128830", "sleeve_swap", "t_MMSI2317789",
     {"old_id": "4128830", "new_id": "2317789", "swapped_at": "2024-11"}),
    ("t_MMSI2317789", "sleeve_swap", "t_MMSI5129967",
     {"old_id": "2317789", "new_id": "5129967", "swapped_at": "2025-06"}),
    ("t_MMSI5129967", "sleeve_swap", "t_FISH2025011",
     {"old_id": "5129967", "new_id": "FISH2025011", "swapped_at": "2025-08"}),
    # 控制链（穿透：t → 代理人 → 白手套 → 幕后控制人）
    ("t_MMSI2317789", "controlled_by", "p_lin", {"confidence": 0.90, "since": "2024-11"}),
    ("t_MMSI5129967", "controlled_by", "p_zheng", {"confidence": 0.80, "since": "2025-06"}),
    ("p_lin", "controlled_by", "p_zheng", {"confidence": 0.75, "since": "2023-08"}),
    ("p_zheng", "controlled_by", "p_chen", {"confidence": 0.90, "since": "2020-05"}),
    # 团伙网络（5 成员 + 壳公司）
    ("p_chen", "affiliated_with", "o_ring01", {"role": "头目", "since": "2020-05"}),
    ("p_zheng", "affiliated_with", "o_ring01", {"role": "资金操盘", "since": "2021-02"}),
    ("p_lin", "affiliated_with", "o_ring01", {"role": "挂名代理", "since": "2023-08"}),
    ("p_wu", "affiliated_with", "o_ring01", {"role": "运输骨干", "since": "2022-04"}),
    ("p_huang", "affiliated_with", "o_ring01", {"role": "岸上接应", "since": "2022-11"}),
    ("p_chen", "affiliated_with", "o_shell01", {"role": "实际受益人", "since": "2021-09"}),
    ("p_gao", "affiliated_with", "o_shell01", {"role": "挂名法人", "since": "2021-09"}),
    # 涉案关联
    ("t_MMSI2317789", "involved_in", "e_case2024a", {"role": "运输工具"}),
    ("p_zheng", "involved_in", "e_case2024a", {"role": "主犯"}),
    ("p_wu", "involved_in", "e_case2024a", {"role": "从犯"}),
    ("t_MMSI5129967", "involved_in", "e_case2025b", {"role": "作业船舶"}),
    ("p_huang", "involved_in", "e_case2025b", {"role": "主犯"}),
    ("p_chen", "involved_in", "e_case2025b", {"role": "受益人"}),
    ("t_MMSI4128830", "involved_in", "e_swap202411", {"role": "改装前身份"}),
    ("t_MMSI2317789", "involved_in", "e_swap202411", {"role": "改装后身份"}),
    ("t_MMSI5129967", "involved_in", "e_swap202506", {"role": "改装前身份"}),
    ("t_FISH2025011", "involved_in", "e_swap202506", {"role": "伪装身份"}),
    ("p_gao", "involved_in", "e_case2023c", {"role": "挂名责任人"}),
    # 地缘规律（frequency 45/28/15/9 降序演示）
    ("t_MMSI2317789", "frequents", "l_area_alpha",
     {"frequency": 45, "time_window": "02:00-05:00", "last_seen": "2025-08-17"}),
    ("t_MMSI2317789", "frequents", "l_port_ghost",
     {"frequency": 28, "time_window": "23:00-04:00", "last_seen": "2025-08-20"}),
    ("t_MMSI5129967", "frequents", "l_area_beta",
     {"frequency": 15, "time_window": "01:00-04:00", "last_seen": "2025-08-25"}),
    ("t_FISH2025011", "frequents", "l_fish_zone",
     {"frequency": 9, "time_window": "05:00-08:00", "last_seen": "2025-09-02"}),
    # 单跳演示
    ("t_PLATE_MINA12345", "controlled_by", "p_wu", {"confidence": 0.70, "since": "2024-03"}),
    ("t_PLATE_MINA12345", "frequents", "l_border_x",
     {"frequency": 12, "time_window": "00:00-05:00", "last_seen": "2025-07-30"}),
    ("t_PERSON_DING", "controlled_by", "p_huang", {"confidence": 0.60, "since": "2024-09"}),
    ("t_PERSON_DING", "frequents", "l_port_trade",
     {"frequency": 6, "time_window": "09:00-18:00", "last_seen": "2025-06-11"}),
]

# ============ enterprise 2 隔离测试数据（租户隔离断言用）============

_EID2_VERTICES: list[tuple[str, str, dict]] = [
    ("t_MMSI9990001", "target", {
        "enterprise_id": 2, "target_type": "ship", "name": "ISOLATION PROBE",
        "disguise_id": "9990001", "real_id": "", "flag": "SG",
        "notes": "企业 2 隔离探针（跨租户检索应 404）",
    }),
    ("p_qian", "person", {
        "enterprise_id": 2, "name": "钱某某", "id_card": "3101********0077",
        "role": "代理人", "risk_level": "low", "notes": "企业 2 隔离探针人物",
    }),
]

_EID2_EDGES: list[tuple[str, str, str, dict]] = [
    ("t_MMSI9990001", "controlled_by", "p_qian", {"confidence": 0.50, "since": "2025-01"}),
]


def _props_literal(props: dict) -> str:
    """props dict → nGQL 括号内字面量（string 转义，int/float/bool 直写）。"""
    parts = []
    for v in props.values():
        if isinstance(v, str):
            parts.append(f'"{escape_ngql_str(v)}"')
        elif isinstance(v, bool):
            parts.append("true" if v else "false")
        else:
            parts.append(str(v))
    return ", ".join(parts)


def _vertex_insert(vid: str, tag: str, props: dict) -> str:
    keys = ", ".join(props.keys())
    return (
        f'INSERT VERTEX {tag}({keys}) VALUES "{escape_ngql_str(vid)}": '
        f"({_props_literal(props)})"
    )


def _edge_insert(src: str, edge: str, dst: str, props: dict) -> str:
    keys = ", ".join(props.keys())
    return (
        f'INSERT EDGE {edge}({keys}) VALUES "{escape_ngql_str(src)}" -> '
        f'"{escape_ngql_str(dst)}": ({", ".join(
            f'"{escape_ngql_str(v)}"' if isinstance(v, str) else
            ("true" if v is True else "false" if v is False else str(v))
            for v in props.values())})'
    )


async def _aclean_enterprise(eid: int) -> int:
    """收集该企业全部 vid → 批量 DELETE VERTEX WITH EDGE。返回删除数。

    注意：本服务端 LOOKUP WHERE 不支持 int 属性等值（SemanticError），
    因此按 tag 全量取回 vid + enterprise_id 两列，Python 侧过滤。
    """
    vids: list[str] = []
    for tag in ("target", "person", "organization", "location", "event"):
        rows = await aexecute(
            f"LOOKUP ON {tag} YIELD id(vertex) AS vid, {tag}.enterprise_id AS eid"
        )
        vids.extend(
            str(r["vid"]) for r in rows if r.get("eid") == eid
        )
    if not vids:
        return 0
    batch = 200  # 单条 DELETE 上限控制
    for i in range(0, len(vids), batch):
        chunk = ", ".join(f'"{escape_ngql_str(v)}"' for v in vids[i : i + batch])
        await aexecute(f"DELETE VERTEX {chunk} WITH EDGE", read_only=False)
    return len(vids)


async def _aseed_enterprise(eid: int) -> dict[str, int]:
    """清空该企业图数据并重插（幂等）。"""
    vertices = _EID1_VERTICES if eid == 1 else _EID2_VERTICES
    edges = _EID1_EDGES if eid == 1 else _EID2_EDGES

    deleted = await _aclean_enterprise(eid)
    if deleted:
        logger.info("enterprise %d: deleted %d stale vertices", eid, deleted)

    # 分步提交：先点后边（边依赖端点存在）
    for vid, tag, props in vertices:
        await aexecute(_vertex_insert(vid, tag, props), read_only=False)
    for src, edge, dst, props in edges:
        await aexecute(_edge_insert(src, edge, dst, props), read_only=False)
    logger.info(
        "enterprise %d: seeded %d vertices, %d edges", eid, len(vertices), len(edges)
    )
    return {"vertices": len(vertices), "edges": len(edges), "deleted_stale": deleted}


async def _aenterprise_exists(eid: int) -> bool:
    async with async_session_factory() as session:
        row = await session.execute(
            select(AuthEnterprise.id).where(AuthEnterprise.id == eid)
        )
        return row.scalar_one_or_none() is not None


async def main() -> int:
    parser = argparse.ArgumentParser(description="graph_rag 战术知识图谱 seed")
    parser.add_argument("--enterprise-id", type=int, required=True)
    parser.add_argument(
        "--force", action="store_true", help="跳过企业存在性检查（MySQL 不可达时）"
    )
    args = parser.parse_args()
    eid = int(args.enterprise_id)

    if not args.force:
        try:
            if not await _aenterprise_exists(eid):
                logger.error("enterprise %d not found in MySQL auth_enterprises", eid)
                return 2
        except Exception as e:  # MySQL 不可达：提示用 --force
            logger.error("enterprise check failed: %s (use --force to skip)", e)
            return 1

    async with with_tenant_context(tenant_id=eid, user_id=None):
        await aensure_schema()
        stats = await _aseed_enterprise(eid)
    logger.info("seed done: %s", stats)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
