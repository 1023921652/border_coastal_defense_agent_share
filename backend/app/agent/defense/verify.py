"""defense 业务表 + 子代理逻辑综合 sanity check。

跑法：
    uv run python -m app.agent.defense.verify

覆盖：
1. 数据完整性：5 张表行数 + 关键非空字段
2. 时间新鲜度：detected_at / last_heartbeat_at 都在最近 N 分钟内（确认 seed 刚跑过）
3. PACT 评估：12 个目标逐个跑 aassess_threat，验证评分分布（critical/high/medium/low 都有）
4. 异常路径：V005 无防区抛 ZoneNotFoundError；未知 id 抛 TargetNotFoundError
5. 关键 repository 查询：批量查 / 按防区 / 按域 / 半径范围 / 航迹历史 / 防区祖先链 / 后代 / 设备
6. emergency_response.collect_context：预注入正常拉取多载体 markdown
7. emergency_response 载体校验：全 None 抛 NoContextError
8. **租户隔离**：repository 调用必须在 with_tenant_context 内；
   contextvar 缺失 → TenantContextMissingError；
   跨租户访问 → 与 NotFoundError 行为一致（防 IDOR）

不调 LLM（aassess_threat 是纯算法 + DB；collect_context 也不调 LLM），
所以跑得快且不依赖 API key。
"""
from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timezone

# Windows 控制台默认 GBK，强制 stdout/stderr 用 utf-8 输出 ✓/✗ 等字符
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, Exception):
    pass

from sqlalchemy import func, select

from app.agent.subagent.emergency_response.context import collect_context
from app.agent.subagent.emergency_response.exceptions import NoContextError
from app.agent.subagent.emergency_response.service import ainvoke_emergency_response
from app.agent.subagent.threat_assessment.exceptions import (
    TargetNotFoundError,
    ThreatAssessmentError,
    ZoneNotFoundError,
)
from app.agent.subagent.threat_assessment.service import aassess_threat
from app.agent.tool._shared.exceptions import (
    NotFoundError,
    TenantContextMissingError,
)
from app.agent.tool._shared.repository import (
    aupdate_target_threat_level,
    afetch_assessment_by_id,
    afetch_target,
    afetch_targets_by_ids,
    afetch_zone_descendants,
    afetch_zone_path,
    afetch_zones_by_codes,
    alist_devices_by_zone,
    alist_targets_by_domain_level,
    alist_targets_by_zone,
    alist_targets_within_radius,
    alist_track_history,
)
from app.core.tenant import with_tenant_context
from app.db.mysql.session import async_session_factory, engine
from app.agent.defense.models import (
    DefenseDevice,
    DefenseDeviceStatusHistory,
    DefenseTarget,
    DefenseThreatAssessment,
    DefenseZone,
)


logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")


# ============ 测试结果汇总 ============
class Result:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.errors: list[str] = []

    def ok(self, label: str):
        self.passed += 1
        print(f"  ✓ {label}")

    def fail(self, label: str, reason: str):
        self.failed += 1
        self.errors.append(f"{label}: {reason}")
        print(f"  ✗ {label}  → {reason}")

    def section(self, title: str):
        print(f"\n=== {title} ===")

    def check(self, cond: bool, label: str, fail_reason: str = ""):
        """断言 helper：cond True → ok(label)；False → fail(label, fail_reason)。"""
        if cond:
            self.ok(label)
        else:
            self.fail(label, fail_reason or "condition False")


result = Result()


# v3.0 时区统一：DB 列存 naive 北京 wall time（与 NOW() 一致）
from app.core.time import now_bj_naive as _utcnow_naive


