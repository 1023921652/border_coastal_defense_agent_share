"""边海空防 ORM 模型。

5 张表（详细字段语义见 app/defense/__init__.py 模块 docstring）。

约定：
- BigInteger 主键 + 软删除（deleted_at）+ 审计四件套（created_by/updated_by/deleted_at/version）
- 状态字段用 String(N) + CHECK 约束（MySQL 8.0+）
- 经纬度统一 DECIMAL(10,6)（精度约 0.11m），高度/深度 DECIMAL(10,2)
- 防区树用 zone_path 物化路径（'/ROOT/SEA/CORE_01/'），后代查询走 LIKE

v10：5 张表全部加 `enterprise_id BIGINT NOT NULL`，按企业隔离。
唯一键改为 `(enterprise_id, code)` 复合；索引加 `ix_<table>_tenant (enterprise_id)`；
跨表引用全部改软引用（保留 String 列，去掉 ForeignKey），隔离靠应用层 where 双重保证。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    JSON,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.mysql.base import Base


# ============ DefenseZone 防区表 ============
class DefenseZone(Base):
    """防区（树形结构，zone_path 物化路径）。

    zone_level: core / warning / monitoring / peripheral / far_sea
    domain_type: border / vessel / air / joint（与 DefenseTarget.domain 同词汇表）
    threat_response_level: low / medium / high / critical
    """

    __tablename__ = "defense_zones"
    __table_args__ = (
        UniqueConstraint("enterprise_id", "zone_code", name="uq_defense_zones_tenant_code"),
        Index("ix_defense_zones_tenant", "enterprise_id"),
        Index("ix_defense_zones_path", "zone_path"),
        Index("ix_defense_zones_parent", "parent_zone_code"),
        Index("ix_defense_zones_level_domain", "zone_level", "domain_type"),
        Index("ix_defense_zones_status", "status"),
        CheckConstraint("enterprise_id > 0", name="defense_zones_tenant_positive_ck"),
        CheckConstraint(
            "zone_level IN ('core','warning','monitoring','peripheral','far_sea')",
            name="defense_zones_level_ck",
        ),
        CheckConstraint(
            "domain_type IN ('border','vessel','air','joint')",
            name="defense_zones_domain_ck",
        ),
        CheckConstraint(
            "threat_response_level IN ('low','medium','high','critical')",
            name="defense_zones_response_level_ck",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属企业ID（软引用 auth_enterprises.id，DB 不加 FK）")
    zone_code: Mapped[str] = mapped_column(String(50), nullable=False, comment="防区业务编码（per-enterprise 唯一，其他表软引用此字段）")
    zone_name: Mapped[str] = mapped_column(String(100), nullable=False, comment="防区中文名称")
    zone_level: Mapped[str] = mapped_column(String(20), nullable=False, comment="防区级别：core核心/warning警戒/monitoring监控/peripheral外围/far_sea远海")
    domain_type: Mapped[str] = mapped_column(String(20), nullable=False, comment="所属域：border边/vessel海/air空/joint联合（顶层ROOT用；与 DefenseTarget.domain 同词汇表）")
    # 物化路径，形如 '/ROOT/SEA/CORE_01/'；后代查询 WHERE zone_path LIKE '/ROOT/SEA/%'
    zone_path: Mapped[str] = mapped_column(String(255), nullable=False, comment="物化路径树（如/ROOT/SEA/SEA_CORE_01/），用于LIKE查询后代")
    parent_zone_code: Mapped[Optional[str]] = mapped_column(
        String(50),
        comment="父防区编码（自引用软引用；RESTRICT 由 service 层校验有子节点禁删）",
    )
    # 防区中心点（用于 PACT P 因子距离计算）
    center_lon: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="防区中心经度（PACT P因子距离计算基准点）")
    center_lat: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="防区中心纬度（PACT P因子距离计算基准点）")
    # 空域/海域高度边界（米）；空域用 min/max_altitude，海域用 depth
    min_altitude: Mapped[Optional[Any]] = mapped_column(Numeric(10, 2), comment="高度下限（米，空域）/ 深度下限（米，海域）")
    max_altitude: Mapped[Optional[Any]] = mapped_column(Numeric(10, 2), comment="高度上限（米，空域）/ 深度上限（米，海域）")
    threat_response_level: Mapped[str] = mapped_column(String(20), nullable=False, comment="预设威胁响应等级：low/medium/high/critical（影响PACT P因子修正）")
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1, comment="启用状态：1=启用 0=停用")
    remark: Mapped[Optional[str]] = mapped_column(String(500), comment="备注")

    # 审计四件套
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="创建时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False, comment="最后更新时间"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(64), comment="创建人（user_id）")
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), comment="最后更新人（user_id）")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, comment="软删除时间（NULL=未删除，业务查询须 deleted_at IS NULL）")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="乐观锁版本号")


# ============ DefenseDevice 设备表 ============
class DefenseDevice(Base):
    """部署设备（雷达/光电/AIS/声呐/ADSB）。"""

    __tablename__ = "defense_devices"
    __table_args__ = (
        UniqueConstraint("enterprise_id", "device_code", name="uq_defense_devices_tenant_code"),
        Index("ix_defense_devices_tenant", "enterprise_id"),
        Index("ix_defense_devices_zone", "zone_code"),
        Index("ix_defense_devices_status", "status"),
        Index("ix_defense_devices_domain", "domain_type"),
        Index("ix_defense_devices_heartbeat", "last_heartbeat_at"),
        CheckConstraint("enterprise_id > 0", name="defense_devices_tenant_positive_ck"),
        CheckConstraint(
            "device_type IN ('radar','optical','ais','sonar','adsb')",
            name="defense_devices_type_ck",
        ),
        CheckConstraint(
            "domain_type IN ('border','vessel','air')",
            name="defense_devices_domain_ck",
        ),
        CheckConstraint(
            "status IN ('online','offline','fault','maintenance')",
            name="defense_devices_status_ck",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属企业ID（软引用 auth_enterprises.id）")
    device_code: Mapped[str] = mapped_column(String(50), nullable=False, comment="设备业务编码（per-enterprise 唯一，被 targets/status_history 软引用）")
    device_name: Mapped[str] = mapped_column(String(100), nullable=False, comment="设备中文名称")
    device_type: Mapped[str] = mapped_column(String(30), nullable=False, comment="设备类型：radar雷达/optical光电/ais自动识别系统/sonar声呐/adsb广播式自动相关监视")
    domain_type: Mapped[str] = mapped_column(String(20), nullable=False, comment="所属域：border边/vessel海/air空（不支持joint；与 DefenseTarget.domain 同词汇表）")
    zone_code: Mapped[Optional[str]] = mapped_column(
        String(50),
        comment="部署所在防区编码（软引用 defense_zones.zone_code；删防区时应用层置 NULL）",
    )
    longitude: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="设备部署经度")
    latitude: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="设备部署纬度")
    altitude: Mapped[Optional[Any]] = mapped_column(Numeric(10, 2), comment="海拔高度（米，陆基设备正值）/ 水深（米，声呐负值）")
    coverage_radius: Mapped[Optional[Any]] = mapped_column(Numeric(10, 2), comment="覆盖半径（米）")
    start_angle: Mapped[Optional[Any]] = mapped_column(Numeric(5, 2), comment="扇区起始角度（0-360°，全向覆盖起止为0和360）")
    end_angle: Mapped[Optional[Any]] = mapped_column(Numeric(5, 2), comment="扇区结束角度（0-360°）")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="offline", comment="在线状态：online在线/offline离线/fault故障/maintenance维护")
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, comment="最后心跳时间（故障诊断关键指标）")
    installed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, comment="安装部署时间")
    remark: Mapped[Optional[str]] = mapped_column(String(500), comment="备注")

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="创建时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False, comment="最后更新时间"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(64), comment="创建人（user_id）")
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), comment="最后更新人（user_id）")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, comment="软删除时间（NULL=未删除）")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="乐观锁版本号")


# ============ DefenseTarget 统一目标表 ============
class DefenseTarget(Base):
    """统一目标表（边防/海防/空防三域合并）。

    设计要点：
    - domain: border / vessel / air —— 兼容三域，威胁评估统一入口
    - track_id + track_seq: 同一目标多次观测的关联键（航迹回放）
    - 域专属字段（mmsi/flight_id）nullable
    - zone_code 冗余 threat_level 便于按等级查询
    - source_* + confidence + anomalies 支持情报融合
    - (zone_code, detected_at) 复合索引：防区时间窗口查询
    """

    __tablename__ = "defense_targets"
    __table_args__ = (
        UniqueConstraint("enterprise_id", "track_id", "track_seq", name="uq_defense_targets_tenant_track"),
        Index("ix_defense_targets_tenant", "enterprise_id"),
        Index("ix_defense_targets_tenant_zone_time", "enterprise_id", "zone_code", "detected_at"),
        Index("ix_defense_targets_domain_level", "domain", "threat_level"),
        Index("ix_defense_targets_track_time", "track_id", "detected_at"),
        Index("ix_defense_targets_source", "source_device_code", "detected_at"),
        Index("ix_defense_targets_detected", "detected_at"),
        Index("ix_defense_targets_lon_lat", "longitude", "latitude"),
        CheckConstraint("enterprise_id > 0", name="defense_targets_tenant_positive_ck"),
        CheckConstraint(
            "domain IN ('border','vessel','air')",
            name="defense_targets_domain_ck",
        ),
        CheckConstraint(
            "source_type IN ('radar','ais','adsb','optical','sonar','manual')",
            name="defense_targets_source_type_ck",
        ),
        CheckConstraint(
            "confidence BETWEEN 0 AND 1",
            name="defense_targets_confidence_ck",
        ),
        CheckConstraint(
            "threat_level IS NULL OR threat_level IN ('low','medium','high','critical')",
            name="defense_targets_level_ck",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID（PACT工具target_id入参）")
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属企业ID（软引用 auth_enterprises.id）")
    # 域
    domain: Mapped[str] = mapped_column(String(20), nullable=False, comment="目标所属域：border边/vessel海/air空（PACT A因子查表key）")
    # 航迹关联
    track_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="航迹ID（同一目标多次观测的关联键，航迹回放主key）")
    track_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="航迹流水号（与 enterprise_id + track_id 组成联合唯一键）")
    # 标识（按域含义不同，nullable）
    target_code: Mapped[Optional[str]] = mapped_column(String(64), comment="目标代号（可选业务编号）")
    target_type: Mapped[str] = mapped_column(String(50), nullable=False, comment="目标类型（中文，如战斗舰/潜艇/战斗机/装甲，PACT A因子查表key）")
    mmsi: Mapped[Optional[str]] = mapped_column(String(20), comment="海事移动业务标识MMSI（vessel域用）")
    flight_id: Mapped[Optional[str]] = mapped_column(String(50), comment="航班号/呼号（air域用）")
    # 位置与运动
    longitude: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="目标当前经度（实时观测位置）")
    latitude: Mapped[Any] = mapped_column(Numeric(10, 6), nullable=False, comment="目标当前纬度（实时观测位置）")
    altitude: Mapped[Optional[Any]] = mapped_column(Numeric(10, 2), comment="高度（米，空域）/ 深度（米，潜艇负值）")
    speed: Mapped[Any] = mapped_column(Numeric(8, 2), nullable=False, default=0, comment="速度（km/h，PACT A/T因子输入）")
    heading: Mapped[Optional[Any]] = mapped_column(Numeric(5, 2), comment="航向（0-360°，NULL时PACT C因子fallback为1.0）")
    # 防区关联
    zone_code: Mapped[Optional[str]] = mapped_column(
        String(50),
        comment="关联防区编码（软引用 defense_zones.zone_code；PACT 距离基准；为空时评估抛 ZoneNotFoundError）",
    )
    # 当前威胁等级（冗余，便于按等级查询；由 PACT 评估后回写）
    threat_level: Mapped[Optional[str]] = mapped_column(String(20), comment="当前威胁等级（PACT评估后回写，便于按等级筛选）：low/medium/high/critical")
    # 数据源与置信度（情报融合）
    source_device_code: Mapped[Optional[str]] = mapped_column(
        String(50),
        comment="数据来源设备编码（软引用 defense_devices.device_code；情报溯源）",
    )
    source_type: Mapped[str] = mapped_column(String(20), nullable=False, default="manual", comment="数据来源类型：radar/ais/adsb/optical/sonar/manual人工录入")
    confidence: Mapped[Any] = mapped_column(
        Numeric(3, 2), nullable=False, default="1.00", comment="数据置信度（0-1，低于0.7触发PACT低置信度折扣×0.8）"
    )
    anomalies: Mapped[Optional[list[Any]]] = mapped_column(JSON, comment="异常标签数组（如['ais_off','no_transponder','zigzag','loiter']，影响PACT C因子加成）")
    # 时间
    detected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="目标被探测到的时间（传感器侧时间）")
    received_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="数据入库时间（数据链路延迟分析用）"
    )

    # 审计四件套
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="创建时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False, comment="最后更新时间"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(64), comment="创建人（user_id）")
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), comment="最后更新人（user_id）")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, comment="软删除时间（NULL=未删除）")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="乐观锁版本号")


# ============ DefenseThreatAssessment 威胁评估审计表 ============
class DefenseThreatAssessment(Base):
    """威胁评估审计：每次评估落表，支撑回溯、趋势对比、口径变更追溯。

    PACT 四因子分解 + 算法版本 + 触发人 + 上下文快照（distance/ETA）。
    """

    __tablename__ = "defense_threat_assessments"
    __table_args__ = (
        Index("ix_defense_threat_assessments_tenant", "enterprise_id"),
        Index("ix_defense_threat_assessments_target_time", "target_id", "assessed_at"),
        Index("ix_defense_threat_assessments_zone_time", "zone_code", "assessed_at"),
        Index("ix_defense_threat_assessments_level_time", "threat_level", "assessed_at"),
        Index("ix_defense_threat_assessments_track", "track_id", "assessed_at"),
        CheckConstraint("enterprise_id > 0", name="defense_threat_assessments_tenant_positive_ck"),
        CheckConstraint(
            "threat_level IN ('low','medium','high','critical')",
            name="defense_threat_assessments_level_ck",
        ),
        CheckConstraint(
            "final_score BETWEEN 0 AND 100",
            name="defense_threat_assessments_score_ck",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属企业ID（软引用 auth_enterprises.id；repository 写入时强制从 contextvar 注入）")
    target_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        comment="评估的目标ID（软引用 defense_targets.id；目标删除时应用层联动清理）",
    )
    track_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="航迹ID（冗余，避免回溯时JOIN）")
    domain: Mapped[str] = mapped_column(String(20), nullable=False, comment="所属域（冗余快照）：border/vessel/air")
    zone_code: Mapped[Optional[str]] = mapped_column(String(50), comment="关联防区编码（冗余快照）")
    # PACT 四因子分解
    factor_p: Mapped[Any] = mapped_column(Numeric(4, 3), nullable=False, comment="PACT P因子 接近度[0.3,2.0]，距离+防区级别修正")
    factor_a: Mapped[Any] = mapped_column(Numeric(4, 3), nullable=False, comment="PACT A因子 能力[0.5,2.0]，类型查表+速度加成")
    factor_c: Mapped[Any] = mapped_column(Numeric(4, 3), nullable=False, comment="PACT C因子 意图[0.5,2.0]，航向方位夹角+异常加成")
    factor_t: Mapped[Any] = mapped_column(Numeric(4, 3), nullable=False, comment="PACT T因子 危急度[0.5,2.0]，ETA分段")
    raw_score: Mapped[Any] = mapped_column(Numeric(6, 3), nullable=False, comment="PACT原始分（base_score×P×A×C×T，未截断）")
    final_score: Mapped[Any] = mapped_column(Numeric(5, 2), nullable=False, comment="最终威胁分[0,100]（截断+低置信度折扣后）")
    threat_level: Mapped[str] = mapped_column(String(20), nullable=False, comment="威胁等级：low<30/medium 30-60/high 60-85/critical 85-100")
    # 上下文快照（评估瞬间关键参数）
    distance_km: Mapped[Optional[Any]] = mapped_column(Numeric(8, 2), comment="评估瞬间目标距防区中心距离（km，快照）")
    eta_minutes: Mapped[Optional[Any]] = mapped_column(Numeric(8, 2), comment="预计到达时间ETA（分钟，按当前速度推算）")
    # 算法版本（追溯口径变更）
    algo_version: Mapped[str] = mapped_column(String(20), nullable=False, default="1.0", comment="PACT算法版本号（阈值调整时bump，便于口径追溯）")
    triggered_by: Mapped[Optional[str]] = mapped_column(String(64), comment="评估触发者（user_id，审计追溯）")
    assessed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="评估时间"
    )


# ============ DefenseDeviceStatusHistory 设备状态流水 ============
class DefenseDeviceStatusHistory(Base):
    """设备状态变更流水（设备诊断子代理的核心数据源）。"""

    __tablename__ = "defense_device_status_history"
    __table_args__ = (
        Index("ix_defense_device_status_history_tenant", "enterprise_id"),
        Index(
            "ix_device_status_history_device_time", "device_code", "changed_at"
        ),
        CheckConstraint("enterprise_id > 0", name="defense_device_status_history_tenant_positive_ck"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    enterprise_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属企业ID（软引用 auth_enterprises.id）")
    device_code: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="设备编码（软引用 defense_devices.device_code；设备删除时应用层联动清理）",
    )
    prev_status: Mapped[Optional[str]] = mapped_column(String(20), comment="变更前状态（首次部署为NULL）")
    new_status: Mapped[str] = mapped_column(String(20), nullable=False, comment="变更后状态：online/offline/fault/maintenance")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="状态变更时间"
    )
    reason: Mapped[Optional[str]] = mapped_column(String(255), comment="变更原因：heartbeat_timeout心跳超时/manual_op人工操作/initial_deploy初始部署/fault_recover故障恢复")
