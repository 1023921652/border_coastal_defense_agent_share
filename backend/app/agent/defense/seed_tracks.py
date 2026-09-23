"""航迹模拟数据 seed 脚本：为现有 12 个 track_id 各生成 72 条 track_seq（覆盖近 3 天）。

设计要点：
- 复用 seed.TARGETS 的最新观测（lon/lat/speed/heading/target_type 等）作为「终点」
- 按 heading 反方向、speed 大小反推 71 小时起点，再按时序线性插值 72 个航迹点
- track_seq=1 = 最早（72h 前）；track_seq=72 = 最新（当前）
- 几何近似：1° 纬度 ≈ 111km；1° 经度 ≈ 111 × cos(lat) km
- 直线均速：speed/heading 全程恒定；其余属性（zone_code/mmsi/flight_id/source_*/confidence/anomalies）
  继承自 seed.TARGETS 的最新观测值，全程不变
- threat_level 全程 None（让 PACT 评估后回写最新点）

幂等性：每次先 DELETE 该 enterprise 下 defense_targets 全部行，再插入。**不动**
defense_zones / defense_devices / defense_threat_assessments / defense_device_status_history，
所以可独立反复运行（不会清掉 seed.py 写入的其它表）。

用法（与 seed.py 一致）：
    uv run python -m app.agent.defense.seed_tracks --enterprise-id 1
    uv run python -m app.agent.defense.seed_tracks --enterprise-id 1 --force

前置：必须先跑 `python -m app.agent.defense.seed --enterprise-id <EID>`，否则
defense_zones / defense_devices 缺失，航迹数据虽然能写但 agent 查询会失败。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import sys
from datetime import timedelta, timezone
from datetime import datetime

from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.agent.defense.models import DefenseTarget
from app.agent.defense.seed import TARGETS, _target  # noqa: F401  复用 seed.py 现有数据
from app.auth.models import AuthEnterprise
from app.core.tenant import with_tenant_context
from app.db.mysql.session import async_session_factory, engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


# ============ 参数 ============
HOURS = 72            # 覆盖近 3 天
STEP_HOURS = 1        # 每 1 小时一条
POINTS = HOURS // STEP_HOURS  # 72 个航迹点 / 目标
MAX_TRACK_DIST_KM = 500.0  # 起点到终点最大直线距离（避免高速目标物理反推越界）


# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive


def _geo_offset(speed_kmh: float, heading_deg: float, lat: float, hours: float) -> tuple[float, float, float]:
    """给定 speed / heading / 起点纬度 / 时间，计算 (d_lon, d_lat, d_alt) 位移量（度/度/米）。

    - 北 = 0°，顺时针
    - 1° 纬度 ≈ 111 km
    - 1° 经度 ≈ 111 × cos(lat) km
    - altitude: 直线均速 → 高度恒定，d_alt=0

    返回单位：经度度数、纬度度数、米。
    """
    rad = math.radians(heading_deg)
    north_kmh = speed_kmh * math.cos(rad)   # 北向分量 km/h
    east_kmh = speed_kmh * math.sin(rad)    # 东向分量 km/h
    d_lat = north_kmh * hours / 111.0
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)  # 防极点除零
    d_lon = east_kmh * hours / (111.0 * cos_lat)
    return d_lon, d_lat, 0.0


def _gen_track_points(latest: dict) -> list[dict]:
    """从 seed.TARGETS 一条记录（视为最新观测），生成 72 条 track_seq 行。

    latest 字段（来自 seed._target()）：domain/track_id/track_seq=1/target_code/target_type/
    mmsi/flight_id/longitude/latitude/altitude/speed/heading/zone_code/threat_level=None/
    source_device_code/source_type/confidence/anomalies/detected_at=now - minutes_ago

    生成逻辑：
    - 终点 (lon_T, lat_T) = latest 当前位置（track_seq=POINTS）
    - 物理距离 = speed × (POINTS-1) × STEP_HOURS（72 小时航程）
      → 若 > MAX_TRACK_DIST_KM，截顶到 MAX_TRACK_DIST_KM（避免高速目标反推越界，
        如战斗机 1200km/h × 71h = 85000km 会跑到南极）
      → 实际位移按截顶后距离线性等分到 72 个点
      → 注意：speed 字段保留 latest.speed（PACT A 因子查表用），与实际位移解耦
    - track_seq=k (1..POINTS) 位置 = 起点 + (k-1) × 单步位移
    - detected_at_k = end_dt - (POINTS - k) × STEP_HOURS
    """
    lon_T = float(latest["longitude"])
    lat_T = float(latest["latitude"])
    speed = float(latest["speed"])
    heading = float(latest["heading"]) if latest.get("heading") is not None else 0.0
    alt = float(latest["altitude"]) if latest.get("altitude") is not None else None

    end_dt = latest["detected_at"]

    # 物理航程 vs 截顶航程
    physics_dist = speed * (POINTS - 1) * STEP_HOURS
    effective_dist = min(physics_dist, MAX_TRACK_DIST_KM)
    if physics_dist > MAX_TRACK_DIST_KM:
        logger.info(
            "  [track=%s] physics_dist=%.0fkm > cap=%.0fkm; truncating to cap "
            "(speed field unchanged for PACT)",
            latest["track_id"], physics_dist, MAX_TRACK_DIST_KM,
        )
    # 等效速度（仅用于轨迹生成；speed 字段保留 latest.speed）
    v_equivalent = effective_dist / ((POINTS - 1) * STEP_HOURS)

    # 单步位移（每小时，按等效速度）
    d_lon_1h, d_lat_1h, _ = _geo_offset(v_equivalent, heading, lat_T, STEP_HOURS)

    # 起点 = 终点 - (POINTS - 1) × 单步位移
    start_lon = lon_T - (POINTS - 1) * d_lon_1h
    start_lat = lat_T - (POINTS - 1) * d_lat_1h

    rows: list[dict] = []
    for k in range(1, POINTS + 1):
        lon_k = start_lon + (k - 1) * d_lon_1h
        lat_k = start_lat + (k - 1) * d_lat_1h
        # 经度循环到 [-180, 180]；纬度截断到 [-90, 90]（截顶后正常不会越界）
        lon_k = ((lon_k + 180.0) % 360.0) - 180.0
        lat_k = max(-90.0, min(90.0, lat_k))
        # detected_at: seq=k 时点 = end_dt - (POINTS - k) × STEP_HOURS
        dt_k = end_dt - timedelta(hours=(POINTS - k) * STEP_HOURS)

        rows.append({
            "domain": latest["domain"],
            "track_id": latest["track_id"],
            "track_seq": k,
            "target_code": latest.get("target_code") or latest["track_id"],
            "target_type": latest["target_type"],
            "mmsi": latest.get("mmsi"),
            "flight_id": latest.get("flight_id"),
            "longitude": round(lon_k, 6),
            "latitude": round(lat_k, 6),
            "altitude": alt,
            "speed": round(speed, 2),  # 保留 latest.speed（PACT 用）
            "heading": round(heading, 2),
            "zone_code": latest.get("zone_code"),
            "threat_level": None,
            "source_device_code": latest.get("source_device_code"),
            "source_type": latest.get("source_type", "manual"),
            "confidence": latest.get("confidence", 1.0),
            "anomalies": latest.get("anomalies"),
            "detected_at": dt_k,
        })
    return rows


def _build_all_rows() -> list[dict]:
    """对 seed.TARGETS 全部 12 条最新观测，逐一生成 72 点航迹，合并为大列表。"""
    all_rows: list[dict] = []
    for latest in TARGETS:
        all_rows.extend(_gen_track_points(latest))
    return all_rows


# ============ DB 操作 ============

async def _check_enterprise_exists(enterprise_id: int) -> AuthEnterprise | None:
    async with async_session_factory() as session:
        r = await session.execute(
            select(AuthEnterprise).where(AuthEnterprise.id == enterprise_id)
        )
        return r.scalar_one_or_none()


async def seed_tracks(enterprise_id: int) -> dict:
    """清空 defense_targets（仅该 enterprise）→ 插入 864 条航迹。事务化失败回滚。

    只 DELETE defense_targets；不动 zones/devices/assessments/history。
    """
    logger.info(
        "clearing defense_targets for enterprise_id=%d ...", enterprise_id
    )
    async with async_session_factory() as session:
        await session.execute(
            delete(DefenseTarget).where(
                DefenseTarget.enterprise_id == enterprise_id
            )
        )
        await session.commit()

    rows = _build_all_rows()
    logger.info(
        "inserting %d track points (12 tracks × %d points) ...",
        len(rows), POINTS,
    )

    async with with_tenant_context(
        tenant_id=enterprise_id, user_id=0, scopes=["*"]
    ):
        # 分批提交，每 200 条一批（避免单事务过大）
        BATCH = 200
        inserted = 0
        async with async_session_factory() as session:
            async with session.begin():
                for i, row in enumerate(rows):
                    session.add(DefenseTarget(**row, enterprise_id=enterprise_id))
                    inserted += 1
                    if inserted % BATCH == 0:
                        logger.info(
                            "  ... %d / %d inserted", inserted, len(rows)
                        )
        logger.info("=== SEED-TRACKS COMPLETE (enterprise_id=%d) ===", enterprise_id)
        return {
            "enterprise_id": enterprise_id,
            "tracks": len(TARGETS),
            "points_per_track": POINTS,
            "total_inserted": inserted,
        }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="seed 72-hour track history for existing 12 track_ids"
    )
    parser.add_argument(
        "--enterprise-id", type=int, required=True,
        help="目标 enterprise_id（必须预先在 auth_enterprises 表存在）",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="跳过企业存在性校验",
    )
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()
    if args.enterprise_id <= 0:
        logger.error("enterprise-id must be positive (got %d)", args.enterprise_id)
        sys.exit(2)

    if not args.force:
        ent = await _check_enterprise_exists(args.enterprise_id)
        if ent is None:
            logger.error(
                "enterprise id=%d not found; run seed.py first or use --force",
                args.enterprise_id,
            )
            sys.exit(2)
        logger.info(
            "target enterprise verified: id=%d slug=%s", ent.id, ent.slug
        )
    else:
        logger.warning("[--force] skipping enterprise existence check")

    try:
        stats = await seed_tracks(args.enterprise_id)
    except SQLAlchemyError as e:
        logger.exception("[seed_tracks] DB error: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.exception("[seed_tracks] unexpected error: %s", e)
        sys.exit(1)

    # 简单验证
    try:
        async with async_session_factory() as session:
            r = await session.execute(
                text(
                    "SELECT COUNT(*) FROM defense_targets "
                    "WHERE enterprise_id = :eid"
                ),
                {"eid": args.enterprise_id},
            )
            total = r.scalar()
            r = await session.execute(
                text(
                    "SELECT track_id, MIN(detected_at) AS first_seen, "
                    "MAX(detected_at) AS last_seen, COUNT(*) AS cnt "
                    "FROM defense_targets WHERE enterprise_id = :eid "
                    "GROUP BY track_id ORDER BY track_id"
                ),
                {"eid": args.enterprise_id},
            )
            per_track = r.fetchall()
        logger.info("verify: total_targets=%d", total)
        logger.info("per-track summary:")
        for row in per_track:
            logger.info(
                "  %s: %d points, %s ~ %s",
                row[0], row[3], row[1], row[2],
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