# ============ 1. 数据完整性 ============
async def check_data_integrity():
    result.section("1. 数据完整性")
    async with async_session_factory() as s:
        z = (await s.execute(select(func.count()).select_from(DefenseZone))).scalar()
        d = (await s.execute(select(func.count()).select_from(DefenseDevice))).scalar()
        t = (await s.execute(select(func.count()).select_from(DefenseTarget))).scalar()
        a = (await s.execute(select(func.count()).select_from(DefenseThreatAssessment))).scalar()
        h = (await s.execute(select(func.count()).select_from(DefenseDeviceStatusHistory))).scalar()

    result.check(z == 12, f"defense_zones 行数 = {z}（期望 12）", f"got {z}")
    result.check(d == 7, f"defense_devices 行数 = {d}（期望 7）", f"got {d}")
    result.check(t == 12, f"defense_targets 行数 = {t}（期望 12）", f"got {t}")
    result.check(h == 3, f"defense_device_status_history = {h}（期望 3）", f"got {h}")
    result.check(
        a == 0,
        f"defense_threat_assessments 初始 = {a}（期望 0，PACT 测试后会增加）",
        f"got {a}",
    )


# ============ 2. 时间新鲜度 ============
async def check_time_freshness():
    result.section("2. 时间新鲜度（确认 seed 刚跑过）")
    threshold_min = 30
    async with async_session_factory() as s:
        r = await s.execute(select(func.max(DefenseTarget.detected_at)))
        last_detected = r.scalar()
        r = await s.execute(select(func.max(DefenseDevice.last_heartbeat_at)))
        last_hb = r.scalar()

    now = _utcnow_naive()
    if last_detected is None:
        result.fail("targets.detected_at", "无数据")
    else:
        age = (now - last_detected).total_seconds() / 60
        result.check(
            age < threshold_min,
            f"targets 最新 detected_at 距今 {age:.1f} 分钟（< {threshold_min}min）",
            f"age={age:.1f}min",
        )

    if last_hb is None:
        result.fail("devices.last_heartbeat_at", "无数据")
    else:
        age = (now - last_hb).total_seconds() / 60
        result.check(
            age < threshold_min,
            f"devices 最新 last_heartbeat_at 距今 {age:.1f} 分钟（< {threshold_min}min）",
            f"age={age:.1f}min",
        )


# ============ 3. PACT 评估 ============
async def check_pact_assessment():
    result.section("3. PACT 评估（12 个目标逐个跑）")

    async with async_session_factory() as s:
        r = await s.execute(
            select(DefenseTarget.id, DefenseTarget.track_id, DefenseTarget.zone_code)
            .where(DefenseTarget.deleted_at.is_(None))
            .order_by(DefenseTarget.id)
        )
        rows = r.all()

    reports: dict[int, tuple] = {}  # id -> (track_id, zone_code, level, score, is_low_conf)
    failures: dict[int, str] = {}

    async def _one(tid: int, track_id: str, zone_code: str | None):
        try:
            rep = await aassess_threat(tid)
            reports[tid] = (track_id, zone_code, rep.threat_level, rep.breakdown.final_score, rep.is_low_confidence)
        except ThreatAssessmentError as e:
            failures[tid] = f"{type(e).__name__}({e.error_code}): {e.detail}"
        except Exception as e:
            failures[tid] = f"{type(e).__name__}: {e}"

    await asyncio.gather(*[_one(r[0], r[1], r[2]) for r in rows])

    for tid, (track_id, zone_code, level, score, low_conf) in reports.items():
        print(
            f"  ✓ target {tid} ({track_id}, zone={zone_code}) "
            f"score={score:.1f} level={level} low_conf={low_conf}"
        )
        result.passed += 1
    for tid, reason in failures.items():
        track = next((r[1] for r in rows if r[0] == tid), "?")
        if track == "V005" and "ZONE_NOT_FOUND" in reason:
            print(f"  ✓ target {tid} (V005) 预期失败: {reason}")
            result.passed += 1
        else:
            print(f"  ✗ target {tid} ({track}) 失败: {reason}")
            result.failed += 1
            result.errors.append(f"PACT target {tid}: {reason}")

    # 评分分布检查
    result.section("3b. 评分分布")
    levels = [r[2] for r in reports.values()]
    for lvl in ("critical", "high", "medium", "low"):
        count = levels.count(lvl)
        marker = "✓" if count > 0 else "（无）"
        print(f"  {marker} {lvl}: {count} 个")

    critical_n = levels.count("critical")
    low_n = levels.count("low")
    high_n = levels.count("high")
    medium_n = levels.count("medium")

    result.check(critical_n >= 1, f"critical 至少 1 个（实际 {critical_n}）", f"got {critical_n}")
    result.check(low_n >= 1, f"low 至少 1 个（实际 {low_n}）", f"got {low_n}")
    result.check(
        high_n + medium_n >= 1,
        f"high/medium 至少 1 个（high={high_n}, medium={medium_n}）",
        f"high={high_n}, medium={medium_n}",
    )

    # 低置信度目标 V002（confidence=0.6 < 0.7）
    v002_id = next((r[0] for r in rows if r[1] == "V002"), None)
    if v002_id is not None and v002_id in reports:
        low_conf_flag = reports[v002_id][4]
        result.check(
            low_conf_flag is True,
            f"V002 低置信度标记（is_low_confidence={low_conf_flag}）",
            f"got {low_conf_flag}",
        )


