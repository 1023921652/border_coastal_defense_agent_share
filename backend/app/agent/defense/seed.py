"""模拟数据 seed 脚本：边海空防业务表 + PACT 评估测试数据。

设计目标：
- 防区树含 3 个域（边/海/空），每个域至少 2 级（核心 + 警戒/外围）
- 设备分布在不同防区（雷达/光电/AIS/ADSB/声呐全覆盖）
- 目标覆盖不同 PACT 评分场景：critical / high / medium / low

幂等性：每次运行前清空 5 张表（TRUNCATE），再插入。
适用：dev 环境初始化数据；prod 禁止运行。

用法（v10：必须显式指定 enterprise_id）：
    # 企业不存在 → exit 2
    uv run python -m app.agent.defense.seed --enterprise-id 999

    # 企业存在 → 成功
    uv run python -m app.agent.defense.seed --enterprise-id 1

    # 跳过企业校验（如 RBAC 表与 defense 表不在同一 DB）
    uv run python -m app.agent.defense.seed --enterprise-id 1 --force

异常路径：
    - 企业不存在 → exit 2
    - DB 连接失败 → SQLAlchemyError 抛出，exit 1
    - 部分插入失败 → 事务回滚，整批不写入（幂等保证）
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.auth.models import AuthEnterprise
from app.core.tenant import with_tenant_context
from app.db.mysql.session import async_session_factory, engine
from app.agent.defense.models import (
    DefenseDevice,
    DefenseDeviceStatusHistory,
    DefenseTarget,
    DefenseThreatAssessment,
    DefenseZone,
)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive
# ============ 防区树（zone_path 物化路径）============
ZONES: list[dict] = [
    # 顶层（虚拟根，便于 LIKE 查询）
    {
        "zone_code": "ROOT", "zone_name": "总防区", "zone_level": "monitoring",
        "domain_type": "joint", "zone_path": "/ROOT/", "parent_zone_code": None,
        "center_lon": 115.0, "center_lat": 15.0, "threat_response_level": "low",
    },
    # ===== 海防域（以黄岩岛 117.75, 15.18 为核心）=====
    {
        "zone_code": "SEA", "zone_name": "海防域", "zone_level": "monitoring",
        "domain_type": "vessel", "zone_path": "/ROOT/SEA/", "parent_zone_code": "ROOT",
        "center_lon": 117.0, "center_lat": 15.0, "threat_response_level": "medium",
    },
    {
        "zone_code": "SEA_CORE_01", "zone_name": "黄岩岛核心防护区",
        "zone_level": "core", "domain_type": "vessel",
        "zone_path": "/ROOT/SEA/SEA_CORE_01/", "parent_zone_code": "SEA",
        "center_lon": 117.75, "center_lat": 15.18,
        "threat_response_level": "critical",
    },
    {
        "zone_code": "SEA_WARN_01", "zone_name": "黄岩岛警戒区",
        "zone_level": "warning", "domain_type": "vessel",
        "zone_path": "/ROOT/SEA/SEA_WARN_01/", "parent_zone_code": "SEA",
        "center_lon": 117.50, "center_lat": 15.50,
        "threat_response_level": "high",
    },
    {
        "zone_code": "SEA_MON_01", "zone_name": "中沙监控区",
        "zone_level": "monitoring", "domain_type": "vessel",
        "zone_path": "/ROOT/SEA/SEA_MON_01/", "parent_zone_code": "SEA",
        "center_lon": 115.0, "center_lat": 15.0,
        "threat_response_level": "medium",
    },
    # ===== 空防域（以南沙 115.0, 10.0 为例）=====
    {
        "zone_code": "AIR", "zone_name": "空防域", "zone_level": "monitoring",
        "domain_type": "air", "zone_path": "/ROOT/AIR/", "parent_zone_code": "ROOT",
        "center_lon": 115.0, "center_lat": 10.0, "threat_response_level": "medium",
        "min_altitude": 0, "max_altitude": 15000,
    },
    {
        "zone_code": "AIR_CORE_01", "zone_name": "南沙空域核心区",
        "zone_level": "core", "domain_type": "air",
        "zone_path": "/ROOT/AIR/AIR_CORE_01/", "parent_zone_code": "AIR",
        "center_lon": 115.0, "center_lat": 10.0,
        "min_altitude": 0, "max_altitude": 12000,
        "threat_response_level": "critical",
    },
    {
        "zone_code": "AIR_WARN_01", "zone_name": "南沙空域警戒区",
        "zone_level": "warning", "domain_type": "air",
        "zone_path": "/ROOT/AIR/AIR_WARN_01/", "parent_zone_code": "AIR",
        "center_lon": 114.0, "center_lat": 11.0,
        "min_altitude": 0, "max_altitude": 15000,
        "threat_response_level": "high",
    },
    {
        "zone_code": "AIR_FAR_01", "zone_name": "远海空域外围区",
        "zone_level": "far_sea", "domain_type": "air",
        "zone_path": "/ROOT/AIR/AIR_FAR_01/", "parent_zone_code": "AIR",
        "center_lon": 118.0, "center_lat": 12.0,
        "min_altitude": 0, "max_altitude": 18000,
        "threat_response_level": "low",
    },
    # ===== 边防域（以云南边境 105.0, 23.0 为例）=====
    {
        "zone_code": "BORDER", "zone_name": "边防域", "zone_level": "monitoring",
        "domain_type": "border", "zone_path": "/ROOT/BORDER/", "parent_zone_code": "ROOT",
        "center_lon": 105.0, "center_lat": 23.0, "threat_response_level": "medium",
    },
    {
        "zone_code": "BORDER_CORE_01", "zone_name": "边境核心区",
        "zone_level": "core", "domain_type": "border",
        "zone_path": "/ROOT/BORDER/BORDER_CORE_01/", "parent_zone_code": "BORDER",
        "center_lon": 105.0, "center_lat": 23.0,
        "threat_response_level": "critical",
    },
    {
        "zone_code": "BORDER_WARN_01", "zone_name": "边境警戒区",
        "zone_level": "warning", "domain_type": "border",
        "zone_path": "/ROOT/BORDER/BORDER_WARN_01/", "parent_zone_code": "BORDER",
        "center_lon": 104.8, "center_lat": 22.8,
        "threat_response_level": "high",
    },
]


# ============ 设备 ============
DEVICES: list[dict] = [
    {
        "device_code": "RADAR_AIR_001", "device_name": "南沙对空警戒雷达",
        "device_type": "radar", "domain_type": "air", "zone_code": "AIR_CORE_01",
        "longitude": 115.0, "latitude": 10.0, "altitude": 50.0,
        "coverage_radius": 200000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "online", "last_heartbeat_at": _utcnow_naive(),
        "installed_at": _utcnow_naive() - timedelta(days=365),
    },
    {
        "device_code": "RADAR_SEA_001", "device_name": "黄岩岛海上警戒雷达",
        "device_type": "radar", "domain_type": "vessel", "zone_code": "SEA_CORE_01",
        "longitude": 117.75, "latitude": 15.18, "altitude": 10.0,
        "coverage_radius": 150000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "online", "last_heartbeat_at": _utcnow_naive(),
        "installed_at": _utcnow_naive() - timedelta(days=500),
    },
    {
        "device_code": "AIS_SEA_001", "device_name": "黄岩岛 AIS 接收机",
        "device_type": "ais", "domain_type": "vessel", "zone_code": "SEA_CORE_01",
        "longitude": 117.75, "latitude": 15.18, "altitude": 5.0,
        "coverage_radius": 80000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "online", "last_heartbeat_at": _utcnow_naive(),
    },
    {
        "device_code": "ADSB_AIR_001", "device_name": "南沙 ADS-B 接收机",
        "device_type": "adsb", "domain_type": "air", "zone_code": "AIR_WARN_01",
        "longitude": 114.0, "latitude": 11.0, "altitude": 30.0,
        "coverage_radius": 400000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "online", "last_heartbeat_at": _utcnow_naive(),
    },
    {
        "device_code": "OPTICAL_BORDER_001", "device_name": "边境口岸光电跟踪仪",
        "device_type": "optical", "domain_type": "border",
        "zone_code": "BORDER_CORE_01",
        "longitude": 105.0, "latitude": 23.0, "altitude": 800.0,
        "coverage_radius": 20000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "online", "last_heartbeat_at": _utcnow_naive(),
    },
    {
        "device_code": "SONAR_SEA_001", "device_name": "中沙水下声呐阵列",
        "device_type": "sonar", "domain_type": "vessel", "zone_code": "SEA_MON_01",
        "longitude": 115.0, "latitude": 15.0, "altitude": -200.0,
        "coverage_radius": 60000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "fault", "last_heartbeat_at": _utcnow_naive() - timedelta(hours=3),
        "remark": "疑似硬件故障，待维修（预案：预计修复时间 72 小时，期间启用备用阵列）",
    },
    {
        "device_code": "RADAR_BORDER_002", "device_name": "边境警戒雷达",
        "device_type": "radar", "domain_type": "border",
        "zone_code": "BORDER_WARN_01",
        "longitude": 104.8, "latitude": 22.8, "altitude": 1200.0,
        "coverage_radius": 100000.0, "start_angle": 0.0, "end_angle": 360.0,
        "status": "maintenance", "last_heartbeat_at": _utcnow_naive() - timedelta(hours=1),
    },
]


# ============ 目标（覆盖 PACT 不同评分场景）============
def _target(
    *,
    domain: str,
    track_id: str,
    target_type: str,
    lon: float,
    lat: float,
    speed: float,
    heading: float | None,
    zone_code: str | None,
    source_device_code: str | None,
    source_type: str = "radar",
    confidence: float = 1.0,
    anomalies: list[str] | None = None,
    altitude: float | None = None,
    mmsi: str | None = None,
    flight_id: str | None = None,
    minutes_ago: int = 5,
    hours_ago: float = 0.0,
) -> dict:
    """构造一条目标记录的便捷函数（hours_ago 供近 N 天历史数据分布）。"""
    return {
        "domain": domain, "track_id": track_id, "track_seq": 1,
        "target_code": track_id, "target_type": target_type,
        "mmsi": mmsi, "flight_id": flight_id,
        "longitude": lon, "latitude": lat, "altitude": altitude,
        "speed": speed, "heading": heading, "zone_code": zone_code,
        "threat_level": None,  # PACT 评估后回写（seed 对历史目标直接注入）
        "source_device_code": source_device_code, "source_type": source_type,
        "confidence": confidence, "anomalies": anomalies,
        "detected_at": _utcnow_naive() - timedelta(hours=hours_ago, minutes=minutes_ago),
    }


# 黄岩岛 (117.75, 15.18) - 1° 纬度 ≈ 111km，0.05° ≈ 5.5km
TARGETS: list[dict] = [
    # ===== 海防域（5 条）=====
    # 1) 战斗舰直冲黄岩岛核心区，超近距离 + 高速（预期 critical）
    _target(
        domain="vessel", track_id="V001", target_type="战斗舰",
        lon=117.70, lat=15.13, speed=70.0, heading=20.0,  # 距核心区约 5.5km
        zone_code="SEA_CORE_01",
        source_device_code="RADAR_SEA_001", confidence=0.95,
        mmsi="412000001", minutes_ago=2,
    ),
    # 2) 潜艇关闭 AIS + 抵近 + 低置信度（预期 medium：raw 40 × 0.8 折扣 = 32，
    #    预案「潜艇medium应急响应」条款：低置信度禁止立即开火，多源交叉验证）
    _target(
        domain="vessel", track_id="V002", target_type="潜艇",
        lon=117.72, lat=15.10, speed=8.0, heading=30.0,
        zone_code="SEA_CORE_01",
        source_device_code="SONAR_SEA_001", source_type="sonar",
        confidence=0.6,  # 低置信度，final_score × 0.8
        anomalies=["ais_off", "loiter"],
        mmsi=None, minutes_ago=8,
    ),
    # 3) 海警船正常巡航（预期 low ≈3 分，预案「海警船low应急响应」：疑似我方任务先查 track_id 白名单）
    _target(
        domain="vessel", track_id="V003", target_type="海警船",
        lon=117.65, lat=15.10, speed=25.0, heading=190.0,
        zone_code="SEA_CORE_01",
        source_device_code="AIS_SEA_001", source_type="ais",
        confidence=1.0,
        mmsi="412000002", minutes_ago=3,
    ),
    # 4) 渔船在监控区（预期 low）
    _target(
        domain="vessel", track_id="V004", target_type="渔船",
        lon=116.0, lat=16.5, speed=8.0, heading=270.0,
        zone_code="SEA_MON_01",
        source_device_code="AIS_SEA_001", source_type="ais",
        confidence=0.9, mmsi="412000003", minutes_ago=10,
    ),
    # 5) 商船远距离通过（预期 ZoneNotFoundError，未关联防区）
    _target(
        domain="vessel", track_id="V005", target_type="商船",
        lon=119.0, lat=17.0, speed=30.0, heading=90.0,
        zone_code=None,  # 故意未关联防区，测试异常路径
        source_device_code=None, source_type="ais",
        confidence=1.0, mmsi="412000004", minutes_ago=15,
    ),
    # ===== 空防域（4 条）=====
    # 6) 战斗机超音速直冲南沙核心区（预期 critical）
    #    目标→核心区 bearing≈51°，heading 朝核心区飞
    _target(
        domain="air", track_id="A001", target_type="战斗机",
        lon=114.85, lat=9.88, speed=1200.0, heading=50.0,  # 距核心区约 14km
        altitude=8000.0, zone_code="AIR_CORE_01",
        source_device_code="RADAR_AIR_001", confidence=0.85,
        flight_id="MMR999", minutes_ago=1,
    ),
    # 7) 轰炸机逼近警戒区（预期 medium ≈34 分，预案「轰炸机medium应急响应」：伴飞识别，<50km 才上调 high）
    #    目标→AIR_WARN_01(114.0,11.0) bearing≈315°
    _target(
        domain="air", track_id="A002", target_type="轰炸机",
        lon=114.50, lat=10.50, speed=700.0, heading=315.0,  # 距警戒区约 70km
        altitude=10000.0, zone_code="AIR_WARN_01",
        source_device_code="ADSB_AIR_001", source_type="adsb",
        confidence=0.8, flight_id="BMR001", minutes_ago=4,
    ),
    # 8) 民航正常通过远海（预期 low）
    _target(
        domain="air", track_id="A003", target_type="民航",
        lon=118.5, lat=13.0, speed=850.0, heading=90.0,
        altitude=11000.0, zone_code="AIR_FAR_01",
        source_device_code="ADSB_AIR_001", source_type="adsb",
        confidence=1.0, flight_id="CCA1234", minutes_ago=6,
    ),
    # 9) 未知型号无人机（预期 fallback A=1.0 + WARN；no_transponder 加成）
    #    目标→核心区 bearing≈90°（纯东向）
    _target(
        domain="air", track_id="A004", target_type="侦察无人机",
        lon=114.95, lat=10.00, speed=180.0, heading=90.0,  # 距核心区约 11km
        altitude=3000.0, zone_code="AIR_CORE_01",
        source_device_code="RADAR_AIR_001", confidence=0.7,
        anomalies=["no_transponder"],
        flight_id=None, minutes_ago=5,
    ),
    # ===== 边防域（3 条）=====
    # 10) 装甲车逼近边境核心区（预期 high）
    _target(
        domain="border", track_id="B001", target_type="装甲",
        lon=104.95, lat=22.95, speed=50.0, heading=45.0,  # 距核心区约 7km
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", confidence=0.9,
        minutes_ago=3,
    ),
    # 11) 无人机 Z 字航行抵近（预期 medium）
    _target(
        domain="border", track_id="B002", target_type="无人机",
        lon=104.95, lat=23.05, speed=70.0, heading=180.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.85,
        anomalies=["zigzag"],
        minutes_ago=7,
    ),
    # 12) 人员深夜穿越（预期 low ≈2.5 分：夜间低置信 0.6 × 0.8 折扣，预案禁止直接开火）
    _target(
        domain="border", track_id="B003", target_type="人员",
        lon=105.05, lat=23.05, speed=5.0, heading=90.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.6,
        minutes_ago=12,
    ),
    # ===== 近 3 天历史目标（1xx 号段；配合 ASSESSMENT_SPECS 注入评估记录）=====
    # 用途：测试态势聚合时间窗（since_hours=24 只见近 24h）与威胁评估历史趋势
    # 海防域（6 条：-2h ~ -63h）
    _target(
        domain="vessel", track_id="V101", target_type="战斗舰",
        lon=117.68, lat=15.12, speed=65.0, heading=25.0,
        zone_code="SEA_CORE_01",
        source_device_code="RADAR_SEA_001", confidence=0.95,
        mmsi="412100101", hours_ago=5,
    ),
    _target(
        domain="vessel", track_id="V102", target_type="潜艇",
        lon=117.73, lat=15.11, speed=9.0, heading=45.0,
        zone_code="SEA_CORE_01",
        source_device_code="SONAR_SEA_001", source_type="sonar",
        confidence=0.65, anomalies=["ais_off"],
        hours_ago=11,
    ),
    _target(
        domain="vessel", track_id="V103", target_type="海警船",
        lon=117.45, lat=15.48, speed=22.0, heading=180.0,
        zone_code="SEA_WARN_01",
        source_device_code="AIS_SEA_001", source_type="ais",
        confidence=1.0, mmsi="412100103", hours_ago=26,
    ),
    _target(
        domain="vessel", track_id="V104", target_type="渔船",
        lon=115.2, lat=15.1, speed=7.0, heading=270.0,
        zone_code="SEA_MON_01",
        source_device_code="AIS_SEA_001", source_type="ais",
        confidence=0.9, mmsi="412100104", hours_ago=31,
    ),
    _target(
        domain="vessel", track_id="V105", target_type="不明船只",
        lon=117.60, lat=15.05, speed=40.0, heading=15.0,
        zone_code="SEA_CORE_01",
        source_device_code="RADAR_SEA_001", confidence=0.7,
        anomalies=["ais_off", "zigzag"],
        hours_ago=49,  # 双评估轨迹：high@+3min → critical@+50min（升级趋势）
    ),
    _target(
        domain="vessel", track_id="V106", target_type="商船",
        lon=119.5, lat=17.5, speed=28.0, heading=90.0,
        zone_code=None,
        source_device_code="AIS_SEA_001", source_type="ais",
        confidence=1.0, mmsi="412100106", hours_ago=63,
    ),
    # 空防域（6 条：-2h ~ -68h）
    _target(
        domain="air", track_id="A101", target_type="战斗机",
        lon=114.90, lat=9.92, speed=1100.0, heading=45.0,
        altitude=9000.0, zone_code="AIR_CORE_01",
        source_device_code="RADAR_AIR_001", confidence=0.9,
        flight_id="MMR101", hours_ago=2,
    ),
    _target(
        domain="air", track_id="A102", target_type="轰炸机",
        lon=114.45, lat=10.55, speed=680.0, heading=310.0,
        altitude=10000.0, zone_code="AIR_WARN_01",
        source_device_code="ADSB_AIR_001", source_type="adsb",
        confidence=0.8, flight_id="BMR102", hours_ago=18,
    ),
    _target(
        domain="air", track_id="A103", target_type="侦察无人机",
        lon=114.92, lat=10.05, speed=170.0, heading=85.0,
        altitude=3200.0, zone_code="AIR_CORE_01",
        source_device_code="RADAR_AIR_001", confidence=0.7,
        anomalies=["no_transponder"], hours_ago=40,
    ),
    _target(
        domain="air", track_id="A104", target_type="民航",
        lon=118.4, lat=12.9, speed=840.0, heading=95.0,
        altitude=11000.0, zone_code="AIR_FAR_01",
        source_device_code="ADSB_AIR_001", source_type="adsb",
        confidence=1.0, flight_id="CCA104", hours_ago=54,
    ),
    _target(
        domain="air", track_id="A105", target_type="预警机",
        lon=114.2, lat=11.2, speed=550.0, heading=200.0,
        altitude=8000.0, zone_code="AIR_WARN_01",
        source_device_code="ADSB_AIR_001", source_type="adsb",
        confidence=0.85, flight_id="AWACS105", hours_ago=68,
    ),
    _target(
        domain="air", track_id="A106", target_type="无人气球",
        lon=114.6, lat=10.8, speed=30.0, heading=None,
        altitude=12000.0, zone_code="AIR_WARN_01",
        source_device_code="RADAR_AIR_001", confidence=0.6,
        anomalies=["no_transponder"], hours_ago=23,
    ),
    # 边防域（6 条：-8h ~ -70h）
    _target(
        domain="border", track_id="B101", target_type="装甲",
        lon=104.92, lat=22.92, speed=45.0, heading=50.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.9, hours_ago=8,
    ),
    _target(
        domain="border", track_id="B102", target_type="无人机",
        lon=104.93, lat=23.06, speed=65.0, heading=170.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.85, anomalies=["zigzag"], hours_ago=21,
    ),
    _target(
        domain="border", track_id="B103", target_type="人员",
        lon=104.78, lat=22.82, speed=4.0, heading=100.0,
        zone_code="BORDER_WARN_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.6, hours_ago=35,
    ),
    _target(
        domain="border", track_id="B104", target_type="走私快艇",
        lon=104.85, lat=22.75, speed=55.0, heading=160.0,
        zone_code="BORDER_WARN_01",
        source_device_code="RADAR_BORDER_002", confidence=0.8,
        anomalies=["night_nav"], hours_ago=44,
    ),
    _target(
        domain="border", track_id="B105", target_type="侦察人员",
        lon=104.96, lat=23.02, speed=3.0, heading=75.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.75, anomalies=["loiter"],
        hours_ago=58,  # 双评估轨迹：medium@+5min → high@+45min（升级趋势）
    ),
    _target(
        domain="border", track_id="B106", target_type="车辆",
        lon=105.02, lat=23.08, speed=60.0, heading=180.0,
        zone_code="BORDER_CORE_01",
        source_device_code="OPTICAL_BORDER_001", source_type="optical",
        confidence=0.9, hours_ago=70,
    ),
]


# ============ 设备状态流水（少量示例）============
# ============ 威胁评估（近 3 天历史目标；seed 直接注入，不走 PACT 算法）============
# 典型 PACT 因子组合：raw = 6.25 × P × A × C × T，落在对应等级分数带
_PACT_FACTORS: dict[str, tuple[float, float, float, float]] = {
    "critical": (2.0, 2.0, 2.0, 1.8),   # raw = 90.0
    "high":     (2.0, 2.0, 1.6, 1.75),  # raw = 70.0
    "medium":   (1.6, 1.5, 1.5, 2.0),   # raw = 45.0
    "low":      (1.0, 1.0, 1.6, 2.0),   # raw = 20.0
}

# 评估规格：track_id 关联 TARGETS；delay_min = 检测后几分钟评估；
# 同一 track_id 多条 = 多次评估历史（等级变化趋势），最后一条的 level 回写 targets.threat_level
ASSESSMENT_SPECS: list[dict] = [
    # ===== 当前目标（0xx 号段；《边海空防应急响应预案手册》条款一一对应）=====
    # factors=(P,A,C,T) 按预案因子分解落库（raw = 6.25 × 乘积，数学自洽）；
    # V005 商船无防区关联（ZoneNotFoundError 路径），按预案不评估，threat_level 留空
    {"track_id": "V001", "level": "critical", "score": 85.0, "delay_min": 2,
     "factors": (2.0, 2.0, 2.0, 1.7), "distance_km": 5.5, "eta_min": 5.0},
    # V002 潜艇：raw 40 × 低置信度 0.8 折扣 = 32（medium 下限，预案禁止立即开火）
    {"track_id": "V002", "level": "medium", "score": 32.0, "delay_min": 4,
     "factors": (2.0, 2.0, 1.0, 1.6), "distance_km": 10.0, "eta_min": 75.0},
    # V003 海警船背离核心区（预案：疑似我方任务，先查白名单）
    {"track_id": "V003", "level": "low", "score": 3.0, "delay_min": 3,
     "factors": (0.5, 1.2, 0.8, 1.0), "distance_km": 12.0, "eta_min": 0.0},
    {"track_id": "V004", "level": "low", "score": 1.6, "delay_min": 6,
     "factors": (0.4, 0.7, 0.8, 1.14), "distance_km": 180.0, "eta_min": 1350.0},
    # A001 战斗机 14km / 1200km/h → ETA 42 秒（预案：90 秒内 critical 决断）
    {"track_id": "A001", "level": "critical", "score": 85.0, "delay_min": 1,
     "factors": (2.0, 2.0, 2.0, 1.7), "distance_km": 14.0, "eta_min": 0.7},
    # A002 轰炸机 70km 警戒区外缘（预案：伴飞识别，<50km 才上调 high）
    {"track_id": "A002", "level": "medium", "score": 34.0, "delay_min": 3,
     "factors": (0.7, 2.0, 1.94, 2.0), "distance_km": 70.0, "eta_min": 6.0},
    {"track_id": "A003", "level": "low", "score": 0.5, "delay_min": 5,
     "factors": (0.3, 0.5, 0.5, 1.07), "distance_km": 380.0, "eta_min": 26.8},
    # A004 侦察无人机：A=1.0（ABILITY_TABLE 未列型号 fallback，预案原文）
    {"track_id": "A004", "level": "medium", "score": 50.0, "delay_min": 4,
     "factors": (2.0, 1.0, 2.0, 2.0), "distance_km": 11.0, "eta_min": 3.7},
    {"track_id": "B001", "level": "high", "score": 72.0, "delay_min": 3,
     "factors": (2.0, 1.7, 2.0, 1.69), "distance_km": 7.0, "eta_min": 8.4},
    # B002 无人机 Z 字航线（zigzag；预案：电子干扰切断链路 + 溯源取证）
    {"track_id": "B002", "level": "medium", "score": 54.0, "delay_min": 4,
     "factors": (2.0, 1.5, 1.44, 2.0), "distance_km": 5.0, "eta_min": 4.3},
    # B003 人员夜间低置信：raw 3.1 × 0.8 折扣 = 2.5（预案：禁止直接开火，前出目视识别）
    {"track_id": "B003", "level": "low", "score": 2.5, "delay_min": 5,
     "factors": (0.5, 0.7, 1.0, 1.43), "distance_km": 7.0, "eta_min": 84.0},
    # ===== 近 3 天历史目标（1xx 号段）=====
    # 海防域
    {"track_id": "V101", "level": "critical", "score": 90.0, "delay_min": 3, "distance_km": 5.2, "eta_min": 5.0},
    {"track_id": "V102", "level": "high", "score": 70.0, "delay_min": 4, "distance_km": 8.5, "eta_min": 56.7},
    {"track_id": "V103", "level": "medium", "score": 45.0, "delay_min": 5, "distance_km": 38.0, "eta_min": 103.6},
    {"track_id": "V104", "level": "low", "score": 20.0, "delay_min": 6, "distance_km": 300.0, "eta_min": 2571.0},
    {"track_id": "V105", "level": "high", "score": 68.5, "delay_min": 3, "distance_km": 16.8, "eta_min": 25.2},
    {"track_id": "V105", "level": "critical", "score": 88.0, "delay_min": 50, "distance_km": 9.4, "eta_min": 14.1},
    {"track_id": "V106", "level": "low", "score": 18.0, "delay_min": 10, "distance_km": 320.0, "eta_min": 685.7},
    # 空防域
    {"track_id": "A101", "level": "critical", "score": 92.5, "delay_min": 2, "distance_km": 12.0, "eta_min": 0.7},
    {"track_id": "A102", "level": "high", "score": 72.0, "delay_min": 3, "distance_km": 65.0, "eta_min": 5.7},
    {"track_id": "A103", "level": "medium", "score": 48.0, "delay_min": 4, "distance_km": 10.5, "eta_min": 3.7},
    {"track_id": "A104", "level": "low", "score": 15.0, "delay_min": 8, "distance_km": 380.0, "eta_min": 27.0},
    {"track_id": "A105", "level": "high", "score": 64.0, "delay_min": 5, "distance_km": 90.0, "eta_min": 9.8},
    {"track_id": "A106", "level": "low", "score": 22.0, "delay_min": 6, "distance_km": 120.0, "eta_min": 240.0},
    # 边防域
    {"track_id": "B101", "level": "high", "score": 75.5, "delay_min": 3, "distance_km": 6.8, "eta_min": 9.1},
    {"track_id": "B102", "level": "medium", "score": 50.0, "delay_min": 4, "distance_km": 4.2, "eta_min": 3.9},
    {"track_id": "B103", "level": "low", "score": 25.0, "delay_min": 5, "distance_km": 22.0, "eta_min": 330.0},
    {"track_id": "B104", "level": "high", "score": 69.0, "delay_min": 3, "distance_km": 11.5, "eta_min": 12.5},
    {"track_id": "B105", "level": "medium", "score": 44.0, "delay_min": 5, "distance_km": 9.0, "eta_min": 180.0},
    {"track_id": "B105", "level": "high", "score": 66.0, "delay_min": 45, "distance_km": 5.5, "eta_min": 110.0},
    {"track_id": "B106", "level": "low", "score": 16.0, "delay_min": 7, "distance_km": 15.0, "eta_min": 15.0},
]


# ============ 设备状态流水（近 3 天完整状态链；末状态与 DEVICES.status 一致）===========
DEVICE_HISTORY: list[dict] = [
    # SONAR_SEA_001：部署 → 故障 → 恢复 → 再故障（当前 fault，心跳 -3h）
    {
        "device_code": "SONAR_SEA_001",
        "prev_status": None, "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=70),
        "reason": "initial_deploy",
    },
    {
        "device_code": "SONAR_SEA_001",
        "prev_status": "online", "new_status": "fault",
        "changed_at": _utcnow_naive() - timedelta(hours=50),
        "reason": "heartbeat_timeout",
    },
    {
        "device_code": "SONAR_SEA_001",
        "prev_status": "fault", "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=47),
        "reason": "fault_recover",
    },
    {
        "device_code": "SONAR_SEA_001",
        "prev_status": "online", "new_status": "fault",
        "changed_at": _utcnow_naive() - timedelta(hours=3),
        "reason": "heartbeat_timeout",
    },
    # RADAR_BORDER_002：维护 → 恢复 → 再维护（当前 maintenance，心跳 -1h）
    {
        "device_code": "RADAR_BORDER_002",
        "prev_status": "online", "new_status": "maintenance",
        "changed_at": _utcnow_naive() - timedelta(hours=26),
        "reason": "manual_op",
    },
    {
        "device_code": "RADAR_BORDER_002",
        "prev_status": "maintenance", "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=20),
        "reason": "fault_recover",
    },
    {
        "device_code": "RADAR_BORDER_002",
        "prev_status": "online", "new_status": "maintenance",
        "changed_at": _utcnow_naive() - timedelta(hours=1),
        "reason": "manual_op",
    },
    # RADAR_SEA_001：部署 → 短暂离线恢复（当前 online）
    {
        "device_code": "RADAR_SEA_001",
        "prev_status": None, "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=71),
        "reason": "initial_deploy",
    },
    {
        "device_code": "RADAR_SEA_001",
        "prev_status": "online", "new_status": "offline",
        "changed_at": _utcnow_naive() - timedelta(hours=12),
        "reason": "heartbeat_timeout",
    },
    {
        "device_code": "RADAR_SEA_001",
        "prev_status": "offline", "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=11),
        "reason": "fault_recover",
    },
    # AIS_SEA_001：短暂离线恢复（当前 online）
    {
        "device_code": "AIS_SEA_001",
        "prev_status": "online", "new_status": "offline",
        "changed_at": _utcnow_naive() - timedelta(hours=65),
        "reason": "heartbeat_timeout",
    },
    {
        "device_code": "AIS_SEA_001",
        "prev_status": "offline", "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=64),
        "reason": "fault_recover",
    },
    # ADSB_AIR_001：故障恢复（当前 online）
    {
        "device_code": "ADSB_AIR_001",
        "prev_status": "online", "new_status": "fault",
        "changed_at": _utcnow_naive() - timedelta(hours=33),
        "reason": "heartbeat_timeout",
    },
    {
        "device_code": "ADSB_AIR_001",
        "prev_status": "fault", "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=30),
        "reason": "fault_recover",
    },
    # OPTICAL_BORDER_001：部署（当前 online）
    {
        "device_code": "OPTICAL_BORDER_001",
        "prev_status": None, "new_status": "online",
        "changed_at": _utcnow_naive() - timedelta(hours=72),
        "reason": "initial_deploy",
    },
]


async def _truncate_all() -> None:
    """清空 5 张表（按外键反向顺序）。

    独立 session，无需 with_tenant_context（TRUNCATE 是 DDL，不走 where）。
    """
    async with async_session_factory() as session:
        # 关闭 FK 检查以简化顺序（已无 FK 约束，但保留以兼容历史）
        for sql in [
            "SET FOREIGN_KEY_CHECKS = 0",
            "TRUNCATE TABLE defense_threat_assessments",
            "TRUNCATE TABLE defense_device_status_history",
            "TRUNCATE TABLE defense_targets",
            "TRUNCATE TABLE defense_devices",
            "TRUNCATE TABLE defense_zones",
            "SET FOREIGN_KEY_CHECKS = 1",
        ]:
            await session.execute(text(sql))
        await session.commit()


async def _check_enterprise_exists(enterprise_id: int) -> AuthEnterprise | None:
    """校验目标企业存在；不存在返回 None（由调用方决定是否 exit）。"""
    async with async_session_factory() as session:
        r = await session.execute(
            select(AuthEnterprise).where(AuthEnterprise.id == enterprise_id)
        )
        return r.scalar_one_or_none()


async def seed_all(enterprise_id: int) -> dict:
    """插入全部模拟数据到指定 enterprise_id 下；事务化失败回滚。

    每类实体（zones/devices/targets/history）用独立事务分步提交，
    便于排查；任一步失败 → 该步 rollback，已提交的前步保留（重跑幂等因 TRUNCATE 已清空）。

    全程在 `with_tenant_context(tenant_id=enterprise_id, ...)` 内，
    未来 repository 强制 contextvar 后不会阻塞 seed 流程。
    """
    logger.info("truncating all defense tables ...")
    await _truncate_all()

    async with with_tenant_context(
        tenant_id=enterprise_id, user_id=0, scopes=["*"]
    ):
        # 防区（自引用软引用，独立事务）
        async with async_session_factory() as session:
            async with session.begin():
                for z in ZONES:
                    session.add(DefenseZone(**z, enterprise_id=enterprise_id, status=1))
        logger.info("zones inserted: %d (enterprise_id=%d)", len(ZONES), enterprise_id)

        # 设备
        async with async_session_factory() as session:
            async with session.begin():
                for d in DEVICES:
                    session.add(DefenseDevice(**d, enterprise_id=enterprise_id))
        logger.info("devices inserted: %d", len(DEVICES))

        # 目标（当前 0xx + 历史 1xx 都按 ASSESSMENT_SPECS 最后一条回写 threat_level，
        #       与预案条款等级一一对应；V005 无防区关联不评估，留 None 走真实链路）
        final_levels: dict[str, str] = {}
        for spec in ASSESSMENT_SPECS:
            final_levels[spec["track_id"]] = spec["level"]
        async with async_session_factory() as session:
            async with session.begin():
                for t in TARGETS:
                    tl = final_levels.get(t["track_id"])
                    session.add(DefenseTarget(**{**t, "threat_level": tl}, enterprise_id=enterprise_id))
        logger.info("targets inserted: %d (assessed=%d, pending=%d)",
                    len(TARGETS), len(final_levels), len(TARGETS) - len(final_levels))

        # 威胁评估记录（先按 track_id 回查目标 id，再按 spec 生成近 3 天评估历史）
        async with async_session_factory() as qsession:
            rows = (await qsession.execute(
                select(
                    DefenseTarget.id,
                    DefenseTarget.track_id,
                    DefenseTarget.detected_at,
                    DefenseTarget.domain,
                    DefenseTarget.zone_code,
                ).where(DefenseTarget.enterprise_id == enterprise_id)
            )).all()
        tinfo = {r.track_id: r for r in rows}
        missing = [s["track_id"] for s in ASSESSMENT_SPECS if s["track_id"] not in tinfo]
        if missing:
            raise ValueError(f"ASSESSMENT_SPECS 引用了不存在的 track_id: {missing}")

        async with async_session_factory() as session:
            async with session.begin():
                for spec in ASSESSMENT_SPECS:
                    info = tinfo[spec["track_id"]]
                    # 当前目标（0xx）自带预案因子分解；历史目标（1xx）用等级典型值
                    fp, fa, fc, ft = spec.get("factors") or _PACT_FACTORS[spec["level"]]
                    session.add(DefenseThreatAssessment(
                        enterprise_id=enterprise_id,
                        target_id=info.id,
                        track_id=info.track_id,
                        domain=info.domain,
                        zone_code=info.zone_code,
                        factor_p=fp, factor_a=fa, factor_c=fc, factor_t=ft,
                        raw_score=round(6.25 * fp * fa * fc * ft, 2),
                        final_score=spec["score"],
                        threat_level=spec["level"],
                        distance_km=spec["distance_km"],
                        eta_minutes=spec["eta_min"],
                        algo_version="1.0",
                        triggered_by="seed",
                        assessed_at=info.detected_at + timedelta(minutes=spec["delay_min"]),
                    ))
        logger.info("assessments inserted: %d", len(ASSESSMENT_SPECS))

        # 设备状态历史
        async with async_session_factory() as session:
            async with session.begin():
                for h in DEVICE_HISTORY:
                    session.add(DefenseDeviceStatusHistory(**h, enterprise_id=enterprise_id))
        logger.info("device history inserted: %d", len(DEVICE_HISTORY))

    logger.info("=== SEED COMPLETE (enterprise_id=%d) ===", enterprise_id)
    return {
        "enterprise_id": enterprise_id,
        "zones": len(ZONES),
        "devices": len(DEVICES),
        "targets": len(TARGETS),
        "assessments": len(ASSESSMENT_SPECS),
        "device_history": len(DEVICE_HISTORY),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="seed defense mock data scoped to a specific enterprise"
    )
    parser.add_argument(
        "--enterprise-id", type=int, required=True,
        help="目标 enterprise_id（必须预先在 auth_enterprises 表存在）",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="跳过企业存在性校验（如 RBAC 与 defense 不在同一 DB）",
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
                "enterprise id=%d not found; create it first or use --force",
                args.enterprise_id,
            )
            sys.exit(2)
        logger.info("target enterprise verified: id=%d slug=%s name=%s",
                    ent.id, ent.slug, ent.name)
    else:
        logger.warning("[--force] skipping enterprise existence check")

    try:
        stats = await seed_all(args.enterprise_id)
    except SQLAlchemyError as e:
        logger.exception("[seed] DB error: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.exception("[seed] unexpected error: %s", e)
        sys.exit(1)

    # 简单验证
    try:
        async with async_session_factory() as session:
            r = await session.execute(text("SELECT COUNT(*) FROM defense_zones"))
            z = r.scalar()
            r = await session.execute(text("SELECT COUNT(*) FROM defense_devices"))
            d = r.scalar()
            r = await session.execute(text("SELECT COUNT(*) FROM defense_targets"))
            t = r.scalar()
            r = await session.execute(text("SELECT COUNT(*) FROM defense_threat_assessments"))
            ta = r.scalar()
            r = await session.execute(text("SELECT COUNT(*) FROM defense_device_status_history"))
            dh = r.scalar()
            logger.info(
                "verify: zones=%d devices=%d targets=%d assessments=%d device_history=%d",
                z, d, t, ta, dh,
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
