"""威胁评估编排：调公共 repository + PACT 算法 + 写审计。

关键设计：
- 不调用 @tool 包装层（避免参数序列化、字符串转换开销）
- 直接 await app.agent.tool._shared.repository 裸 async 函数
- 业务异常透传到 tool 层，tool 层负责转字符串
- 写审计失败不阻塞主流程（warn 级日志）
- 几何校验失败包装为 InvalidCoordsError
- triggered_by 不再作为参数传入；通过 contextvar 取当前请求 user_id（隐式审计）
- 批量评估用 aassess_threat_batch（Semaphore + 单目标 timeout + 三列表收集）
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.agent.subagent._shared import get_trigger_user_id
from app.agent.subagent.threat_assessment.thresholds import action_for_level
from app.agent.subagent.threat_assessment.exceptions import (
    AssessmentPersistError,
    InvalidCoordsError,
    TargetNotFoundError,
    ThreatAssessmentError,
    ZoneNotFoundError,
)
from app.agent.subagent.threat_assessment.pact import (
    calc_ability,
    calc_course,
    calc_proximity,
    calc_timeliness,
    classify_level,
)
from app.agent.subagent.threat_assessment.schemas import (
    PACTBreakdown,
    ThreatReport,
)
from app.agent.tool._shared.exceptions import DataAccessError, NotFoundError
from app.agent.tool._shared.geo import (
    bearing,
    haversine_km,
    heading_diff,
    validate_coords,
)
from app.agent.tool._shared.repository import (
    acreate_assessment_log,
    afetch_target,
    afetch_zone_by_code,
    aupdate_target_threat_level,
)
from app.core.config import settings

logger = logging.getLogger(__name__)


# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive


@dataclass
class BatchAssessResult:
    """批量评估结果（三列表 + 计数属性）。

    - assessed: 成功评估的 target_id 列表
    - failed:   [(target_id, error_msg), ...] 评估失败（异常 / DB 错等）
    - skipped:  跳过的 target_id（并发幂等命中 / 超时 / 目标不存在）

    设计：不抛业务异常（全部转成 failed/skipped），由调用方决定降级策略。
    """
    assessed: list[int] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)

    @property
    def assessed_count(self) -> int:
        return len(self.assessed)

    @property
    def failed_count(self) -> int:
        return len(self.failed)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)


async def aassess_threat(
    target_id: int,
    *,
    only_if_unassessed: bool = False,
) -> ThreatReport:
    """对指定目标执行 PACT 综合评估。

    triggered_by 通过 contextvar 取当前请求 user_id（get_trigger_user_id），
    不再作为函数参数 —— 避免子代理 service 层暴露 user_id 入参被 LLM 注入。

    only_if_unassessed（默认 False，向后兼容）：
        True 时回写 aupdate_target_threat_level 走乐观锁路径（WHERE threat_level
        IS NULL），并发同目标评估不覆盖（rowcount=0 时 repository 返 False 不抛）。
        用于批量预评估场景（aassess_threat_batch 内部强制 True）。

    流程：
    1. 拉目标 + 关联防区（repository 自动按 tenant_id 过滤）
    2. 校验坐标
    3. 计算 distance / bearing / approaching
    4. 调 4 个 PACT 因子函数
    5. 算 raw_score / final_score（含置信度折扣）
    6. 写入 defense_threat_assessments 审计表（失败不阻塞）
    7. 回写 defense_targets.threat_level（失败不阻塞）
    """
    try:
        # 从 contextvar 取触发者（审计字段）
        triggered_by = get_trigger_user_id()

        # ========== 1. 拉数据 ==========
        try:
            target = await afetch_target(target_id)
        except NotFoundError as e:
            raise TargetNotFoundError(f"target_id={target_id}") from e

        if not target.zone_code:
            raise ZoneNotFoundError(f"target_id={target_id} zone_code is empty")
        try:
            zone = await afetch_zone_by_code(target.zone_code)
        except NotFoundError as e:
            raise ZoneNotFoundError(
                f"target_id={target_id} zone_code={target.zone_code}"
            ) from e

        # ========== 2. 坐标校验 ==========
        try:
            validate_coords(target.longitude, target.latitude)
            validate_coords(zone.center_lon, zone.center_lat)
        except ValueError as e:
            raise InvalidCoordsError(
                f"target_id={target_id} coords invalid: {e}"
            ) from e

        # ========== 3. 几何计算 ==========
        # 球面大圆距离
        distance_km = haversine_km(
            target.longitude, target.latitude,
            zone.center_lon, zone.center_lat,
        )
        # 算的是从点 1 看点 2 的初始方位角，单位度，范围 [0, 360)，正北为 0°、顺时针递增（东 90°、南 180°、西 270°）。
        brg = bearing(
            target.longitude, target.latitude,
            zone.center_lon, zone.center_lat,
        )
        # 算两个角度之间的最短夹角
        approaching = heading_diff(
            float(target.heading) if target.heading is not None else None,
            brg,
        ) < 90.0

        # ========== 4. PACT 因子 ==========
        speed_kmh = float(target.speed or 0)
        p = calc_proximity(distance_km, zone.zone_level)
        a = calc_ability(target.domain, target.target_type, speed_kmh)
        c = calc_course(
            float(target.heading) if target.heading is not None else None,
            brg,
            target.anomalies or [],
        )
        t = calc_timeliness(distance_km, speed_kmh, approaching)

        # ========== 5. 综合分 ==========
        raw_score = settings.pact_base_score * p * a * c * t
        final_score = min(raw_score, 100.0)

        confidence = float(target.confidence)
        is_low_conf = confidence < settings.confidence_threshold
        if is_low_conf:
            final_score *= settings.low_confidence_discount

        level = classify_level(final_score)
        recommended = action_for_level(level)

        # ETA（用于报告 + 审计）
        eta_minutes: float | None = None
        if approaching and speed_kmh > 0:
            eta_minutes = (distance_km / speed_kmh) * 60.0

        report = ThreatReport(
            target_id=target.id,
            track_id=target.track_id,
            domain=target.domain,
            target_type=target.target_type,
            zone_code=zone.zone_code,
            distance_km=distance_km,
            eta_minutes=eta_minutes,
            breakdown=PACTBreakdown(
                p=p, a=a, c=c, t=t,
                raw_score=raw_score,
                final_score=final_score,
            ),
            threat_level=level,
            recommended_action=recommended,
            confidence=confidence,
            is_low_confidence=is_low_conf,
            assessed_at=_utcnow_naive(),
        )

        # ========== 6. 写审计（失败不阻塞）==========
        try:
            await acreate_assessment_log({
                "target_id": report.target_id,
                "track_id": report.track_id,
                "domain": report.domain,
                "zone_code": report.zone_code,
                "factor_p": report.breakdown.p,
                "factor_a": report.breakdown.a,
                "factor_c": report.breakdown.c,
                "factor_t": report.breakdown.t,
                "raw_score": report.breakdown.raw_score,
                "final_score": report.breakdown.final_score,
                "threat_level": report.threat_level,
                "distance_km": report.distance_km,
                "eta_minutes": report.eta_minutes,
                "algo_version": settings.pact_algo_version,
                "triggered_by": triggered_by,
            })
        except DataAccessError as e:
            logger.warning(
                "assessment log persist failed target_id=%s: %s",
                target_id, e.detail,
            )

        # ========== 7. 回写目标冗余等级（失败不阻塞）==========
        try:
            updated = await aupdate_target_threat_level(
                target_id, level,
                only_if_unassessed=only_if_unassessed,
                updated_by=triggered_by,
            )
            if not updated:
                # only_if_unassessed=True 时表示已被并发评估（threat_level 不再
                # NULL），业务幂等命中，不算错误；当前 report 仍正常返回
                logger.debug(
                    "target already assessed by concurrent request: "
                    "target_id=%s", target_id,
                )
        except DataAccessError as e:
            logger.warning(
                "target threat_level update failed target_id=%s: %s",
                target_id, e.detail,
            )

        logger.info(
            "threat assessed: target_id=%s score=%.2f level=%s p=%.2f a=%.2f c=%.2f t=%.2f",
            target_id, final_score, level, p, a, c, t,
        )
        return report

    except ThreatAssessmentError:
        raise
    except (ValueError, TypeError) as e:
        logger.exception("assessment compute error target_id=%s", target_id)
        raise ThreatAssessmentError(f"计算异常: {e}", cause=e) from e
    except DataAccessError as e:
        logger.exception("assessment data access error target_id=%s", target_id)
        raise ThreatAssessmentError(
            f"数据访问异常: {e.detail}", cause=e
        ) from e
    except Exception as e:
        logger.exception("unexpected error in aassess_threat target_id=%s", target_id)
        raise ThreatAssessmentError(f"未知异常: {e}", cause=e) from e


async def aassess_threat_batch(
    target_ids: list[int],
    *,
    concurrency: int = 5,
    timeout_per_target: float = 5.0,
) -> BatchAssessResult:
    """批量评估目标威胁等级（生产级，用于 situation 预评估等场景）。

    资源控制：
        - asyncio.Semaphore(concurrency) 限并发，防 PACT 算法 + DB 写入雪崩
        - asyncio.timeout(timeout_per_target) 单目标墙钟超时，防个别目标拖整体
        - asyncio.gather + 每任务 try/except 收集，单目标失败不阻塞其它

    幂等保护：
        - 内部强制 aassess_threat(only_if_unassessed=True)
        - 跨用户并发同目标评估不覆盖（repository WHERE threat_level IS NULL）

    异常处理：
        - 不抛业务异常（全部转成 failed/skipped），由调用方决定降级策略
        - asyncio.TimeoutError → skipped（个别目标慢）
        - TargetNotFoundError → skipped（目标不存在或跨租户，已被删/评估）
        - 其他异常 → failed（运维排查）

    参数：
        target_ids: 待评估目标列表（去重保序，自动忽略 None/<=0）
        concurrency: 并发上限，clamp [1, 20]（默认 5）
        timeout_per_target: 单目标超时秒数，clamp [1.0, 60.0]（默认 5.0s）

    返回：BatchAssessResult
    """
    if not target_ids:
        return BatchAssessResult()

    # 去重保序，过滤非法值
    seen: set[int] = set()
    unique_ids: list[int] = []
    for tid in target_ids:
        if not isinstance(tid, int) or tid <= 0:
            continue
        if tid in seen:
            continue
        seen.add(tid)
        unique_ids.append(tid)
    if not unique_ids:
        return BatchAssessResult()

    concurrency = max(1, min(20, concurrency))
    timeout_per_target = max(1.0, min(60.0, timeout_per_target))

    semaphore = asyncio.Semaphore(concurrency)
    assessed: list[int] = []
    failed: list[tuple[int, str]] = []
    skipped: list[int] = []

    async def _one(tid: int) -> None:
        async with semaphore:
            try:
                async with asyncio.timeout(timeout_per_target):
                    await aassess_threat(tid, only_if_unassessed=True)
                    assessed.append(tid)
            except asyncio.TimeoutError:
                skipped.append(tid)
                logger.warning(
                    "aassess_threat_batch timeout target_id=%s timeout=%.1fs",
                    tid, timeout_per_target,
                )
            except TargetNotFoundError:
                # 目标不存在 / 跨租户 / 已被删 → 业务幂等，计入 skipped
                skipped.append(tid)
            except Exception as e:
                failed.append((tid, f"{type(e).__name__}: {e}"))
                logger.warning(
                    "aassess_threat_batch failed target_id=%s err=%s: %s",
                    tid, type(e).__name__, e,
                    exc_info=False,
                )

    await asyncio.gather(*[_one(tid) for tid in unique_ids])
    return BatchAssessResult(assessed, failed, skipped)