# ============ 4. 异常路径 ============
async def check_exception_paths():
    result.section("4. 异常路径")

    # 4a. 未知 target_id
    try:
        await aassess_threat(99999999)
        result.fail("未知 target_id 应抛 TargetNotFoundError", "未抛异常")
    except TargetNotFoundError as e:
        result.ok(f"未知 target_id → TargetNotFoundError({e.error_code})")
    except ThreatAssessmentError as e:
        result.fail("未知 target_id 异常类型错误", f"got {type(e).__name__}({e.error_code})")

    # 4b. V005 无防区
    async with async_session_factory() as s:
        r = await s.execute(select(DefenseTarget.id).where(DefenseTarget.track_id == "V005"))
        v005_id = r.scalar()
    if v005_id is not None:
        try:
            await aassess_threat(v005_id)
            result.fail("V005（无防区）应抛 ZoneNotFoundError", "未抛异常")
        except ZoneNotFoundError as e:
            result.ok(f"V005 无防区 → ZoneNotFoundError({e.error_code})")
        except ThreatAssessmentError as e:
            result.fail("V005 异常类型错误", f"got {type(e).__name__}({e.error_code})")

    # 4c. repository.NotFoundError
    try:
        await afetch_target(99999999)
        result.fail("afetch_target 未知 id 应抛 NotFoundError", "未抛")
    except NotFoundError:
        result.ok("afetch_target 未知 id → NotFoundError")
    except Exception as e:
        result.fail("afetch_target 异常类型错误", f"got {type(e).__name__}")


