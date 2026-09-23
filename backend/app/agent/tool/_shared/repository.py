"""所有子代理共享的 async DB 访问原语。

设计：
- 不是 @tool：供子代理 service 层直接 await，避免 @tool 字符串包装开销
- session 自管：用 async_session_factory()（agent 工具不在 HTTP 请求上下文，无 FastAPI 依赖）
- 异常：SQLAlchemyError → DataAccessError；记录未找到 → NotFoundError
- 软删除：所有查询默认过滤 deleted_at IS NULL
- **租户隔离**：所有 WHERE 必须带 enterprise_id 过滤；缺失 contextvar 抛 TenantContextMissingError
- **IDOR 防御**：跨租户访问与 NotFound 行为一致（不泄露存在性）

读函数返回 ORM 实例（不转字典），调用方可直接访问属性。
写函数（acreate_assessment_log）返回主键 id。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import and_, case, func, select, text, true
from sqlalchemy.exc import SQLAlchemyError

from app.agent.tool._shared.exceptions import (
    DataAccessError,
    NotFoundError,
    TenantContextMissingError,
)
from app.agent.tool._shared.geo import bbox_of_radius, haversine_km
from app.core.config import settings
from app.core.context import tenant_id_ctx_var
from app.db.mysql.session import async_session_factory
from app.agent.defense.models import (
    DefenseDevice,
    DefenseDeviceStatusHistory,
    DefenseTarget,
    DefenseThreatAssessment,
    DefenseZone,
)

logger = logging.getLogger(__name__)


# ============ 内部辅助 ============
# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive


def _require_tenant() -> int:
    """取当前请求 tenant_id；缺失/非法 → 抛 TenantContextMissingError。

    所有 repository 函数开头必须调用本函数（feature flag 开启时），
    保证 where 子句不会因 contextvar 缺失而「不过滤」导致跨租户泄露。

    Returns:
        tenant_id (>0)
    Raises:
        TenantContextMissingError: contextvar 未 set / 非整数 / <=0
    """
    raw = tenant_id_ctx_var.get()
    if not raw:
        raise TenantContextMissingError(
            "tenant_id_ctx_var not set; repository must run inside with_tenant_context()"
        )
    try:
        tid = int(raw)
    except (TypeError, ValueError) as e:
        raise TenantContextMissingError(
            f"invalid tenant_id contextvar: {raw!r}"
        ) from e
    if tid <= 0:
        raise TenantContextMissingError(
            f"tenant_id must be positive, got {tid}"
        )
    return tid


def _tenant_filter(model_cls):
    """构造租户 where 条件；隔离关闭时返回 true()（命中所有行）。

    用法：
        stmt = select(Model).where(_tenant_filter(Model), Model.id == x, ...)

    注意：隔离关闭时仍调用 _require_tenant()，保证 contextvar 校验不跳过；
    仅 where 条件变为 true()（不影响其他过滤）。
    """
    tid = _require_tenant()  # 始终校验 contextvar（即使 flag 关闭）
    if not settings.defense_tenant_isolation_enabled:
        return true()
    return model_cls.enterprise_id == tid


# ============ 参数校验（生产级防御）============
_VALID_DOMAINS = frozenset({"vessel", "air", "border"})
_VALID_THREAT_LEVELS = frozenset({"low", "medium", "high", "critical"})


def _validate_domain(domain: Optional[str]) -> Optional[str]:
    """domain 非空时必须在 vessel/air/border。非法抛 ValueError（caller bug）。

    ValueError 不属于 SQLAlchemyError，会绕过 repository 的 try/except 直达
    @tool 层，由 @tool 转 ⚠️ 字符串返回给 agent。
    """
    if domain is None:
        return None
    if domain not in _VALID_DOMAINS:
        raise ValueError(
            f"domain must be one of {sorted(_VALID_DOMAINS)} or None, got {domain!r}"
        )
    return domain


def _validate_threat_level(level: Optional[str]) -> Optional[str]:
    """threat_level 非空时必须在 low/medium/high/critical。非法抛 ValueError。"""
    if level is None:
        return None
    if level not in _VALID_THREAT_LEVELS:
        raise ValueError(
            f"level must be one of {sorted(_VALID_THREAT_LEVELS)} or None, got {level!r}"
        )
    return level


def _clamp_int(value: int, *, low: int, high: int, name: str) -> int:
    """clamp 整数到 [low, high]，超限取边界值；非整抛 TypeError。

    isinstance(bool, int) == True，但 LLM 不会生成 bool 作为 limit 参数，
    不显式排除 bool 以免增加噪音。
    """
    if not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < low:
        return low
    if value > high:
        return high
    return value


def _require_str(value: str, *, name: str) -> str:
    """必填字符串校验：None / 空串 / 仅空白 → ValueError。"""
    if value is None or not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty string, got {value!r}")
    return value.strip()


# ============ track_id 去重辅助 ============
def _latest_obs_per_track_subquery(
    tid: int,
    *,
    domain: Optional[str] = None,
    zone_code: Optional[str] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
):
    """子查询：每 track_id 的最新观测主键 id（ROW_NUMBER 窗口函数方案，MySQL 8+）。

    SQL 等价：
        SELECT latest_id, tid FROM (
            SELECT id AS latest_id, track_id AS tid,
                   ROW_NUMBER() OVER (
                       PARTITION BY track_id
                       ORDER BY detected_at DESC, track_seq DESC
                   ) AS rn
            FROM defense_targets
            WHERE enterprise_id = :tid AND deleted_at IS NULL
              [AND domain = :domain]
              [AND zone_code = :zone_code]
              [AND detected_at >= :since]
              [AND detected_at <= :until]
        ) ranked
        WHERE rn = 1

    决胜规则：先 detected_at DESC，同 detected_at 再 track_seq DESC
    （防同时刻多 sensor 写入的随机性）。

    为什么用 ROW_NUMBER 而非双 MAX 聚合：
        MAX(detected_at) 与 MAX(track_seq) 是**独立**聚合，时序倒挂场景下
        （传感器无序上报导致 seq=3 的 detected_at 反而早于 seq=2），
        max_dt 与 max_seq 可能来自不同的行 → 三元 JOIN 取不到任何实际行，
        或取到错误的行。ROW_NUMBER 保证整行一致性。

    外层 INNER JOIN 条件：DefenseTarget.id == latest.c.latest_id（主键匹配，
    单列等值，可走主键索引，性能优于三元匹配）。
    """
    rn = func.row_number().over(
        partition_by=DefenseTarget.track_id,
        order_by=[
            DefenseTarget.detected_at.desc(),
            DefenseTarget.track_seq.desc(),
        ],
    ).label("rn")
    inner = (
        select(
            DefenseTarget.id.label("latest_id"),
            DefenseTarget.track_id.label("tid"),
            rn,
        )
        .where(
            DefenseTarget.enterprise_id == tid,
            DefenseTarget.deleted_at.is_(None),
        )
    )
    if domain is not None:
        inner = inner.where(DefenseTarget.domain == domain)
    if zone_code is not None:
        inner = inner.where(DefenseTarget.zone_code == zone_code)
    if since is not None:
        inner = inner.where(DefenseTarget.detected_at >= since)
    if until is not None:
        inner = inner.where(DefenseTarget.detected_at <= until)
    inner_sub = inner.subquery("ranked")
    return (
        select(inner_sub.c.latest_id, inner_sub.c.tid)
        .where(inner_sub.c.rn == 1)
        .subquery("latest_per_track")
    )


def _latest_assessment_per_target_subquery(
    tid: int,
    since: datetime,
):
    """子查询：窗口内每 target_id 的最新评估 id（ROW_NUMBER 方案，MySQL 8+）。

    SQL 等价：
        SELECT latest_id FROM (
            SELECT id AS latest_id, target_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY target_id
                       ORDER BY assessed_at DESC, id DESC
                   ) AS rn
            FROM defense_threat_assessments
            WHERE enterprise_id = :tid AND assessed_at >= :since
        ) ranked
        WHERE rn = 1

    决胜规则：先 assessed_at DESC，同 assessed_at 再 id DESC
    （防同时刻并发评估的随机性，与 _latest_obs_per_track_subquery 一致逻辑）。

    为什么需要：threat_assessments 是 append-only 审计表，每评估一次写一行；
    若直接 count(*) 同一目标的多次评估都会被统计 → 返回评估次数而非目标数。
    本 helper 保证每 target_id 在 since 后的窗口内只算 1 次最新评估，
    使 count / avg / min / max 全部基于去重后的目标最新状态。

    外层 JOIN 条件：DefenseThreatAssessment.id == latest.c.latest_id
    （主键匹配，走 PK 索引）。
    """
    rn = func.row_number().over(
        partition_by=DefenseThreatAssessment.target_id,
        order_by=[
            DefenseThreatAssessment.assessed_at.desc(),
            DefenseThreatAssessment.id.desc(),
        ],
    ).label("rn")
    inner = (
        select(
            DefenseThreatAssessment.id.label("latest_id"),
            DefenseThreatAssessment.target_id.label("tid"),
            rn,
        )
        .where(
            DefenseThreatAssessment.enterprise_id == tid,
            DefenseThreatAssessment.assessed_at >= since,
        )
    )
    inner_sub = inner.subquery("ranked_assessments")
    return (
        select(inner_sub.c.latest_id, inner_sub.c.tid)
        .where(inner_sub.c.rn == 1)
        .subquery("latest_per_target")
    )


# ============ Targets ============
async def afetch_target(target_id: int) -> DefenseTarget:
    """按主键查单目标（软删除 + tenant 过滤）。未找到抛 NotFoundError。

    跨租户访问也抛 NotFoundError（对外行为一致，防 IDOR）。
    """
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseTarget).where(
                DefenseTarget.id == target_id,
                DefenseTarget.enterprise_id == tid,
                DefenseTarget.deleted_at.is_(None),
            )
            r = await session.execute(stmt)
            t = r.scalar_one_or_none()
            if t is None:
                raise NotFoundError(f"target_id={target_id}")
            return t
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_target target_id=%s", target_id)
        raise DataAccessError(f"fetch target failed: {e}", cause=e) from e


async def alist_targets_by_zone(
    zone_code: str,
    *,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    limit: int = 100,
) -> list[DefenseTarget]:
    """按防区查目标列表（每 track_id 仅返回最新观测）。

    时间窗语义：最新观测时间落在 [since, until] 内。
    """
    zone_code = _require_str(zone_code, name="zone_code")
    limit = _clamp_int(limit, low=1, high=1000, name="limit")
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(
                tid, zone_code=zone_code, since=since, until=until,
            )
            stmt = (
                select(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(
                    DefenseTarget.zone_code == zone_code,
                    DefenseTarget.enterprise_id == tid,
                    DefenseTarget.deleted_at.is_(None),
                )
                .order_by(DefenseTarget.detected_at.desc())
                .limit(limit)
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_targets_by_zone zone=%s since=%s until=%s",
            zone_code, since, until,
        )
        raise DataAccessError(f"list targets by zone failed: {e}", cause=e) from e


async def alist_targets_by_domain_level(
    domain: str,
    *,
    threat_level: Optional[str] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    limit: int = 100,
) -> list[DefenseTarget]:
    """按域（border/vessel/air）查目标（每 track_id 仅返回最新观测）。

    可按威胁等级 + detected_at 时间窗过滤。
    """
    _validate_domain(domain)
    _validate_threat_level(threat_level)
    limit = _clamp_int(limit, low=1, high=1000, name="limit")
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(
                tid, domain=domain, since=since, until=until,
            )
            conds = [
                DefenseTarget.domain == domain,
                DefenseTarget.deleted_at.is_(None),
            ]
            if threat_level is not None:
                conds.append(DefenseTarget.threat_level == threat_level)
            stmt = (
                select(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(and_(*conds))
                .order_by(DefenseTarget.detected_at.desc())
                .limit(limit)
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_targets_by_domain_level domain=%s level=%s since=%s until=%s",
            domain, threat_level, since, until,
        )
        raise DataAccessError(f"list targets by domain failed: {e}", cause=e) from e


async def alist_track_history(
    track_id: str, *, limit: int = 50
) -> list[DefenseTarget]:
    """航迹回放：同一 track_id 的多次观测，按 detected_at 升序（轨迹时间线）。"""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(DefenseTarget)
                .where(
                    _tenant_filter(DefenseTarget),
                    DefenseTarget.track_id == track_id,
                    DefenseTarget.deleted_at.is_(None),
                )
                .order_by(DefenseTarget.detected_at.asc())
                .limit(min(max(1, limit), 1000))
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception("DB error alist_track_history track=%s", track_id)
        raise DataAccessError(f"list track history failed: {e}", cause=e) from e


async def alist_targets_within_radius(
    lon: float,
    lat: float,
    radius_km: float,
    *,
    domain: Optional[str] = None,
    limit: int = 100,
) -> list[DefenseTarget]:
    """空间范围查询（每 track_id 仅返回最新观测）：BBox 预筛 + Python haversine 精筛。

    步骤：
    1. 用 bbox_of_radius 算 (min_lon, min_lat, max_lon, max_lat)
    2. SQL WHERE lon/lat BETWEEN ...（走 ix_defense_targets_lon_lat 复合索引）
       + join latest_per_track 子查询去重
    3. Python haversine 精筛，剔除 BBox 角部超距点
    """
    if radius_km <= 0:
        raise ValueError(f"radius_km must be positive: {radius_km}")
    _validate_domain(domain)
    limit = _clamp_int(limit, low=1, high=1000, name="limit")
    try:
        min_lon, min_lat, max_lon, max_lat = bbox_of_radius(lon, lat, radius_km)
        tid = _require_tenant()
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(tid, domain=domain)
            conds = [
                DefenseTarget.enterprise_id == tid,
                DefenseTarget.longitude.between(min_lon, max_lon),
                DefenseTarget.latitude.between(min_lat, max_lat),
                DefenseTarget.deleted_at.is_(None),
            ]
            if domain is not None:
                conds.append(DefenseTarget.domain == domain)
            stmt = (
                select(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(and_(*conds))
                .order_by(DefenseTarget.detected_at.desc())
                .limit(limit * 2)  # 预筛多取，精筛后裁剪
            )
            r = await session.execute(stmt)
            candidates = list(r.scalars().all())

        # 精筛
        results: list[DefenseTarget] = []
        for t in candidates:
            d = haversine_km(lon, lat, t.longitude, t.latitude)
            if d <= radius_km:
                results.append(t)
                if len(results) >= limit:
                    break
        return results
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_targets_within_radius lon=%s lat=%s r=%s domain=%s",
            lon, lat, radius_km, domain,
        )
        raise DataAccessError(f"spatial query failed: {e}", cause=e) from e


async def afetch_targets_by_ids(target_ids: list[int]) -> list[DefenseTarget]:
    """按 id 批量查目标（软删除 + tenant 过滤）。走主键索引，避免 N+1。"""
    if not target_ids:
        return []
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseTarget).where(
                DefenseTarget.enterprise_id == tid,
                DefenseTarget.id.in_(target_ids),
                DefenseTarget.deleted_at.is_(None),
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_targets_by_ids ids=%s", target_ids)
        raise DataAccessError(f"batch fetch targets failed: {e}", cause=e) from e


async def aupdate_target_threat_level(
    target_id: int,
    threat_level: str,
    *,
    only_if_unassessed: bool = False,
    updated_by: Optional[str] = None,
) -> bool:
    """评估完成后回写目标的当前威胁等级（冗余字段，便于后续按等级查询）。

    双条件 where（id + enterprise_id）+ rowcount 校验：
    - 跨租户访问 / 目标不存在 → rowcount==0 → 抛 NotFoundError（防 IDOR）
    - 成功 → 返回 True

    only_if_unassessed=True（乐观锁，批量评估路径用）：
        WHERE 增加 threat_level IS NULL，rowcount=0 时**不抛 NotFound**，
        返回 False 表示已被并发评估（业务可接受，幂等保护）。
        用于 aassess_threat_batch 防跨用户并发同目标评估覆盖。

    timing attack 防御：两条路径走同样的异常类型与日志级别（only_if_unassessed
    的"已评估"路径走 debug 日志，与"不存在"的 debug 日志一致）。
    """
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            where_conds = [
                DefenseTarget.id == target_id,
                DefenseTarget.enterprise_id == tid,
                DefenseTarget.deleted_at.is_(None),
            ]
            if only_if_unassessed:
                where_conds.append(DefenseTarget.threat_level.is_(None))
            stmt = (
                DefenseTarget.__table__.update()
                .where(and_(*where_conds))
                .values(
                    threat_level=threat_level,
                    updated_by=updated_by,
                    updated_at=_utcnow_naive(),
                )
            )
            result = await session.execute(stmt)
            if result.rowcount == 0:
                if only_if_unassessed:
                    # 幂等路径：目标已被并发评估（threat_level 不再 NULL）
                    logger.debug(
                        "[repo] target update skipped (already assessed): "
                        "target_id=%s tid=%s", target_id, tid,
                    )
                    return False
                logger.debug(
                    "[repo] target update rowcount=0: target_id=%s tid=%s "
                    "(not found or cross-tenant)",
                    target_id, tid,
                )
                raise NotFoundError(
                    f"target_id={target_id} tid={tid} (not found or cross-tenant)"
                )
            await session.commit()
            return True
    except SQLAlchemyError as e:
        logger.exception(
            "DB error aupdate_target_threat_level target_id=%s", target_id
        )
        raise DataAccessError(f"update target level failed: {e}", cause=e) from e


# ============ Zones ============
async def afetch_zone_by_code(zone_code: str) -> DefenseZone:
    """按 zone_code 查防区（tenant 过滤）。未找到抛 NotFoundError。"""
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseZone).where(
                DefenseZone.zone_code == zone_code,
                DefenseZone.enterprise_id == tid,
                DefenseZone.deleted_at.is_(None),
                DefenseZone.status == 1,
            )
            r = await session.execute(stmt)
            z = r.scalar_one_or_none()
            if z is None:
                raise NotFoundError(f"zone_code={zone_code}")
            return z
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_zone_by_code zone=%s", zone_code)
        raise DataAccessError(f"fetch zone failed: {e}", cause=e) from e


async def afetch_zone_path(zone_code: str) -> list[DefenseZone]:
    """获取防区的祖先链（从根到当前），便于"上级防区是哪个"查询。

    实现：用 zone_path 反解（'/ROOT/SEA/CORE_01/' → ['ROOT','SEA','CORE_01']），
    再批量 SELECT。zone_path 必须严格遵守"/X/Y/" 格式。

    tenant 过滤：起点 zone 与祖先链都在同一企业内（zone_path 同源）。
    """
    try:
        tid = _require_tenant()
        zone = await afetch_zone_by_code(zone_code)
        # '/ROOT/SEA/CORE_01/' → ['ROOT', 'SEA', 'CORE_01']
        codes = [c for c in zone.zone_path.strip("/").split("/") if c]
        if not codes:
            return [zone]
        async with async_session_factory() as session:
            stmt = select(DefenseZone).where(
                DefenseZone.zone_code.in_(codes),
                DefenseZone.enterprise_id == tid,
                DefenseZone.deleted_at.is_(None),
                DefenseZone.status == 1,
            )
            r = await session.execute(stmt)
            by_code = {z.zone_code: z for z in r.scalars().all()}
        return [by_code[c] for c in codes if c in by_code]
    except NotFoundError:
        raise
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_zone_path zone=%s", zone_code)
        raise DataAccessError(f"fetch zone path failed: {e}", cause=e) from e


async def afetch_zone_children(parent_zone_code: str) -> list[DefenseZone]:
    """查直接子防区（不含后代；后代查询用 LIKE zone_path）。"""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(DefenseZone)
                .where(
                    _tenant_filter(DefenseZone),
                    DefenseZone.parent_zone_code == parent_zone_code,
                    DefenseZone.deleted_at.is_(None),
                    DefenseZone.status == 1,
                )
                .order_by(DefenseZone.zone_code.asc())
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error afetch_zone_children parent=%s", parent_zone_code
        )
        raise DataAccessError(f"fetch zone children failed: {e}", cause=e) from e


async def afetch_zone_descendants(zone_code: str) -> list[DefenseZone]:
    """查所有后代（含间接）。

    实现需要祖先的 zone_path，用 LIKE 'path/%' 查询。
    """
    try:
        tid = _require_tenant()
        zone = await afetch_zone_by_code(zone_code)
        prefix = zone.zone_path  # '/ROOT/SEA/CORE_01/'
        async with async_session_factory() as session:
            stmt = (
                select(DefenseZone)
                .where(
                    DefenseZone.zone_path.like(prefix + "%"),
                    DefenseZone.zone_code != zone_code,
                    DefenseZone.enterprise_id == tid,
                    DefenseZone.deleted_at.is_(None),
                    DefenseZone.status == 1,
                )
                .order_by(DefenseZone.zone_path.asc())
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except NotFoundError:
        raise
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_zone_descendants zone=%s", zone_code)
        raise DataAccessError(f"fetch zone descendants failed: {e}", cause=e) from e


async def alist_zones() -> list[DefenseZone]:
    """查所有启用且未软删的防区（tenant 过滤），按 zone_path 字母序返回（同父节点相邻）。"""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(DefenseZone)
                .where(
                    _tenant_filter(DefenseZone),
                    DefenseZone.deleted_at.is_(None),
                    DefenseZone.status == 1,
                )
                .order_by(DefenseZone.zone_path.asc())
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception("DB error alist_zones")
        raise DataAccessError(f"fetch all zones failed: {e}", cause=e) from e


async def afetch_zones_by_codes(zone_codes: list[str]) -> list[DefenseZone]:
    """按 code 批量查防区（启用 + 软删除 + tenant 过滤）。"""
    if not zone_codes:
        return []
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseZone).where(
                DefenseZone.zone_code.in_(zone_codes),
                DefenseZone.enterprise_id == tid,
                DefenseZone.deleted_at.is_(None),
                DefenseZone.status == 1,
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_zones_by_codes codes=%s", zone_codes)
        raise DataAccessError(f"batch fetch zones failed: {e}", cause=e) from e


# ============ Devices ============
async def afetch_device_by_code(device_code: str) -> DefenseDevice:
    """按 device_code 查设备（tenant 过滤）。未找到抛 NotFoundError。"""
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseDevice).where(
                DefenseDevice.device_code == device_code,
                DefenseDevice.enterprise_id == tid,
                DefenseDevice.deleted_at.is_(None),
            )
            r = await session.execute(stmt)
            d = r.scalar_one_or_none()
            if d is None:
                raise NotFoundError(f"device_code={device_code}")
            return d
    except SQLAlchemyError as e:
        logger.exception("DB error afetch_device_by_code device=%s", device_code)
        raise DataAccessError(f"fetch device failed: {e}", cause=e) from e


async def alist_devices_by_zone(zone_code: str) -> list[DefenseDevice]:
    """按防区查部署设备列表（tenant 过滤）。"""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(DefenseDevice)
                .where(
                    _tenant_filter(DefenseDevice),
                    DefenseDevice.zone_code == zone_code,
                    DefenseDevice.deleted_at.is_(None),
                )
                .order_by(DefenseDevice.device_code.asc())
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception("DB error alist_devices_by_zone zone=%s", zone_code)
        raise DataAccessError(f"list devices by zone failed: {e}", cause=e) from e


async def alist_device_status_history(
    device_code: str,
    *,
    since: Optional[datetime] = None,
    limit: int = 100,
) -> list[DefenseDeviceStatusHistory]:
    """设备状态变更流水（设备诊断子代理用）。tenant 过滤。"""
    try:
        async with async_session_factory() as session:
            conds = [
                _tenant_filter(DefenseDeviceStatusHistory),
                DefenseDeviceStatusHistory.device_code == device_code,
            ]
            if since is not None:
                conds.append(DefenseDeviceStatusHistory.changed_at >= since)
            stmt = (
                select(DefenseDeviceStatusHistory)
                .where(and_(*conds))
                .order_by(DefenseDeviceStatusHistory.changed_at.desc())
                .limit(min(max(1, limit), 1000))
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_device_status_history device=%s", device_code
        )
        raise DataAccessError(f"list device history failed: {e}", cause=e) from e


# ============ DefenseThreatAssessment 审计 ============
async def acreate_assessment_log(payload: dict[str, Any]) -> int:
    """写入威胁评估审计记录。返回审计表主键 id。

    强制注入 enterprise_id（caller 无法覆盖）：从 contextvar 读 tenant_id；
    若 payload 已带 enterprise_id 字段会被 pop 后覆盖（防 IDOR）。

    失败抛 DataAccessError；调用方应 try/except 不阻塞主流程（service 层范例）。
    """
    try:
        tid = _require_tenant()
        # 防御性：caller 试图传 enterprise_id 时一律以 contextvar 为准
        data = dict(payload)
        data.pop("enterprise_id", None)
        data["enterprise_id"] = tid
        async with async_session_factory() as session:
            row = DefenseThreatAssessment(**data)
            session.add(row)
            await session.flush()
            await session.commit()
            return int(row.id)
    except SQLAlchemyError as e:
        logger.exception("DB error acreate_assessment_log payload=%s", payload)
        raise DataAccessError(f"persist assessment failed: {e}", cause=e) from e


async def alist_assessments_by_target(
    target_id: int, *, limit: int = 20
) -> list[DefenseThreatAssessment]:
    """查单目标的历史评估（按时间倒序）。tenant 过滤。"""
    try:
        async with async_session_factory() as session:
            stmt = (
                select(DefenseThreatAssessment)
                .where(
                    _tenant_filter(DefenseThreatAssessment),
                    DefenseThreatAssessment.target_id == target_id,
                )
                .order_by(DefenseThreatAssessment.assessed_at.desc())
                .limit(min(max(1, limit), 1000))
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_assessments_by_target target_id=%s", target_id
        )
        raise DataAccessError(f"list assessments failed: {e}", cause=e) from e


async def afetch_assessment_by_id(assessment_id: int) -> DefenseThreatAssessment:
    """按主键查单个评估记录（tenant 过滤）。未找到抛 NotFoundError。"""
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            stmt = select(DefenseThreatAssessment).where(
                DefenseThreatAssessment.id == assessment_id,
                DefenseThreatAssessment.enterprise_id == tid,
            )
            r = await session.execute(stmt)
            a = r.scalar_one_or_none()
            if a is None:
                raise NotFoundError(f"assessment_id={assessment_id}")
            return a
    except SQLAlchemyError as e:
        logger.exception(
            "DB error afetch_assessment_by_id id=%s", assessment_id
        )
        raise DataAccessError(f"fetch assessment failed: {e}", cause=e) from e


# ============ Aggregations（P1 态势聚合）============
async def asummary_targets_by_domain(
    *,
    domain: Optional[str] = None,
    zone_code: Optional[str] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """按 domain + target_type 聚合（每 track_id 计 1 次，取最新观测的 threat_level）。

    时间窗语义：**最新观测时间落在 [since, until] 内**。
    例：V001 三次观测（low→med→high，最新在窗口内）→ 计为 high 1 条
        V002 最新观测在窗口外 → 不计入

    返回形如 [
        {"domain": "vessel", "target_type": "驱逐舰", "total": 5,
         "critical": 1, "high": 0, "medium": 2, "low": 2},
        ...
    ]

    异常：
        ValueError: domain 非法（不在 vessel/air/border）
        TenantContextMissingError / DataAccessError
    """
    _validate_domain(domain)
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(
                tid, domain=domain, zone_code=zone_code,
                since=since, until=until,
            )
            cnt = func.count(func.distinct(DefenseTarget.track_id)).label("total")
            crit = func.sum(case(
                (DefenseTarget.threat_level == "critical", 1), else_=0
            )).label("critical")
            high = func.sum(case(
                (DefenseTarget.threat_level == "high", 1), else_=0
            )).label("high")
            med = func.sum(case(
                (DefenseTarget.threat_level == "medium", 1), else_=0
            )).label("medium")
            low = func.sum(case(
                (DefenseTarget.threat_level == "low", 1), else_=0
            )).label("low")
            # 未评估计数（threat_level IS NULL）：让 situation @tool 兜底显示
            # 「N 个未评估」提示，避免聚合全 0 时主 agent 误判"目标未评估"
            unassessed = func.sum(case(
                (DefenseTarget.threat_level.is_(None), 1), else_=0
            )).label("unassessed")

            stmt = (
                select(
                    DefenseTarget.domain,
                    DefenseTarget.target_type,
                    cnt, crit, high, med, low, unassessed,
                )
                .select_from(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(
                    DefenseTarget.enterprise_id == tid,
                    DefenseTarget.deleted_at.is_(None),
                )
                .group_by(DefenseTarget.domain, DefenseTarget.target_type)
                .order_by(DefenseTarget.domain, cnt.desc())
            )
            r = await session.execute(stmt)
            return [
                {
                    "domain": row.domain,
                    "target_type": row.target_type,
                    "total": int(row.total or 0),
                    "critical": int(row.critical or 0),
                    "high": int(row.high or 0),
                    "medium": int(row.medium or 0),
                    "low": int(row.low or 0),
                    "unassessed": int(row.unassessed or 0),
                }
                for row in r
            ]
    except SQLAlchemyError as e:
        logger.exception(
            "DB error asummary_targets_by_domain domain=%s zone=%s since=%s until=%s",
            domain, zone_code, since, until,
        )
        raise DataAccessError(f"summary targets failed: {e}", cause=e) from e


async def asummary_devices_by_status(
    *,
    by: str = "overall",
    domain: Optional[str] = None,
    zone_code: Optional[str] = None,
    offline_threshold_minutes: int = 5,
) -> dict[str, Any]:
    """设备状态聚合（支持按域/防区过滤）。

    by="overall"：{"online": N, "offline": N, "fault": N, "maintenance": N,
                  "total": N, "online_rate": 0.857}
    by="by_type"：{"radar": {"online": 3, "total": N, ...}, "ais": {...}, ...}
    by="by_zone"：{"SEA_CORE_01": {...}, ...}

    参数：
        domain: 可选域过滤，与 DefenseTarget.domain 同词汇表（vessel/air/border）；
                None=全域；非法 → _validate_domain 抛 ValueError
        zone_code: 可选防区过滤（直接精确匹配，不展开子防区）；
                   None=所有防区；空白字符串归一为 None

    offline_threshold_minutes 仅用于配合 alist_offline_devices；此处保留参数以便
    上层统一传值。
    """
    _validate_domain(domain)
    if zone_code is not None and not zone_code.strip():
        zone_code = None
    try:
        async with async_session_factory() as session:
            base_conds = [
                _tenant_filter(DefenseDevice),
                DefenseDevice.deleted_at.is_(None),
            ]
            if domain is not None:
                base_conds.append(DefenseDevice.domain_type == domain)
            if zone_code is not None:
                base_conds.append(DefenseDevice.zone_code == zone_code)

            if by == "overall":
                stmt = (
                    select(DefenseDevice.status, func.count(DefenseDevice.id))
                    .where(*base_conds)
                    .group_by(DefenseDevice.status)
                )
                r = await session.execute(stmt)
                buckets = {row[0]: int(row[1]) for row in r}
                total = sum(buckets.values()) or 1  # 防 0 除
                online = buckets.get("online", 0)
                return {
                    **buckets,
                    "total": sum(buckets.values()),
                    "online_rate": round(online / total, 3),
                }
            elif by == "by_type":
                stmt = (
                    select(
                        DefenseDevice.device_type,
                        DefenseDevice.status,
                        func.count(DefenseDevice.id),
                    )
                    .where(*base_conds)
                    .group_by(DefenseDevice.device_type, DefenseDevice.status)
                )
                r = await session.execute(stmt)
                result: dict[str, dict[str, int]] = {}
                for dtype, status, cnt in r:
                    result.setdefault(dtype, {"total": 0})[status] = int(cnt)
                    result[dtype]["total"] += int(cnt)
                return result
            elif by == "by_zone":
                stmt = (
                    select(
                        DefenseDevice.zone_code,
                        DefenseDevice.status,
                        func.count(DefenseDevice.id),
                    )
                    .where(*base_conds)
                    .group_by(DefenseDevice.zone_code, DefenseDevice.status)
                )
                r = await session.execute(stmt)
                result2: dict[str, dict[str, int]] = {}
                for zc, status, cnt in r:
                    zkey = zc or "未关联"
                    result2.setdefault(zkey, {"total": 0})[status] = int(cnt)
                    result2[zkey]["total"] += int(cnt)
                return result2
            else:
                raise ValueError(
                    f"invalid by={by!r}, expected overall/by_type/by_zone"
                )
    except SQLAlchemyError as e:
        logger.exception(
            "DB error asummary_devices_by_status by=%s domain=%s zone=%s",
            by, domain, zone_code,
        )
        raise DataAccessError(f"summary devices failed: {e}", cause=e) from e


async def alist_offline_devices(
    threshold_minutes: int = 5,
) -> list[dict[str, Any]]:
    """心跳超时设备清单（在线状态但心跳延迟 > threshold 分钟）。

    返回 [{"id":..., "device_code":..., "device_type":..., "zone_code":...,
           "last_heartbeat_at": datetime, "offline_minutes": int}, ...]
    按 last_heartbeat_at 升序（最久失联的在前）。
    """
    try:
        async with async_session_factory() as session:
            threshold = _utcnow_naive() - timedelta(minutes=threshold_minutes)
            stmt = (
                select(
                    DefenseDevice.id,
                    DefenseDevice.device_code,
                    DefenseDevice.device_type,
                    DefenseDevice.zone_code,
                    DefenseDevice.last_heartbeat_at,
                    func.timestampdiff(
                        text("MINUTE"),
                        DefenseDevice.last_heartbeat_at,
                        func.now(),
                    ).label("offline_min"),
                )
                .where(
                    _tenant_filter(DefenseDevice),
                    DefenseDevice.deleted_at.is_(None),
                    DefenseDevice.status == "online",
                    DefenseDevice.last_heartbeat_at < threshold,
                )
                .order_by(DefenseDevice.last_heartbeat_at.asc())
            )
            r = await session.execute(stmt)
            return [
                {
                    "id": row.id,
                    "device_code": row.device_code,
                    "device_type": row.device_type,
                    "zone_code": row.zone_code,
                    "last_heartbeat_at": row.last_heartbeat_at,
                    "offline_minutes": int(row.offline_min or 0),
                }
                for row in r
            ]
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_offline_devices threshold=%s", threshold_minutes
        )
        raise DataAccessError(f"list offline devices failed: {e}", cause=e) from e


async def alist_anomaly_targets(
    *,
    domain: Optional[str] = None,
    since_hours: int = 24,
    limit: int = 100,
) -> list[DefenseTarget]:
    """异常目标清单（每 track_id 仅返回最新观测，anomalies JSON 非空 + 时间窗）。

    时间窗语义：最新观测时间在近 since_hours 小时内 + 该最新观测有异常特征。
    """
    _validate_domain(domain)
    since_hours = _clamp_int(since_hours, low=1, high=168, name="since_hours")
    limit = _clamp_int(limit, low=1, high=200, name="limit")
    try:
        tid = _require_tenant()
        since = _utcnow_naive() - timedelta(hours=since_hours)
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(
                tid, domain=domain, since=since,
            )
            conds = [
                DefenseTarget.enterprise_id == tid,
                DefenseTarget.deleted_at.is_(None),
                DefenseTarget.anomalies.isnot(None),
                func.json_length(DefenseTarget.anomalies) > 0,
            ]
            if domain is not None:
                conds.append(DefenseTarget.domain == domain)
            stmt = (
                select(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(and_(*conds))
                .order_by(DefenseTarget.detected_at.desc())
                .limit(limit)
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_anomaly_targets domain=%s since_h=%s",
            domain, since_hours,
        )
        raise DataAccessError(f"list anomaly targets failed: {e}", cause=e) from e


async def alist_unassessed_targets(
    *,
    domain: Optional[str] = None,
    zone_code: Optional[str] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    limit: int = 50,
) -> list[DefenseTarget]:
    """查 threat_level IS NULL 的目标（每 track_id 仅最新观测，复用 ROW_NUMBER 子查询）。

    用于 situation 预评估：在调用 situation @tool 前批量评估未评估目标，
    让聚合 SQL 返回真实等级分布而非全 0。

    参数：
        domain: 可选域过滤（vessel/air/border）
        zone_code: 可选防区过滤
        since/until: 最新观测时间窗（与 asummary_targets_by_domain 同语义）
        limit: 返回上限，clamp 到 [1, 200]，默认 50

    返回：DefenseTarget 列表，按 detected_at 倒序

    异常：
        ValueError: domain 非法
        TenantContextMissingError: contextvar 未 set
        DataAccessError: DB 错误
    """
    _validate_domain(domain)
    limit = _clamp_int(limit, low=1, high=200, name="limit")
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            latest = _latest_obs_per_track_subquery(
                tid, domain=domain, zone_code=zone_code,
                since=since, until=until,
            )
            stmt = (
                select(DefenseTarget)
                .join(latest, DefenseTarget.id == latest.c.latest_id)
                .where(
                    DefenseTarget.enterprise_id == tid,
                    DefenseTarget.deleted_at.is_(None),
                    DefenseTarget.threat_level.is_(None),
                )
                .order_by(DefenseTarget.detected_at.desc())
                .limit(limit)
            )
            r = await session.execute(stmt)
            return list(r.scalars().all())
    except SQLAlchemyError as e:
        logger.exception(
            "DB error alist_unassessed_targets domain=%s zone=%s",
            domain, zone_code,
        )
        raise DataAccessError(f"list unassessed targets failed: {e}", cause=e) from e


async def asummary_threats_recent(
    *,
    since_hours: int = 24,
    level: Optional[str] = None,
) -> dict[str, Any]:
    """近 N 小时威胁评估聚合（按 level + zone 双维度）。

    返回 {
        "by_level": [{"level":"critical","count":N,"avg_score":..,
                       "min_score":..,"max_score":..}, ...],
        "by_zone":  [{"zone_code":"X","critical":N,"high":N,
                       "medium":N,"low":N}, ...],
        "total": N,
        "since": datetime,
    }
    """
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            since = _utcnow_naive() - timedelta(hours=since_hours)
            conds = [
                DefenseThreatAssessment.enterprise_id == tid,
                DefenseThreatAssessment.assessed_at >= since,
            ]
            if level is not None:
                conds.append(DefenseThreatAssessment.threat_level == level)

            # 去重子查询：每 target_id 在窗口内的最新评估（ROW_NUMBER 方案）
            latest = _latest_assessment_per_target_subquery(tid, since)

            stmt1 = (
                select(
                    DefenseThreatAssessment.threat_level.label("level"),
                    func.count().label("cnt"),
                    func.avg(DefenseThreatAssessment.final_score).label("avg_score"),
                    func.min(DefenseThreatAssessment.final_score).label("min_score"),
                    func.max(DefenseThreatAssessment.final_score).label("max_score"),
                )
                .select_from(latest)
                .join(
                    DefenseThreatAssessment,
                    DefenseThreatAssessment.id == latest.c.latest_id,
                )
                .where(*conds)
                .group_by(DefenseThreatAssessment.threat_level)
            )
            stmt2 = (
                select(
                    DefenseTarget.zone_code,
                    DefenseThreatAssessment.threat_level,
                    func.count().label("cnt"),
                )
                .select_from(latest)
                .join(
                    DefenseThreatAssessment,
                    DefenseThreatAssessment.id == latest.c.latest_id,
                )
                .join(
                    DefenseTarget,
                    DefenseThreatAssessment.target_id == DefenseTarget.id,
                )
                .where(
                    DefenseThreatAssessment.enterprise_id == tid,
                    DefenseThreatAssessment.assessed_at >= since,
                    DefenseTarget.enterprise_id == tid,
                    DefenseTarget.deleted_at.is_(None),
                )
                .group_by(
                    DefenseTarget.zone_code,
                    DefenseThreatAssessment.threat_level,
                )
            )

            r1 = await session.execute(stmt1)
            r2 = await session.execute(stmt2)

            by_level = [
                {
                    "level": row.level,
                    "count": int(row.cnt),
                    "avg_score": round(float(row.avg_score or 0), 1),
                    "min_score": float(row.min_score or 0),
                    "max_score": float(row.max_score or 0),
                }
                for row in r1
            ]
            zone_map: dict[str, dict[str, Any]] = {}
            for zone_code, lvl, cnt in r2:
                zkey = zone_code or "未关联"
                zone_map.setdefault(
                    zkey,
                    {"critical": 0, "high": 0, "medium": 0, "low": 0},
                )[lvl] = int(cnt)
            by_zone = [{"zone_code": k, **v} for k, v in zone_map.items()]

            return {
                "by_level": by_level,
                "by_zone": by_zone,
                "total": sum(item["count"] for item in by_level),
                "since": since,
            }
    except SQLAlchemyError as e:
        logger.exception(
            "DB error asummary_threats_recent since_h=%s level=%s",
            since_hours, level,
        )
        raise DataAccessError(f"summary threats failed: {e}", cause=e) from e


async def acompare_targets_period(
    *,
    days: int = 1,
    domain: Optional[str] = None,
) -> dict[str, Any]:
    """今日 vs 昨日（或近 N 天 vs 上 N 天）目标活动对比。

    语义：每个时间窗内「最新观测落在该窗口」的唯一 track_id 数。

    参数：
        days: 窗口天数，clamp 到 [1, 30]
        domain: 可选域过滤（vessel/air/border）

    返回 {
        "current": {"start": dt, "end": dt, "total": N,
                    "by_domain": {"vessel": N, "air": N, "border": N}},
        "previous": {"start": dt, "end": dt, "total": N, "by_domain": {...}},
        "delta_total": N,
        "delta_pct": 0.15,
    }
    """
    _validate_domain(domain)
    days = _clamp_int(days, low=1, high=30, name="days")
    try:
        tid = _require_tenant()
        async with async_session_factory() as session:
            # 按自然日对齐：本期 = [今天 00:00 - (days-1) 天, 现在]，
            # 上期 = [今天 00:00 - (2*days-1) 天, 今天 00:00 - (days-1) 天] 整 N 个自然日。
            # 半开区间 [start, end)：临界点（今天 00:00 等）只计入上期结束侧，不重复。
            now = _utcnow_naive()
            today_00 = now.replace(hour=0, minute=0, second=0, microsecond=0)
            current_start = today_00 - timedelta(days=days - 1)
            current_end = now
            previous_start = today_00 - timedelta(days=2 * days - 1)
            previous_end = current_start

            async def _stats(start: datetime, end: datetime) -> dict[str, Any]:
                # 子查询不带时间窗（两期共用），外层 WHERE 分窗
                latest = _latest_obs_per_track_subquery(tid, domain=domain)
                stmt = (
                    select(
                        DefenseTarget.domain,
                        func.count(func.distinct(DefenseTarget.track_id)).label("cnt"),
                    )
                    .select_from(DefenseTarget)
                    .join(latest, DefenseTarget.id == latest.c.latest_id)
                    .where(
                        DefenseTarget.enterprise_id == tid,
                        DefenseTarget.deleted_at.is_(None),
                        DefenseTarget.detected_at >= start,
                        DefenseTarget.detected_at < end,
                    )
                    .group_by(DefenseTarget.domain)
                )
                if domain is not None:
                    stmt = stmt.where(DefenseTarget.domain == domain)
                r = await session.execute(stmt)
                by_domain = {row.domain: int(row.cnt) for row in r}
                return {
                    "start": start,
                    "end": end,
                    "total": sum(by_domain.values()),
                    "by_domain": by_domain,
                }

            current = await _stats(current_start, current_end)
            previous = await _stats(previous_start, previous_end)
            delta_total = current["total"] - previous["total"]
            delta_pct = round(delta_total / (previous["total"] or 1), 3)
            return {
                "current": current,
                "previous": previous,
                "delta_total": delta_total,
                "delta_pct": delta_pct,
            }
    except SQLAlchemyError as e:
        logger.exception(
            "DB error acompare_targets_period days=%s domain=%s", days, domain
        )
        raise DataAccessError(f"compare targets period failed: {e}", cause=e) from e
