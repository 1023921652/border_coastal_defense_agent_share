"""dev 测试用：在 defense 5 表里生成近 3 天的分散时序数据。

与 seed.py 的区别：
- seed.py：当前时间戳的"快照式"静态数据（无时间分布）
- seed_3days.py：近期密集型（60% / 30% / 10%）3 天时序数据，专为前端图表/态势面板压测

规模（小规模，1-2s 完成）：
  - 3 域 × 5 防区 = 15 zone
  - 3 域 × 4 设备 = 12 device
  - 3 天 × 25 目标/天 = 75 target（去重后 ~70）
  - 每目标 1-3 评估 = ~120 assessment（70% target 被评估）
  - 每设备 3-8 次状态变更 = ~80 status_history

幂等：每次先 DELETE WHERE enterprise_id=:eid 清旧数据再插。
必须指定 enterprise-id；流程被 with_tenant_context 包裹（租户隔离）。

用法：
    uv run python -m app.agent.defense.seed_3days --enterprise-id 1
    uv run python -m app.agent.defense.seed_3days --enterprise-id 1 --force   # 跳过企业存在性检查
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import random
import sys
from datetime import timedelta
from typing import Any

from sqlalchemy import insert, text

from app.core.config import settings
from app.core.tenant import with_tenant_context
from app.core.time import now_bj_naive
from app.db.mysql.session import async_session_factory, engine

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

# 固定随机源，dev 数据可重复
random.seed(42)

EID_DEFAULT = 1

# ============ 防区配置（3 域 × 5 防区 = 15）============
# (domain, level, code_suffix, name, lon, lat, response_level)
ZONES_SPEC: list[tuple[str, str, str, str, float, float, str]] = [
    # vessel 域 5 个
    ("vessel", "core",       "SEA_CORE_01", "东海核心海域",   122.5, 30.0, "high"),
    ("vessel", "warning",    "SEA_WARN_01", "东海警戒海域",   124.0, 30.5, "medium"),
    ("vessel", "monitoring", "SEA_MON_01",  "东海监控海域",   125.5, 30.0, "low"),
    ("vessel", "monitoring", "SEA_MON_02",  "南海监控海域",   115.0, 15.0, "low"),
    ("vessel", "far_sea",    "SEA_FAR_01",  "远海前出海域",   130.0, 35.0, "critical"),
    # air 域 5 个
    ("air", "core",       "AIR_CORE_01", "首都空域核心",     116.4, 39.9, "critical"),
    ("air", "warning",    "AIR_WARN_01", "华北警戒空域",     117.0, 40.0, "high"),
    ("air", "monitoring", "AIR_MON_01",  "华东监控空域",     121.0, 31.0, "medium"),
    ("air", "monitoring", "AIR_MON_02",  "华南监控空域",     113.0, 23.0, "medium"),
    ("air", "far_sea",    "AIR_FAR_01",  "远海防空识别区",   125.0, 25.0, "high"),
    # border 域 5 个
    ("border", "core",       "BDR_CORE_01", "西南边防核心",   100.0, 22.0, "high"),
    ("border", "warning",    "BDR_WARN_01", "西北边防警戒",   87.0, 43.0,  "medium"),
    ("border", "monitoring", "BDR_MON_01",  "东北边境监控",   120.0, 48.0, "low"),
    ("border", "monitoring", "BDR_MON_02",  "北疆监控",       90.0, 47.0,  "low"),
    ("border", "far_sea",    "BDR_FAR_01",  "边境纵深前出",   75.0, 38.0,  "low"),
]

# ============ 设备配置（12 台）============
# (domain, device_type, code, name, zone_suffix, lon, lat)
DEVICES_SPEC: list[tuple[str, str, str, str, str, float, float]] = [
    # vessel
    ("vessel", "radar",  "RADAR_S01", "海警雷达1号",   "SEA_CORE_01", 122.6, 30.1),
    ("vessel", "ais",    "AIS_S01",   "AIS基站1号",    "SEA_CORE_01", 122.6, 30.1),
    ("vessel", "sonar",  "SONAR_S01", "海底声呐1号",   "SEA_WARN_01", 124.0, 30.5),
    ("vessel", "radar",  "RADAR_S02", "海警雷达2号",   "SEA_MON_02",  115.0, 15.0),
    # air
    ("air", "radar",   "RADAR_A01", "空情雷达1号",   "AIR_CORE_01", 116.5, 39.9),
    ("air", "adsb",    "ADSB_A01",  "ADS-B接收1号",  "AIR_CORE_01", 116.5, 39.9),
    ("air", "optical", "OPT_A01",   "光电观测1号",   "AIR_WARN_01", 117.0, 40.0),
    ("air", "radar",   "RADAR_A02", "空情雷达2号",   "AIR_MON_01",  121.0, 31.0),
    # border
    ("border", "radar",   "RADAR_B01", "边境雷达1号", "BDR_CORE_01", 100.0, 22.0),
    ("border", "optical", "OPT_B01",   "边境光电1号", "BDR_WARN_01", 87.0,  43.0),
    ("border", "radar",   "RADAR_B02", "边境雷达2号", "BDR_MON_01",  120.0, 48.0),
    ("border", "optical", "OPT_B02",   "边境光电2号", "BDR_MON_02",  90.0,  47.0),
]

TARGET_TYPES: dict[str, list[str]] = {
    "vessel": ["战斗舰", "护卫舰", "潜艇", "巡逻艇", "渔船", "商船"],
    "air":    ["战斗机", "轰炸机", "侦察机", "无人机", "运输机", "客机"],
    "border": ["装甲车", "巡逻兵", "运输车", "步兵班", "工程车"],
}

ANOMALIES_POOL = ["ais_off", "no_transponder", "zigzag", "loiter", "speed_anomaly", "alt_anomaly"]

LEVELS = ["low", "medium", "high", "critical"]

LEVEL_SCORE_RANGE = {
    "low":      (0, 30),
    "medium":   (30, 60),
    "high":     (60, 85),
    "critical": (85, 100),
}

DOMAIN_ROOT = {"vessel": "SEA", "air": "AIR", "border": "BDR"}


def gen_zone_path(domain: str, suffix: str) -> str:
    return f"/ROOT/{DOMAIN_ROOT[domain]}/{suffix}/"


def rand_time_in_last_3_days(now):
    """近期密集型分布：60% in 0-24h, 30% in 24-48h, 10% in 48-72h."""
    r = random.random()
    if r < 0.6:
        offset_hours = random.uniform(0, 24)
    elif r < 0.9:
        offset_hours = random.uniform(24, 48)
    else:
        offset_hours = random.uniform(48, 72)
    return now - timedelta(hours=offset_hours)


async def _enterprise_exists(s, eid: int) -> bool:
    rows = await s.execute(
        text("SELECT COUNT(*) FROM auth_enterprises WHERE id = :eid"),
        {"eid": eid},
    )
    return int(rows.scalar() or 0) > 0


async def _clear_defense_tables(s, eid: int) -> None:
    """清旧数据（同 eid 范围）。FK 顺序：先 history/assessment → target/device → zone。"""
    for tbl in [
        "defense_device_status_history",
        "defense_threat_assessments",
        "defense_targets",
        "defense_devices",
        "defense_zones",
    ]:
        await s.execute(
            text(f"DELETE FROM {tbl} WHERE enterprise_id = :eid"),
            {"eid": eid},
        )
    logger.info("cleared existing defense rows for eid=%d", eid)


async def _seed(eid: int) -> dict[str, int]:
    now = now_bj_naive()

    # ============ zones ============
    zones_data: list[dict[str, Any]] = []
    for domain, level, suffix, name, lon, lat, resp in ZONES_SPEC:
        zones_data.append({
            "enterprise_id": eid,
            "zone_code": suffix,
            "zone_name": name,
            "zone_level": level,
            "domain_type": domain,
            "zone_path": gen_zone_path(domain, suffix),
            "parent_zone_code": None,
            "center_lon": lon,
            "center_lat": lat,
            "min_altitude": 0 if domain == "air" else None,
            "max_altitude": 15000 if domain == "air" else None,
            "threat_response_level": resp,
            "status": 1,
            "remark": f"测试防区 {name}",
        })

    # ============ devices ============
    devices_data: list[dict[str, Any]] = []
    for domain, dtype, code, name, zone_suffix, lon, lat in DEVICES_SPEC:
        # 75% online / 10% offline / 10% fault / 5% maintenance
        r = random.random()
        if r < 0.75:
            status, hb_offset = "online", timedelta(minutes=random.randint(1, 30))
        elif r < 0.85:
            status, hb_offset = "offline", timedelta(hours=random.randint(2, 48))
        elif r < 0.95:
            status, hb_offset = "fault", timedelta(hours=random.randint(1, 12))
        else:
            status, hb_offset = "maintenance", timedelta(minutes=random.randint(10, 240))
        devices_data.append({
            "enterprise_id": eid,
            "device_code": code,
            "device_name": name,
            "device_type": dtype,
            "domain_type": domain,
            "zone_code": zone_suffix,
            "longitude": lon,
            "latitude": lat,
            "altitude": 50 if domain != "vessel" else None,
            "coverage_radius": 50000 if dtype == "radar" else (30000 if dtype == "ais" else 20000),
            "start_angle": 0,
            "end_angle": 360,
            "status": status,
            "last_heartbeat_at": now - hb_offset if status != "maintenance" else None,
            "installed_at": now - timedelta(days=random.randint(30, 365)),
            "remark": f"测试设备 {name}",
        })

    # ============ targets ============
    target_zones = [
        (z["zone_code"], z["center_lon"], z["center_lat"], z["domain_type"])
        for z in zones_data
    ]
    device_codes = [d["device_code"] for d in devices_data]

    targets_data: list[dict[str, Any]] = []
    seen_tracks: set[tuple[int, str, int]] = set()
    target_count_target = 75
    attempts = 0
    while len(targets_data) < target_count_target and attempts < target_count_target * 3:
        attempts += 1
        zc, zlon, zlat, domain = random.choice(target_zones)
        ttype = random.choice(TARGET_TYPES[domain])
        detected = rand_time_in_last_3_days(now)
        # 防唯一键冲突
        track_id = f"TRK-{domain[0].upper()}{random.randint(1000, 9999)}"
        track_seq = random.randint(1, 5)
        k = (eid, track_id, track_seq)
        if k in seen_tracks:
            track_seq = max(s for (_, _, s) in [kk for kk in seen_tracks if kk[1] == track_id]) + 1
            k = (eid, track_id, track_seq)
        seen_tracks.add(k)

        # ~30% 目标未评估（threat_level=NULL），覆盖"未评估目标"业务场景
        threat_level = random.choice(LEVELS + [None, None, None])

        targets_data.append({
            "enterprise_id": eid,
            "domain": domain,
            "track_id": track_id,
            "track_seq": track_seq,
            "target_code": f"T-{len(targets_data) + 1:04d}",
            "target_type": ttype,
            "mmsi": f"{random.randint(400000000, 799999999)}" if domain == "vessel" else None,
            "flight_id": f"FLT{random.randint(100, 999)}" if domain == "air" else None,
            "longitude": round(zlon + random.uniform(-2, 2), 6),
            "latitude": round(zlat + random.uniform(-2, 2), 6),
            "altitude": round(random.uniform(1000, 12000), 2) if domain == "air" else None,
            "speed": round(random.uniform(50, 1200), 2) if domain == "air" else round(random.uniform(0, 60), 2),
            "heading": round(random.uniform(0, 360), 2),
            "zone_code": zc,
            "threat_level": threat_level,
            "source_device_code": random.choice(device_codes),
            "source_type": random.choice(["radar", "ais", "adsb", "optical", "sonar", "manual"]),
            "confidence": round(random.uniform(0.6, 1.0), 2),
            "anomalies": random.sample(ANOMALIES_POOL, k=random.randint(0, 2)),
            "detected_at": detected,
            "received_at": detected + timedelta(seconds=random.randint(0, 30)),
        })

    # ============ assessments（70% 目标各 1-3 条）============
    # 注意：target_id 需要在 target INSERT 后才知道，分两阶段提交

    # ============ status_history（每设备 3-8 次）============
    status_history_data: list[dict[str, Any]] = []
    for d in devices_data:
        n = random.randint(3, 8)
        cur_status = "online"
        changes = sorted([rand_time_in_last_3_days(now) for _ in range(n)])
        for t_changed in changes:
            new_status = random.choices(
                ["online", "offline", "fault", "maintenance"],
                weights=[0.65, 0.15, 0.12, 0.08],
            )[0]
            status_history_data.append({
                "enterprise_id": eid,
                "device_code": d["device_code"],
                "prev_status": cur_status,
                "new_status": new_status,
                "changed_at": t_changed,
                "reason": random.choice(["heartbeat_timeout", "manual_op", "initial_deploy", "fault_recover"]),
            })
            cur_status = new_status

    # ============ 批量 INSERT（两阶段）============
    from app.agent.defense.models import (
        DefenseZone, DefenseDevice, DefenseTarget,
        DefenseThreatAssessment, DefenseDeviceStatusHistory,
    )

    # 阶段 1：zones / devices / targets / status_history
    async with async_session_factory() as s:
        async with s.begin():
            if zones_data:
                await s.execute(insert(DefenseZone).values(zones_data))
            if devices_data:
                await s.execute(insert(DefenseDevice).values(devices_data))
            if targets_data:
                await s.execute(insert(DefenseTarget).values(targets_data))
            if status_history_data:
                await s.execute(insert(DefenseDeviceStatusHistory).values(status_history_data))

    # 阶段 2：拉 (track_id, id) 映射 → 生成 assessments → INSERT
    track_to_id: dict[tuple[str, int], int] = {}
    if targets_data:
        async with async_session_factory() as s:
            async with s.begin():
                rows = (await s.execute(
                    text(
                        "SELECT id, track_id, track_seq FROM defense_targets "
                        "WHERE enterprise_id = :eid",
                    ),
                    {"eid": eid},
                )).all()
                for r in rows:
                    track_to_id[(r[1], r[2])] = int(r[0])

    assessments_data: list[dict[str, Any]] = []
    for t in targets_data:
        # 70% 目标被评估
        if random.random() > 0.7:
            continue
        n = random.randint(1, 3)
        for _ in range(n):
            level = random.choices(LEVELS, weights=[40, 30, 20, 10])[0]
            score_lo, score_hi = LEVEL_SCORE_RANGE[level]
            final = round(random.uniform(score_lo, score_hi), 2)
            raw = round(final + random.uniform(-5, 5), 3)
            assessed_at = t["detected_at"] + timedelta(minutes=random.randint(1, 600))
            if assessed_at > now:
                assessed_at = now - timedelta(minutes=random.randint(1, 60))
            assessments_data.append({
                "enterprise_id": eid,
                "target_id": track_to_id.get((t["track_id"], t["track_seq"]), 0),
                "track_id": t["track_id"],
                "domain": t["domain"],
                "zone_code": t["zone_code"],
                "factor_p": round(random.uniform(0.5, 2.0), 3),
                "factor_a": round(random.uniform(0.5, 2.0), 3),
                "factor_c": round(random.uniform(0.5, 2.0), 3),
                "factor_t": round(random.uniform(0.5, 2.0), 3),
                "raw_score": max(0, min(100, raw)),
                "final_score": max(0, min(100, final)),
                "threat_level": level,
                "distance_km": round(random.uniform(0.5, 200), 2),
                "eta_minutes": round(random.uniform(0, 240), 2),
                "algo_version": "1.0",
                "triggered_by": "1",
                "assessed_at": assessed_at,
            })

    if assessments_data:
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(insert(DefenseThreatAssessment).values(assessments_data))

    return {
        "zones": len(zones_data),
        "devices": len(devices_data),
        "targets": len(targets_data),
        "assessments": len(assessments_data),
        "status_history": len(status_history_data),
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description="seed 3-day mock defense data (eid-scoped)")
    parser.add_argument("--enterprise-id", type=int, required=True, help="目标 enterprise_id")
    parser.add_argument("--force", action="store_true", help="跳过企业存在性校验")
    args = parser.parse_args()

    eid = args.enterprise_id

    if not settings.defense_tenant_isolation_enabled:
        logger.warning("defense_tenant_isolation_enabled=False; tenant filter disabled")

    # 企业存在性校验
    if not args.force:
        async with async_session_factory() as s:
            async with s.begin():
                if not await _enterprise_exists(s, eid):
                    logger.error(
                        "enterprise id=%d does not exist; "
                        "bootstrap first or pass --force",
                        eid,
                    )
                    return 2

    try:
        async with with_tenant_context(tenant_id=eid, user_id=0, scopes=["*"]):
            # 先清旧数据
            async with async_session_factory() as s:
                async with s.begin():
                    await _clear_defense_tables(s, eid)

            counts = await _seed(eid)

        logger.info("=" * 60)
        logger.info("seed_3days OK (eid=%d):", eid)
        for k, v in counts.items():
            logger.info("  %-18s %d rows", k, v)
        logger.info("=" * 60)
        return 0
    except Exception:
        logger.exception("seed_3days failed")
        return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