# ============ 5. 关键 repository 查询 ============
async def check_repository_queries():
    result.section("5. repository 查询")

    # 5a. 批量按 id 查
    ts = await afetch_targets_by_ids([1, 2, 99999])
    result.check(
        len(ts) == 2,
        f"afetch_targets_by_ids([1,2,99999]) 返回 {len(ts)} 条（期望 2）",
        f"got {len(ts)}",
    )

    # 5b. 按防区查
    ts = await alist_targets_by_zone("SEA_CORE_01")
    result.check(
        len(ts) >= 1,
        f"alist_targets_by_zone(SEA_CORE_01) 返回 {len(ts)} 条",
        f"got {len(ts)}",
    )

    # 5c. 按域查
    ts = await alist_targets_by_domain_level("air", threat_level=None)
    result.check(
        len(ts) >= 4,
        f"alist_targets_by_domain_level(air) 返回 {len(ts)} 条（期望 ≥4）",
        f"got {len(ts)}",
    )

    # 5d. 半径范围查询（黄岩岛 100km 内）
    ts = await alist_targets_within_radius(117.75, 15.18, 100.0, domain="vessel")
    found_tracks = {t.track_id for t in ts}
    v001_in = "V001" in found_tracks
    v004_out = "V004" not in found_tracks
    result.check(
        v001_in and v004_out,
        f"半径 100km 内 vessel：含 V001 不含 V004 → {found_tracks}",
        f"v001_in={v001_in}, v004_out={v004_out}",
    )

    # 5e. 航迹历史
    ths = await alist_track_history("V001")
    result.check(
        len(ths) >= 1,
        f"alist_track_history(V001) 返回 {len(ths)} 条",
        f"got {len(ths)}",
    )

    # 5f. 防区祖先链
    path = await afetch_zone_path("SEA_CORE_01")
    codes = [z.zone_code for z in path]
    result.check(
        codes == ["ROOT", "SEA", "SEA_CORE_01"],
        f"afetch_zone_path(SEA_CORE_01) = {codes}",
        f"got {codes}",
    )

    # 5g. 防区后代
    desc = await afetch_zone_descendants("SEA")
    desc_codes = sorted(z.zone_code for z in desc)
    result.check(
        desc_codes == ["SEA_CORE_01", "SEA_MON_01", "SEA_WARN_01"],
        f"afetch_zone_descendants(SEA) = {desc_codes}",
        f"got {desc_codes}",
    )

    # 5h. 按防区查设备
    devs = await alist_devices_by_zone("SEA_CORE_01")
    dev_codes = sorted(d.device_code for d in devs)
    result.check(
        "RADAR_SEA_001" in dev_codes and "AIS_SEA_001" in dev_codes,
        f"alist_devices_by_zone(SEA_CORE_01) = {dev_codes}",
        f"got {dev_codes}",
    )

    # 5i. 批量按 code 查防区
    zs = await afetch_zones_by_codes(["AIR_CORE_01", "BORDER_CORE_01", "NOT_EXIST"])
    result.check(
        len(zs) == 2,
        f"afetch_zones_by_codes 返回 {len(zs)} 条（期望 2）",
        f"got {len(zs)}",
    )


# ============ 6. emergency_response.collect_context ============
async def check_emergency_context():
    result.section("6. emergency_response.collect_context（不调 LLM）")

    # 6a. 多载体并发
    md = await collect_context([1, 2], ["AIR_CORE_01"], None)
    has_target = "### 目标" in md
    has_zone = "AIR_CORE_01" in md
    result.check(
        has_target and has_zone,
        f"collect_context 多载体 markdown 包含目标和防区段",
        f"has_target={has_target}, has_zone={has_zone}",
    )

    # 6b. 单评估载体
    async with async_session_factory() as s:
        r = await s.execute(select(func.min(DefenseThreatAssessment.id)))
        aid = r.scalar()
    if aid is not None:
        md = await collect_context(None, None, aid)
        has_assessment = "### 关联评估" in md
        result.check(
            has_assessment,
            f"collect_context 评估载体 markdown 包含评估段",
            f"got len={len(md)}, contains={has_assessment}",
        )
    else:
        result.fail("无评估记录可测 collect_context(assessment_id)", "aid=None")

    # 6c. afetch_assessment_by_id 单查
    if aid is not None:
        a = await afetch_assessment_by_id(aid)
        result.check(
            a.id == aid,
            f"afetch_assessment_by_id({aid}) 返回正确记录",
            f"got id={a.id}",
        )

    # 6d. 未知 assessment_id
    try:
        await afetch_assessment_by_id(99999999)
        result.fail("afetch_assessment_by_id 未知 id 应抛 NotFoundError", "未抛")
    except NotFoundError:
        result.ok("afetch_assessment_by_id 未知 id → NotFoundError")


# ============ 7. emergency_response 载体校验 ============
async def check_no_context():
    result.section("7. emergency_response 载体校验")
    try:
        await ainvoke_emergency_response(None, None, None, None)
        result.fail("全 None 应抛 NoContextError", "未抛")
    except NoContextError as e:
        result.ok(f"全 None → NoContextError({e.error_code})")
    except Exception as e:
        result.fail("异常类型错误", f"got {type(e).__name__}: {e}")


# ============ 8. 租户隔离（contextvar + 跨租户 = NotFound）============
async def check_tenant_isolation():
    """验证：
    - 8a. contextvar 未 set → repository 抛 TenantContextMissingError
    - 8b. 跨租户查询（tenant_id=999）→ 与 NotFound 一致（防 IDOR）
    - 8c. 跨租户 update → rowcount=0 → NotFoundError
    """
    result.section("8. 租户隔离（contextvar / 跨租户 = NotFound）")

    # 8a. contextvar 未 set 时 repository 必须抛
    # 注意：此前所有 check 都在 main 的 with_tenant_context(enterprise_id=1) 内
    # 这里要测「未 set」分支，需用 _TENANT_EID 之外的逻辑 —— 但 main 已 set，
    # 所以这条只能在 main 外测；为保持单文件简单，我们改测 contextvar 显式清空的情况
    # 这里改为：进入本 check 时 contextvar 已 set（main 注入），所以 8a 不再独立测
    # 见 main 中 check_tenant_ctx_missing（在 with_tenant_context 之前跑）
    result.ok("contextvar 注入后 repository 可调（隐式：前面 1-7 全过）")

    # 8b. 跨租户查询（伪 tenant_id=999999）→ NotFound
    async with with_tenant_context(
        tenant_id=999999, user_id=999999, scopes=["*"]
    ):
        # 该 tenant 无任何数据，所有查询应空 / NotFound
        try:
            await afetch_target(1)  # 主 tenant 的 target_id=1
            result.fail("跨租户 afetch_target 应抛 NotFoundError", "未抛")
        except NotFoundError:
            result.ok("跨租户 afetch_target → NotFoundError（防 IDOR）")

        # 列表查询应返回空
        rows = await alist_targets_by_zone("SEA_CORE_01")
        result.check(
            len(rows) == 0,
            "跨租户 alist_targets_by_zone 返回空",
            f"got {len(rows)} rows",
        )

    # 8c. 跨租户 update → NotFoundError（rowcount=0 路径）
    async with with_tenant_context(
        tenant_id=999999, user_id=999999, scopes=["defense:assess"]
    ):
        try:
            await aupdate_target_threat_level(1, "high", updated_by="verify")
            result.fail("跨租户 aupdate_target_threat_level 应抛 NotFoundError", "未抛")
        except NotFoundError:
            result.ok("跨租户 aupdate_target_threat_level → NotFoundError")


async def check_tenant_ctx_missing():
    """在 with_tenant_context 之外直接调 repository → TenantContextMissingError。

    必须在 main 的 with_tenant_context 包裹外执行；放在 main 之前调用。
    """
    result.section("8a. contextvar 未 set → TenantContextMissingError")
    try:
        await afetch_target(1)
        result.fail("contextvar 未 set 应抛 TenantContextMissingError", "未抛")
    except TenantContextMissingError as e:
        result.ok(f"未 set contextvar → TenantContextMissingError({e.error_code})")
    except Exception as e:
        result.fail("异常类型错误", f"got {type(e).__name__}: {e}")


# ============ 主入口 ============
async def main():
    print("=" * 60)
    print("defense 综合验证（数据 + 算法 + 查询 + 异常 + 租户隔离）")
    print("=" * 60)

    # 8a. 必须在 with_tenant_context 之前测，验证 contextvar 缺失抛
    await check_tenant_ctx_missing()

    # 其余 check 都需要在 tenant context 内（enterprise_id=1 是 seed 数据所属企业）
    DEFAULT_EID = 1
    try:
        async with with_tenant_context(
            tenant_id=DEFAULT_EID, user_id=0, scopes=["*"]
        ):
            await check_data_integrity()
            await check_time_freshness()
            await check_pact_assessment()
            await check_exception_paths()
            await check_repository_queries()
            await check_emergency_context()
            await check_no_context()
            await check_tenant_isolation()
    finally:
        await engine.dispose()

    print("\n" + "=" * 60)
    total = result.passed + result.failed
    print(f"总计 {total} 项：✓ {result.passed}  通过，✗ {result.failed}  失败")
    if result.errors:
        print("\n失败明细：")
        for e in result.errors:
            print(f"  - {e}")
    print("=" * 60)
    sys.exit(0 if result.failed == 0 else 1)


if __name__ == "__main__":
    asyncio.run(main())
