"""P1 态势聚合子代理 + 预制问答 + 历史检索 单测。

覆盖：
- repository 聚合函数（tenant filter + 业务正确性）
- situation.py 6 个 @tool（mock repository，三态返回）
- situation subagent service（超时 / 参数缺失 / 构建失败）
- chat/history.py（关键词提取 + 导出格式化）
- API 路由（presets / history / export）

约定：
- pytest-asyncio auto 模式，async def test_xxx 自动识别
- mock 用 unittest.mock.patch / AsyncMock
- 行为断言（不查 logger 文本，因 propagate=False）
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.tool._shared.exceptions import (
    DataAccessError,
    TenantContextMissingError,
)
from app.core.tenant import with_tenant_context


# ============ 辅助 ============
async def _seed_target(tid, **kwargs):
    """直接插入 defense_targets 记录（绕过 repository）。"""
    from app.agent.defense.models import DefenseTarget
    from app.db.mysql.session import async_session_factory

    defaults = dict(
        id=tid,
        enterprise_id=1,
        track_id=f"T{tid}",
        track_seq=tid,
        domain="vessel",
        target_type="驱逐舰",
        longitude=120.0,
        latitude=30.0,
        speed=10.0,
        heading=90.0,
        zone_code="SEA_CORE_01",
        source_type="radar",
        source_device_code="RADAR_01",
        confidence=0.9,
        detected_at=datetime.now().replace(tzinfo=None),
        received_at=datetime.now().replace(tzinfo=None),
        threat_level="medium",
        version=1,
    )
    defaults.update(kwargs)
    async with async_session_factory() as s:
        async with s.begin():
            s.add(DefenseTarget(**defaults))


async def _seed_device(code, **kwargs):
    """直接插入 defense_devices 记录。"""
    from app.agent.defense.models import DefenseDevice
    from app.db.mysql.session import async_session_factory

    defaults = dict(
        enterprise_id=1,
        device_code=code,
        device_name=f"设备-{code}",
        device_type="radar",
        domain_type="vessel",
        longitude=120.0,
        latitude=30.0,
        coverage_radius=50.0,
        status="online",
        zone_code="SEA_CORE_01",
        installed_at=datetime.now().replace(tzinfo=None),
        last_heartbeat_at=datetime.now().replace(tzinfo=None),
        version=1,
    )
    defaults.update(kwargs)
    async with async_session_factory() as s:
        async with s.begin():
            s.add(DefenseDevice(**defaults))


async def _seed_assessment(
    target_id: int,
    *,
    level: str = "medium",
    score: float = 50.0,
    assessed_at: datetime | None = None,
    zone_code: str = "SEA_CORE_01",
    track_id: str | None = None,
):
    """直接插一条威胁评估审计记录（绕过 service / repository 写入路径）。"""
    from app.agent.defense.models import DefenseThreatAssessment
    from app.db.mysql.session import async_session_factory

    if assessed_at is None:
        assessed_at = datetime.now().replace(tzinfo=None)
    if track_id is None:
        track_id = f"T{target_id}"
    async with async_session_factory() as s:
        async with s.begin():
            s.add(DefenseThreatAssessment(
                enterprise_id=1,
                target_id=target_id,
                track_id=track_id,
                domain="vessel",
                zone_code=zone_code,
                factor_p=1.0,
                factor_a=1.0,
                factor_c=1.0,
                factor_t=1.0,
                raw_score=score,
                final_score=score,
                threat_level=level,
                distance_km=10.0,
                eta_minutes=60.0,
                algo_version="1.0",
                assessed_at=assessed_at,
            ))


# ============ repository 聚合函数 ============
class TestSituationRepository:
    async def test_asummary_targets_by_domain_with_tenant(self):
        """seed 3 目标（vessel + air）→ 聚合返回按 domain 分组。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(1, domain="vessel", target_type="驱逐舰", threat_level="high")
            await _seed_target(2, domain="vessel", target_type="护卫舰", threat_level="low")
            await _seed_target(3, domain="air", target_type="战斗机", threat_level="critical")

            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain()

        # 应有 2 行：vessel + air
        domains = {r["domain"] for r in rows}
        assert domains == {"vessel", "air"}
        # vessel 总数 2
        vessel_total = sum(r["total"] for r in rows if r["domain"] == "vessel")
        assert vessel_total == 2

    async def test_asummary_targets_by_domain_tenant_isolation(self):
        """tenant=1 seed → tenant=2 查询应得空列表。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(10, domain="vessel")

        async with with_tenant_context(tenant_id=2, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain()
        assert rows == []

    async def test_asummary_targets_by_domain_tenant_missing(self):
        """不 set contextvar → 抛 TenantContextMissingError。"""
        from app.agent.tool._shared.repository import asummary_targets_by_domain
        with pytest.raises(TenantContextMissingError):
            await asummary_targets_by_domain()

    async def test_asummary_devices_by_status_overall(self):
        """seed 3 设备（2 online + 1 offline）→ overall 聚合。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device("D1", status="online")
            await _seed_device("D2", status="online")
            await _seed_device("D3", status="offline")

            from app.agent.tool._shared.repository import asummary_devices_by_status
            result = await asummary_devices_by_status(by="overall")

        assert result["total"] == 3
        assert result["online"] == 2
        assert result["offline"] == 1
        # online_rate = 2/3 ≈ 0.667
        assert abs(result["online_rate"] - 0.667) < 0.01

    async def test_asummary_devices_by_status_invalid_by(self):
        """by="xxx" → ValueError 被 SQLAlchemy 路径吞为 DataAccessError。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import asummary_devices_by_status
            # ValueError 不属于 SQLAlchemyError，会直接冒泡（业务可接受）
            with pytest.raises(ValueError):
                await asummary_devices_by_status(by="xxx")

    async def test_alist_offline_devices_threshold(self):
        """seed 设备 status=online 但心跳早于阈值 → 进入清单。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            old_hb = datetime.now().replace(tzinfo=None) - timedelta(minutes=30)
            await _seed_device("OLD", status="online", last_heartbeat_at=old_hb)
            await _seed_device("NEW", status="online",
                               last_heartbeat_at=datetime.now().replace(tzinfo=None))

            from app.agent.tool._shared.repository import alist_offline_devices
            result = await alist_offline_devices(threshold_minutes=5)

        codes = [d["device_code"] for d in result]
        assert "OLD" in codes
        assert "NEW" not in codes


# ============ track_id 去重 + 时间窗（P1.1 新增）============
class TestTrackDedup:
    """同 track_id 多 track_seq 时，聚合/列表按最新观测去重。"""

    async def test_asummary_targets_dedup_by_track_id(self):
        """V001 三 seq（low→med→high）+ V002（critical）→ total=2, high=1, critical=1。

        threat_level 取最新观测（MAX(detected_at)）那一条。
        """
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            # V001 三次观测，威胁等级递进
            await _seed_target(
                501, track_id="V001", track_seq=1, threat_level="low",
                detected_at=now - timedelta(hours=3),
            )
            await _seed_target(
                502, track_id="V001", track_seq=2, threat_level="medium",
                detected_at=now - timedelta(hours=2),
            )
            await _seed_target(
                503, track_id="V001", track_seq=3, threat_level="high",
                detected_at=now - timedelta(hours=1),
            )
            # V002 单次观测
            await _seed_target(
                504, track_id="V002", track_seq=1, threat_level="critical",
                detected_at=now,
            )

            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain(domain="vessel")

        # vessel 唯一 track_id 数 = 2（不是 4 行）
        vessel_total = sum(r["total"] for r in rows if r["domain"] == "vessel")
        assert vessel_total == 2
        # V001 取最新 seq=3 → high；V002 → critical
        vessel_rows = [r for r in rows if r["domain"] == "vessel"]
        sum_high = sum(r["high"] for r in vessel_rows)
        sum_crit = sum(r["critical"] for r in vessel_rows)
        sum_low = sum(r["low"] for r in vessel_rows)
        sum_med = sum(r["medium"] for r in vessel_rows)
        assert sum_high == 1
        assert sum_crit == 1
        assert sum_low == 0   # low 是 V001 旧观测，已被去重
        assert sum_med == 0    # medium 同理

    async def test_asummary_targets_with_time_window(self):
        """since=2h_ago 时，V001 最新观测（1h 前）在窗口内计 1；V003 最新（5h 前）在外不计。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            await _seed_target(
                601, track_id="W001", track_seq=1, threat_level="high",
                detected_at=now - timedelta(hours=1),
            )
            await _seed_target(
                602, track_id="W002", track_seq=1, threat_level="low",
                detected_at=now - timedelta(hours=5),
            )

            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain(
                domain="vessel", since=now - timedelta(hours=2)
            )

        total = sum(r["total"] for r in rows if r["domain"] == "vessel")
        assert total == 1  # 只有 W001 最新观测在窗口内

    async def test_asummary_targets_invalid_domain_raises(self):
        """domain='xxx' → ValueError（不被 try/except SQLAlchemy 吞）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import asummary_targets_by_domain
            with pytest.raises(ValueError):
                await asummary_targets_by_domain(domain="xxx")

    async def test_asummary_targets_zone_code_empty_raises(self):
        """zone_code 空串在 alist_targets_by_zone 显式抛 ValueError。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import alist_targets_by_zone
            with pytest.raises(ValueError):
                await alist_targets_by_zone("")

    async def test_alist_targets_by_zone_dedup(self):
        """同 track_id 两 seq 在防区列表中只返最新一条。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            await _seed_target(
                701, track_id="X001", track_seq=1,
                detected_at=now - timedelta(hours=2),
                zone_code="SEA_CORE_01",
            )
            await _seed_target(
                702, track_id="X001", track_seq=2,
                detected_at=now - timedelta(hours=1),
                zone_code="SEA_CORE_01",
            )
            # 另一个 track_id 也插一条，确认多 track 不互相干扰
            await _seed_target(
                703, track_id="X002", track_seq=1,
                detected_at=now,
                zone_code="SEA_CORE_01",
            )

            from app.agent.tool._shared.repository import alist_targets_by_zone
            result = await alist_targets_by_zone("SEA_CORE_01")

        # 2 个唯一 track_id
        assert len(result) == 2
        track_ids = {t.track_id for t in result}
        assert track_ids == {"X001", "X002"}
        # X001 返回的是最新 seq=2
        x001 = next(t for t in result if t.track_id == "X001")
        assert x001.track_seq == 2

    async def test_alist_track_history_keeps_all_seq(self):
        """航迹回放不去重，返回全部 seq。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            await _seed_target(
                801, track_id="H001", track_seq=1,
                detected_at=now - timedelta(hours=2),
            )
            await _seed_target(
                802, track_id="H001", track_seq=2,
                detected_at=now - timedelta(hours=1),
            )
            await _seed_target(
                803, track_id="H001", track_seq=3,
                detected_at=now,
            )

            from app.agent.tool._shared.repository import alist_track_history
            result = await alist_track_history("H001")

        assert len(result) == 3  # 三条 seq 全返回（不去重）

    async def test_dedup_with_backdated_seq(self):
        """时序倒挂：seq=2 的 detected_at 早于 seq=1 → 取 detected_at 更晚的 seq=1。

        旧的双 MAX 方案在此场景下会丢失目标：
        MAX(detected_at) = seq=1 的时间，MAX(track_seq) = 2，
        三元 JOIN 找不到 (track_seq=2 AND detected_at=seq=1时间) 的行。
        ROW_NUMBER 方案以 detected_at DESC 为首要排序，稳定取到 seq=1 那条。
        """
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            # seq=2 时间反而早（传感器延迟上报 / 重传场景）
            await _seed_target(
                1001, track_id="Y001", track_seq=1, threat_level="low",
                detected_at=now - timedelta(hours=1),
            )
            await _seed_target(
                1002, track_id="Y001", track_seq=2, threat_level="high",
                detected_at=now - timedelta(hours=2),
            )

            from app.agent.tool._shared.repository import (
                asummary_targets_by_domain, alist_targets_by_zone,
            )
            rows = await asummary_targets_by_domain(domain="vessel")
            listed = await alist_targets_by_zone("SEA_CORE_01")

        # 聚合：Y001 计 1 条（不会被丢失），threat_level 取 seq=1 的 low
        vessel_total = sum(r["total"] for r in rows if r["domain"] == "vessel")
        vessel_low = sum(r["low"] for r in rows if r["domain"] == "vessel")
        vessel_high = sum(r["high"] for r in rows if r["domain"] == "vessel")
        assert vessel_total == 1
        assert vessel_low == 1
        assert vessel_high == 0
        # 列表：只返 seq=1 那条（detected_at 更晚）
        y001 = [t for t in listed if t.track_id == "Y001"]
        assert len(y001) == 1
        assert y001[0].track_seq == 1
        assert y001[0].threat_level == "low"

    async def test_dedup_with_backdated_seq_and_time_window(self):
        """时间窗 + 时序倒挂：since=90min 前 → Z001 最新观测(now-1h)在窗内计 1。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            await _seed_target(
                1101, track_id="Z001", track_seq=1, threat_level="low",
                detected_at=now - timedelta(hours=1),
            )
            await _seed_target(
                1102, track_id="Z001", track_seq=2, threat_level="high",
                detected_at=now - timedelta(hours=3),
            )

            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain(
                domain="vessel", since=now - timedelta(minutes=90),
            )

        # 最新观测（seq=1, now-1h）在窗口内 → 计 1
        total = sum(r["total"] for r in rows if r["domain"] == "vessel")
        sum_low = sum(r["low"] for r in rows if r["domain"] == "vessel")
        assert total == 1
        assert sum_low == 1  # 取 detected_at 最晚那条的 threat_level


# ============ 周期对比（P1.1 增强）============
class TestPeriodCompare:
    async def test_acompare_targets_period_with_domain_filter(self):
        """domain='vessel' 时仅统计 vessel，air/border 不计。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            # 用「今天凌晨 1 点」明确落在本期窗口（避免凌晨 0:00~0:59 跑测试时
            # now-1h 落到昨天；新窗口按自然日对齐）
            today_00 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            ts = today_00 + timedelta(hours=1)
            # 本期 vessel 目标
            await _seed_target(
                901, track_id="PV1", track_seq=1, domain="vessel",
                detected_at=ts,
            )
            # 本期 air 目标（应被 domain 过滤掉）
            await _seed_target(
                902, track_id="PA1", track_seq=1, domain="air",
                detected_at=ts,
            )

            from app.agent.tool._shared.repository import acompare_targets_period
            result = await acompare_targets_period(days=1, domain="vessel")

        # current 窗口只统计 vessel：PV1 = 1
        assert result["current"]["by_domain"].get("vessel", 0) == 1
        # air 不应出现在结果
        assert "air" not in result["current"]["by_domain"]

    async def test_acompare_targets_period_invalid_days_clamps(self):
        """days=999 → repository 内 _clamp_int clamp 到 30（不抛错）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import acompare_targets_period
            # 不抛错即通过；返回结构完整即说明 clamp 成功
            result = await acompare_targets_period(days=999, domain="vessel")
        assert "current" in result and "previous" in result

    async def test_natural_day_alignment_today_in_current(self):
        """自然日对齐：seed [今天 00:30, 昨天 23:30]
        → 本期含今天那个，上期含昨天那个（临界点不重复计入）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            today_00 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            await _seed_target(
                911, track_id="T1", track_seq=1, domain="vessel",
                detected_at=today_00 + timedelta(minutes=30),  # 今天 00:30
            )
            await _seed_target(
                912, track_id="T2", track_seq=1, domain="vessel",
                detected_at=today_00 - timedelta(minutes=30),  # 昨天 23:30
            )

            from app.agent.tool._shared.repository import acompare_targets_period
            r = await acompare_targets_period(days=1, domain="vessel")

        assert r["current"]["by_domain"].get("vessel") == 1
        assert r["previous"]["by_domain"].get("vessel") == 1
        assert r["current"]["total"] == 1
        assert r["previous"]["total"] == 1

    async def test_natural_day_alignment_days2_includes_yesterday(self):
        """days=2: 本期 = 今天 + 昨天；上期 = 前天 + 大前天。
        seed [今天 00:30, 昨天 12:00, 前天 12:00] → 本期=2，上期=1。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            today_00 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            await _seed_target(
                921, track_id="D2A", track_seq=1, domain="vessel",
                detected_at=today_00 + timedelta(minutes=30),      # 今天
            )
            await _seed_target(
                922, track_id="D2B", track_seq=1, domain="vessel",
                detected_at=today_00 - timedelta(hours=12),        # 昨天
            )
            await _seed_target(
                923, track_id="D2C", track_seq=1, domain="vessel",
                detected_at=today_00 - timedelta(days=1, hours=12),  # 前天
            )

            from app.agent.tool._shared.repository import acompare_targets_period
            r = await acompare_targets_period(days=2, domain="vessel")

        # 本期 = 今天 + 昨天 = 2
        assert r["current"]["by_domain"].get("vessel") == 2
        # 上期 = 前天 + 大前天 = 仅 923 = 1
        assert r["previous"]["by_domain"].get("vessel") == 1


# ============ @tool 层 ============
class TestSituationTools:
    async def test_query_situation_summary_with_data(self):
        """mock repository → 验证 markdown 含态势概览段。"""
        from app.agent.tool.situation import query_situation_summary

        targets_rows = [
            {"domain": "vessel", "target_type": "驱逐舰", "total": 3,
             "critical": 1, "high": 0, "medium": 1, "low": 1},
        ]
        devices_dict = {"online": 2, "offline": 1, "total": 3, "online_rate": 0.667}

        with patch(
            "app.agent.tool.situation.asummary_targets_by_domain",
            new=AsyncMock(return_value=targets_rows),
        ), patch(
            "app.agent.tool.situation.asummary_devices_by_status",
            new=AsyncMock(return_value=devices_dict),
        ):
            result = await query_situation_summary.ainvoke({})

        assert "态势概览" in result
        assert "目标总数：3" in result
        assert "在线率" in result

    async def test_query_situation_summary_empty(self):
        """mock 返回 ([], {"total":0}) → 返回「暂无态势数据」"""
        from app.agent.tool.situation import query_situation_summary

        with patch(
            "app.agent.tool.situation.asummary_targets_by_domain",
            new=AsyncMock(return_value=[]),
        ), patch(
            "app.agent.tool.situation.asummary_devices_by_status",
            new=AsyncMock(return_value={"total": 0, "online_rate": 0}),
        ):
            result = await query_situation_summary.ainvoke({})

        assert "暂无态势数据" in result

    async def test_query_anomaly_targets_clamps_since_hours(self):
        """since_hours=99999 → 内部调 alist_anomaly_targets 时 clamp 到 168。"""
        from app.agent.tool import situation as sit

        captured = {}

        async def _fake(*, domain=None, since_hours=24, limit=100):
            captured["since_hours"] = since_hours
            return []

        with patch.object(sit, "alist_anomaly_targets", new=_fake):
            await sit.query_anomaly_targets.ainvoke({"since_hours": 99999})

        assert captured["since_hours"] == 168

    async def test_query_recent_threats_summary_invalid_level(self):
        """level="xxx" → 返 ⚠️ 字符串（不抛异常，不查 repository）。"""
        from app.agent.tool.situation import query_recent_threats_summary

        result = await query_recent_threats_summary.ainvoke({"level": "xxx"})
        assert "⚠️" in result
        assert "level 参数非法" in result

    async def test_query_device_fleet_status_with_offline(self):
        """mock offline 清单 → markdown 含「⚠️ 心跳超时」段。"""
        from app.agent.tool import situation as sit

        overall = {"online": 1, "offline": 1, "total": 2, "online_rate": 0.5}
        by_type = {"radar": {"total": 2, "online": 1, "offline": 1}}
        offline = [{"device_code": "OLD", "device_type": "radar",
                    "zone_code": "Z1", "offline_minutes": 30}]

        with patch.object(sit, "asummary_devices_by_status",
                          new=AsyncMock(side_effect=[overall, by_type])), \
             patch.object(sit, "alist_offline_devices",
                          new=AsyncMock(return_value=offline)):
            result = await sit.query_device_fleet_status.ainvoke({})

        assert "⚠️ 心跳超时" in result
        assert "OLD" in result

    async def test_query_device_fleet_status_data_error(self):
        """mock 抛 DataAccessError → @tool 返 ⚠️ 字符串。"""
        from app.agent.tool import situation as sit

        with patch.object(sit, "asummary_devices_by_status",
                          new=AsyncMock(side_effect=DataAccessError("boom"))):
            result = await sit.query_device_fleet_status.ainvoke({})
        assert "⚠️" in result
        assert "设备汇总失败" in result

    async def test_query_target_period_compare_passes_through_to_repo(self):
        """@tool 层不再 clamp，参数透传给 repository（由 repository 层 _clamp_int 校验）。"""
        from app.agent.tool import situation as sit

        captured = {}

        async def _fake(*, days=1, domain=None):
            captured["days"] = days
            captured["domain"] = domain
            return {
                "current": {"start": datetime.now(), "end": datetime.now(),
                            "total": 5, "by_domain": {"vessel": 5}},
                "previous": {"start": datetime.now(), "end": datetime.now(),
                             "total": 3, "by_domain": {"vessel": 3}},
                "delta_total": 2, "delta_pct": 0.667,
            }

        with patch.object(sit, "acompare_targets_period", new=_fake):
            result = await sit.query_target_period_compare.ainvoke(
                {"days": 999, "domain": "vessel"}
            )

        # @tool 透传（clamp 在 repository 层）
        assert captured["days"] == 999
        assert captured["domain"] == "vessel"
        assert "目标活动对比" in result

    async def test_query_target_count_by_domain_with_since_hours_filters(self):
        """since_hours=24 → repository 收到 since 参数（非 None）；标题含「近 24 小时」。"""
        from app.agent.tool import situation as sit

        captured = {}

        async def _fake(*, domain=None, zone_code=None, since=None, until=None):
            captured["since"] = since
            return [
                {"domain": "vessel", "target_type": "驱逐舰", "total": 1,
                 "critical": 0, "high": 0, "medium": 0, "low": 1, "unassessed": 0},
            ]

        with patch.object(sit, "asummary_targets_by_domain", new=_fake):
            result = await sit.query_target_count_by_domain.ainvoke(
                {"since_hours": 24}
            )

        # repository 收到 datetime（非 None），且约 24h 前
        assert captured["since"] is not None
        from datetime import timedelta as _td
        delta = sit.now_bj_naive() - captured["since"]
        assert _td(hours=23) < delta < _td(hours=25)
        # markdown 标题同步
        assert "三域目标数量对比（近 24 小时）" in result

    async def test_query_target_count_by_domain_clamps_large_since_hours(self):
        """since_hours=99999 → 内部 clamp 到 720；标题「（近 720 小时）」。"""
        from app.agent.tool import situation as sit

        captured = {}

        async def _fake(*, domain=None, zone_code=None, since=None, until=None):
            captured["since"] = since
            return []

        with patch.object(sit, "asummary_targets_by_domain", new=_fake):
            result = await sit.query_target_count_by_domain.ainvoke(
                {"since_hours": 99999}
            )

        # clamp 到 720 → since 约 720h 前
        assert captured["since"] is not None
        from datetime import timedelta as _td
        delta = sit.now_bj_naive() - captured["since"]
        assert _td(hours=719) < delta < _td(hours=721)
        # 空数据提示含时间窗
        assert "近 720 小时" in result

    async def test_query_target_count_by_domain_default_no_filter(self):
        """since_hours=None → repository 收到 since=None（向后兼容旧行为）。"""
        from app.agent.tool import situation as sit

        captured = {}

        async def _fake(*, domain=None, zone_code=None, since=None, until=None):
            captured["since"] = since
            return [
                {"domain": "vessel", "target_type": "驱逐舰", "total": 2,
                 "critical": 1, "high": 0, "medium": 0, "low": 1, "unassessed": 0},
                {"domain": "air", "target_type": "战斗机", "total": 1,
                 "critical": 0, "high": 1, "medium": 0, "low": 0, "unassessed": 0},
            ]

        with patch.object(sit, "asummary_targets_by_domain", new=_fake):
            result = await sit.query_target_count_by_domain.ainvoke({})

        # since 透传为 None
        assert captured["since"] is None
        # 标题无后缀（向后兼容）
        assert "三域目标数量对比\n" in result
        assert "近" not in result.split("\n")[0]  # 标题行不含「近 N 小时」



# ============ scope/window 文案辅助（P1.2 新增）============
class TestSituationScopeHelpers:
    """_scope_bj / _window_bj 纯函数：构造中文作用域与时间窗描述。"""

    def test_scope_bj_all_none(self):
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj(None, None) == "全域"

    def test_scope_bj_domain_only(self):
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj("vessel", None) == "海域"
        assert _scope_bj("air", None) == "空域"
        assert _scope_bj("border", None) == "边域"

    def test_scope_bj_with_zone(self):
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj("vessel", "SEA_CORE_01") == "海域 SEA_CORE_01 防区"
        assert _scope_bj(None, "Z1") == "Z1 防区"

    def test_scope_bj_full_when_all_false(self):
        """period_compare 场景：None+None 不显示，避免误导。"""
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj(None, None, full_when_all=False) == ""
        # 仅 domain 时仍显示，不受 full_when_all 影响
        assert _scope_bj("vessel", None, full_when_all=False) == "海域"

    def test_scope_bj_defensive_blank_zone(self):
        """zone_code 空串/仅空白 → 视为 None（防御性）。"""
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj(None, "   ") == "全域"
        assert _scope_bj("vessel", "  ") == "海域"

    def test_scope_bj_unknown_domain_passthrough(self):
        """非标准 domain（绕过 _validate_domain 的 caller）→ 原值返回，不抛。"""
        from app.agent.tool.situation import _scope_bj
        assert _scope_bj("xxx", None) == "xxx"

    def test_window_bj(self):
        from app.agent.tool.situation import _window_bj
        assert _window_bj(None) == "不限时间"
        assert _window_bj(24) == "近 24 小时"
        assert _window_bj(1) == "近 1 小时"


# ============ scope 在 markdown 标题/提示中的体现（P1.2 新增）============
class TestSituationScopeInMarkdown:
    async def test_query_situation_summary_scope_in_empty_hint(self):
        """空数据提示含作用域 + 时间窗（domain=vessel → 含'海域'，不再误导为'全域'）。"""
        from app.agent.tool import situation as sit

        with patch.object(sit, "asummary_targets_by_domain",
                          new=AsyncMock(return_value=[])), \
             patch.object(sit, "asummary_devices_by_status",
                          new=AsyncMock(return_value={"total": 0})):
            result = await sit.query_situation_summary.ainvoke(
                {"domain": "vessel", "zone_code": "SEA_CORE_01"}
            )
        assert "海域" in result
        assert "SEA_CORE_01 防区" in result
        assert "全域" not in result  # 关键：不再误导

    async def test_query_situation_summary_scope_in_title(self):
        """标题含作用域（domain=air → 标题含'空域'）。"""
        from app.agent.tool import situation as sit

        with patch.object(sit, "asummary_targets_by_domain",
                          new=AsyncMock(return_value=[
                              {"domain": "air", "target_type": "战斗机",
                               "total": 1, "critical": 0, "high": 0,
                               "medium": 1, "low": 0}])) as _a, \
             patch.object(sit, "asummary_devices_by_status",
                          new=AsyncMock(return_value={"total": 1, "online": 1})):
            result = await sit.query_situation_summary.ainvoke(
                {"domain": "air", "since_hours": 6}
            )
        assert "态势概览（空域" in result
        assert "近 6 小时" in result

    async def test_query_situation_summary_all_domain_no_window(self):
        """无 domain 无 since_hours → 标题'态势概览（全域，截至 ...）'，提示含'不限时间'。"""
        from app.agent.tool import situation as sit

        with patch.object(sit, "asummary_targets_by_domain",
                          new=AsyncMock(return_value=[])), \
             patch.object(sit, "asummary_devices_by_status",
                          new=AsyncMock(return_value={"total": 0})):
            result = await sit.query_situation_summary.ainvoke({})

        assert "作用域：全域" in result
        assert "时间：不限时间" in result

    async def test_query_target_period_compare_chinese_domain_tag(self):
        """period_compare domain=vessel 标题用中文「（仅 海域）」而非英文 domain=vessel。"""
        from app.agent.tool import situation as sit

        async def _fake(*, days=1, domain=None):
            return {
                "current": {"start": datetime.now(), "end": datetime.now(),
                            "total": 5, "by_domain": {"vessel": 5}},
                "previous": {"start": datetime.now(), "end": datetime.now(),
                             "total": 3, "by_domain": {"vessel": 3}},
                "delta_total": 2, "delta_pct": 0.667,
            }

        with patch.object(sit, "acompare_targets_period", new=_fake):
            result = await sit.query_target_period_compare.ainvoke(
                {"days": 1, "domain": "vessel"}
            )
        assert "海域" in result
        assert "domain=vessel" not in result
        # 全域场景（domain=None）：标题不显示作用域（表格已有 3 列）
        with patch.object(sit, "acompare_targets_period", new=_fake):
            result_all = await sit.query_target_period_compare.ainvoke({})
        assert "目标活动对比（1 天窗口）" in result_all
        assert "全域" not in result_all


# ============ situation subagent service ============
class TestSituationSubagent:
    async def test_ainvoke_situation_no_query(self):
        """query='' → NoSituationQueryError"""
        from app.agent.subagent.situation.exceptions import NoSituationQueryError
        from app.agent.subagent.situation.service import ainvoke_situation

        with pytest.raises(NoSituationQueryError):
            await ainvoke_situation("", None)

    async def test_ainvoke_situation_timeout(self):
        """mock inner agent.ainvoke 卡 60s → 40s wall clock 触发 TimeoutError。

        为加速测试，临时把 _INNER_TIMEOUT_SEC 改 0.05s。
        """
        from app.agent.subagent.situation import service as sit_service
        from app.agent.subagent.situation.exceptions import (
            SituationInvokeTimeoutError,
        )

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)

        # mock get_situation_agent 返回伪 agent
        fake_agent = SimpleNamespace(ainvoke=_slow)
        with patch.object(sit_service, "get_situation_agent",
                          new=AsyncMock(return_value=fake_agent)), \
             patch.object(sit_service, "_INNER_TIMEOUT_SEC", 0.05):
            with pytest.raises(SituationInvokeTimeoutError):
                await sit_service.ainvoke_situation("测试查询", None)

    async def test_route_to_situation_catches_no_query(self):
        """route_to_situation @tool 入口 try/except，NoQuery → 返 ⚠️ 字符串。"""
        from app.agent.subagent.situation.tools import route_to_situation

        result = await route_to_situation.ainvoke({"query": "  "})
        assert "⚠️" in result
        assert "未提供查询内容" in result


# ============ chat history helpers ============
class TestHistoryHelpers:
    def test_extract_keywords_basic(self):
        from app.chat.history import _extract_keywords

        text = "全域态势概况，统计海上目标多少"
        kws = _extract_keywords(text)
        assert "全域态势概况" in kws
        assert len(kws.split(",")) >= 2

    def test_extract_keywords_empty(self):
        from app.chat.history import _extract_keywords
        assert _extract_keywords("") == ""

    def test_merge_keywords_preserves_words(self):
        """_merge_keywords 在超限时按完整词截断，不切断中文字节。"""
        from app.chat.history import _merge_keywords

        # 旧 30 字符 + 新 30 字符，max_chars=50 → 应只装下第一个完整词
        existing = "态势,海空目标,异常目标"
        incoming = "设备在线率,威胁评估,防区分布"
        merged = _merge_keywords(existing, incoming, max_chars=50)
        # 所有保留的词必须是完整原词，不能是切断的子串
        for word in merged.split(","):
            assert word in {existing, incoming, *existing.split(","), *incoming.split(",")}
        # 不超限
        assert len(merged) <= 50

    def test_merge_keywords_dedup(self):
        from app.chat.history import _merge_keywords

        merged = _merge_keywords("态势,目标", "目标,异常")
        assert merged.split(",") == ["态势", "目标", "异常"]

    def test_messages_to_markdown_skips_system(self):
        """SystemMessage 必须跳过（避免泄漏 system_prompt）。"""
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        from app.chat.history import messages_to_markdown

        msgs = [
            SystemMessage(content="SECRET PROMPT"),
            HumanMessage(content="hello"),
            AIMessage(content="world"),
        ]
        md = messages_to_markdown(msgs)
        assert "SECRET PROMPT" not in md
        assert "hello" in md
        assert "world" in md

    def test_messages_to_dict(self):
        from langchain_core.messages import AIMessage, HumanMessage

        from app.chat.history import messages_to_dict

        msgs = [HumanMessage(content="hi"), AIMessage(content="hello")]
        out = messages_to_dict(msgs)
        assert len(out) == 2
        # OpenAI 标准角色名（user/assistant），非 LangChain 类名小写
        assert out[0]["role"] == "user"
        assert out[1]["role"] == "assistant"


# ============ API 路由 ============
class TestPresetsAndHistoryAPI:
    # 旧 /v1/chat/history* 路由已破坏性废弃，历史 API 测试迁到 test_chat_history_v2.py。
    # 此类仅保留 presets 等非历史相关用例。

    async def test_presets_returns_5(self, owner_client):
        """5 条预制问答，全部 suggested_route=route_to_situation。"""
        client, headers, *_ = owner_client
        r = await client.get("/v1/chat/presets", headers=headers)
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 5
        assert {item["id"] for item in data} == {"Q1", "Q2", "Q3", "Q4", "Q5"}
        assert all(item["suggested_route"] == "route_to_situation" for item in data)

    @pytest.mark.skip(reason="旧 /v1/chat/history 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_history_empty(self, owner_client):
        """空库 → total=0, items=[]"""
        client, headers, *_ = owner_client
        r = await client.get("/v1/chat/history", headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 0
        assert body["items"] == []

    @pytest.mark.skip(reason="旧 /v1/chat/history 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_history_after_upsert(self, owner_client):
        """直接调 _upsert_session_index → 查 history → total=1。"""
        client, headers, eid, uid = owner_client
        from app.chat.history import _upsert_session_index

        await _upsert_session_index(
            thread_id="test-tid-1",
            enterprise_id=eid,
            user_id=uid,
            user_msg="全域态势概况",
            assistant_msg="截至 2026-08-04 全域共 ...",
        )
        r = await client.get("/v1/chat/history", headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert body["items"][0]["title"] == "全域态势概况"

    @pytest.mark.skip(reason="旧 /v1/chat/history 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_history_keyword_search(self, owner_client):
        """upsert 后用 keyword=态势 查 → 命中。"""
        client, headers, eid, uid = owner_client
        from app.chat.history import _upsert_session_index

        await _upsert_session_index(
            thread_id="test-tid-2",
            enterprise_id=eid,
            user_id=uid,
            user_msg="全域态势概况",
            assistant_msg="...",
        )
        r = await client.get(
            "/v1/chat/history", params={"keyword": "态势"}, headers=headers
        )
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert "态势" in (body["items"][0]["title"] or "")

    @pytest.mark.skip(reason="旧 /v1/chat/history 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_history_cross_tenant_isolation(self, owner_client):
        """tenant A upsert → tenant B 查 → 空（不抛 404，防存在性泄露）。"""
        client, headers, eid, uid = owner_client
        from app.chat.history import _upsert_session_index

        await _upsert_session_index(
            thread_id="tenant-a-tid",
            enterprise_id=eid,
            user_id=uid,
            user_msg="tenant A secret",
            assistant_msg="...",
        )
        # 用 tenant B（不同 user）建第二个 owner
        from app.tests.conftest import _bootstrap_enterprise

        # owner_client fixture 已占用 username 'owner'；直接用新 username 注册
        r = await client.post(
            "/v1/auth/register",
            json={"username": "owner2", "email": "owner2@x.com",
                  "password": "Owner1234"},
        )
        assert r.status_code == 201
        uid2 = r.json()["user_id"]
        async with _bootstrap_enterprise(uid2, "Beta Inc", "beta") as eid2:
            r = await client.post(
                "/v1/auth/login/enterprise",
                json={"enterprise_id": eid2, "identifier": "owner2",
                      "password": "Owner1234"},
            )
            token2 = r.json()["access_token"]
            headers2 = {"Authorization": f"Bearer {token2}"}

            r = await client.get("/v1/chat/history", headers=headers2)
            assert r.status_code == 200
            assert r.json()["total"] == 0  # 跨租户看不到

    @pytest.mark.skip(reason="旧 /v1/chat/history/{tid}/export 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_export_invalid_format(self, owner_client):
        """format=xxx → 422"""
        client, headers, *_ = owner_client
        r = await client.get(
            "/v1/chat/history/whatever/export",
            params={"format": "xxx"},
            headers=headers,
        )
        assert r.status_code == 422

    @pytest.mark.skip(reason="旧 /v1/chat/history/{tid}/export 路由已废弃，迁移到 test_chat_history_v2.py")
    async def test_export_session_not_found(self, owner_client):
        """thread_id 不存在 → 404"""
        client, headers, *_ = owner_client
        r = await client.get(
            "/v1/chat/history/no-such-tid/export",
            params={"format": "md"},
            headers=headers,
        )
        assert r.status_code == 404


# ============ situation 预评估（_pre_evaluate_unassessed）============
class TestSituationPreEvaluate:
    """9 项：覆盖 feature flag / scope gate / repository 错误 / timeout /
    partial failure / overflow / clamped ids / 集成调用顺序。
    """

    async def test_pre_evaluate_skipped_when_disabled(self):
        """settings.situation_pre_evaluate_enabled=False → 不调 alist_unassessed_targets。"""
        from app.agent.subagent.situation import service as sit_service

        with patch.object(sit_service, "settings") as mock_settings, \
             patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock()) as mock_alist:
            mock_settings.situation_pre_evaluate_enabled = False
            await sit_service._pre_evaluate_unassessed()
        mock_alist.assert_not_called()

    async def test_pre_evaluate_skipped_without_scope(self):
        """无 defense:assess scope → 不调 aassess_threat_batch。"""
        from app.agent.subagent.situation import service as sit_service

        with patch.object(sit_service, "settings") as mock_settings, \
             patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(return_value=[])) as mock_alist, \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock()) as mock_batch:
            mock_settings.situation_pre_evaluate_enabled = True
            mock_settings.situation_pre_evaluate_max_targets = 20
            mock_settings.situation_pre_evaluate_concurrency = 5
            mock_settings.situation_pre_evaluate_timeout_seconds = 30.0

            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=[],  # 不含 defense:assess
            ):
                await sit_service._pre_evaluate_unassessed()

        # alist 也不应被调用（scope gate 在 alist 之前）
        mock_alist.assert_not_called()
        mock_batch.assert_not_called()

    async def test_pre_evaluate_no_targets_returns_early(self):
        """alist 返空 → 不调 batch。"""
        from app.agent.subagent.situation import service as sit_service

        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(return_value=[])) as mock_alist, \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock()) as mock_batch:
            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                await sit_service._pre_evaluate_unassessed()
        mock_alist.assert_awaited_once()
        mock_batch.assert_not_called()

    async def test_pre_evaluate_list_data_error_returns(self):
        """alist 抛 DataAccessError → warn + return（不抛）。"""
        from app.agent.subagent.situation import service as sit_service

        err = DataAccessError("DB down")
        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(side_effect=err)), \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock()) as mock_batch:
            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                # 不应抛
                await sit_service._pre_evaluate_unassessed()
        mock_batch.assert_not_called()

    async def test_pre_evaluate_list_timeout_returns(self):
        """alist 卡 10s + timeout=0.1 → return（不抛 TimeoutError）。"""
        from app.agent.subagent.situation import service as sit_service

        async def _slow(*args, **kwargs):
            await asyncio.sleep(10)

        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(side_effect=_slow)), \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock()) as mock_batch, \
             patch.object(sit_service, "settings") as mock_settings:
            mock_settings.situation_pre_evaluate_enabled = True
            mock_settings.situation_pre_evaluate_max_targets = 20
            mock_settings.situation_pre_evaluate_concurrency = 5
            mock_settings.situation_pre_evaluate_timeout_seconds = 0.1

            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                # 不应抛
                await sit_service._pre_evaluate_unassessed()
        mock_batch.assert_not_called()

    async def test_pre_evaluate_batch_partial_failure_no_raise(self):
        """batch 返 failed=[(2, ...)] → INFO 日志（不抛）。"""
        from app.agent.subagent.threat_assessment.service import BatchAssessResult
        from app.agent.subagent.situation import service as sit_service

        targets = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        result = BatchAssessResult(
            assessed=[1], failed=[(2, "RuntimeError: x")], skipped=[],
        )
        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(return_value=targets)), \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock(return_value=result)) as mock_batch:
            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                # 不应抛
                await sit_service._pre_evaluate_unassessed()
        mock_batch.assert_awaited_once()

    async def test_pre_evaluate_overflow_clamps_ids(self):
        """21 个未评估 + max=20 → batch 接收前 20 个 id。"""
        from app.agent.subagent.situation import service as sit_service

        targets = [SimpleNamespace(id=i) for i in range(1, 22)]  # 21 个
        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(return_value=targets)) as mock_alist, \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock(return_value=SimpleNamespace(
                              assessed_count=0, failed_count=0, skipped_count=0,
                              assessed=[], failed=[], skipped=[],
                          ))) as mock_batch, \
             patch.object(sit_service, "settings") as mock_settings:
            mock_settings.situation_pre_evaluate_enabled = True
            mock_settings.situation_pre_evaluate_max_targets = 20
            mock_settings.situation_pre_evaluate_concurrency = 5
            mock_settings.situation_pre_evaluate_timeout_seconds = 30.0

            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                await sit_service._pre_evaluate_unassessed()

        # alist 用 max_targets + 1 = 21 查（判断 overflow）
        mock_alist.assert_awaited_once()
        called_limit = mock_alist.call_args.kwargs.get("limit")
        assert called_limit == 21, f"expected limit=21, got {called_limit}"
        # batch 接收的 ids 应是前 20 个
        called_ids = mock_batch.call_args.args[0]
        assert called_ids == list(range(1, 21)), (
            f"expected [1..20], got {called_ids}"
        )

    async def test_pre_evaluate_calls_batch_with_full_args(self):
        """验证 batch 调用含 concurrency 参数（透传 settings）。"""
        from app.agent.subagent.situation import service as sit_service

        targets = [SimpleNamespace(id=1)]
        with patch.object(sit_service, "alist_unassessed_targets",
                          new=AsyncMock(return_value=targets)), \
             patch.object(sit_service, "aassess_threat_batch",
                          new=AsyncMock(return_value=SimpleNamespace(
                              assessed_count=1, failed_count=0, skipped_count=0,
                              assessed=[1], failed=[], skipped=[],
                          ))) as mock_batch, \
             patch.object(sit_service, "settings") as mock_settings:
            mock_settings.situation_pre_evaluate_enabled = True
            mock_settings.situation_pre_evaluate_max_targets = 20
            mock_settings.situation_pre_evaluate_concurrency = 3
            mock_settings.situation_pre_evaluate_timeout_seconds = 30.0

            async with with_tenant_context(
                tenant_id=1, user_id=10, scopes=["defense:assess"],
            ):
                await sit_service._pre_evaluate_unassessed()

        assert mock_batch.call_args.kwargs.get("concurrency") == 3

    async def test_ainvoke_situation_invokes_pre_evaluate(self):
        """ainvoke_situation 在 inner agent 之前调 _pre_evaluate_unassessed。"""
        from app.agent.subagent.situation import service as sit_service

        call_log: list[str] = []

        async def _fake_pre():
            call_log.append("pre")

        async def _fake_agent(*args, **kwargs):
            call_log.append("agent")
            return {"messages": [SimpleNamespace(content="ok")]}

        fake_agent = SimpleNamespace(
            ainvoke=AsyncMock(side_effect=_fake_agent),
        )
        with patch.object(sit_service, "_pre_evaluate_unassessed",
                          new=_fake_pre), \
             patch.object(sit_service, "get_situation_agent",
                          new=AsyncMock(return_value=fake_agent)):
            result = await sit_service.ainvoke_situation("测试", None)

        # 验证顺序：pre 在 agent 之前
        assert call_log == ["pre", "agent"], (
            f"expected pre before agent, got {call_log}"
        )
        assert result == "ok"


# ============ repository 新增 alist_unassessed_targets + unassessed 列 ============
class TestRepositoryUnassessed:
    """3 项：alist 过滤 / dedup / asummary 返回 unassessed 列。"""

    async def test_alist_unassessed_targets_filters_null(self):
        """seed threat_level=NULL + threat_level='high' → 仅返 NULL 那条。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(701, track_id="X701", threat_level=None)
            await _seed_target(702, track_id="X702", threat_level="high")

            from app.agent.tool._shared.repository import alist_unassessed_targets
            result = await alist_unassessed_targets()

        ids = [t.id for t in result]
        assert 701 in ids
        assert 702 not in ids

    async def test_alist_unassessed_targets_dedup_by_track(self):
        """同 track_id 多 seq → 仅最新观测（即便最新 NULL 旧的高）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            now = datetime.now().replace(tzinfo=None)
            # 旧观测：seq=1, threat_level=high（已评估）
            await _seed_target(
                801, track_id="X808", track_seq=1, threat_level="high",
                detected_at=now - timedelta(hours=2),
            )
            # 最新观测：seq=2, threat_level=NULL（未评估）
            await _seed_target(
                802, track_id="X808", track_seq=2, threat_level=None,
                detected_at=now - timedelta(hours=1),
            )

            from app.agent.tool._shared.repository import alist_unassessed_targets
            result = await alist_unassessed_targets()

        ids = [t.id for t in result]
        # 仅最新 seq=2（NULL）应出现
        assert 802 in ids
        assert 801 not in ids

    async def test_asummary_returns_unassessed_column(self):
        """聚合 SQL 返回 dict 含 unassessed 计数。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(901, track_id="X901", threat_level=None)
            await _seed_target(902, track_id="X902", threat_level="high")
            await _seed_target(903, track_id="X903", threat_level=None)

            from app.agent.tool._shared.repository import asummary_targets_by_domain
            rows = await asummary_targets_by_domain()

        total_unassessed = sum(r.get("unassessed", 0) for r in rows)
        assert total_unassessed == 2, f"expected 2 unassessed, got {total_unassessed}"


# ============ device summary 按域/防区过滤（domain 统一 vessel）============
class TestDeviceSummaryDomainFilter:
    """asummary_devices_by_status 接受 domain/zone_code，SQL 过滤 domain_type。

    项目已统一 domain_type 取值与 DefenseTarget.domain 一致（vessel/air/border），
    无需映射层；这里覆盖三模式（overall/by_type/by_zone）× 过滤组合。
    """

    async def test_asummary_devices_with_domain_vessel_filters(self):
        """domain='vessel' → 仅返 vessel 设备；seed vessel+air → total=1。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device("D-V1", domain_type="vessel", status="online")
            await _seed_device("D-A1", domain_type="air", status="online")

            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            r = await asummary_devices_by_status(by="overall", domain="vessel")

        assert r["total"] == 1
        assert r["online"] == 1

    async def test_asummary_devices_with_domain_air_filters(self):
        """domain='air' → 过滤 domain_type='air'。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device("D-V2", domain_type="vessel")
            await _seed_device("D-A2", domain_type="air", status="offline")

            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            r = await asummary_devices_by_status(by="overall", domain="air")

        assert r["total"] == 1
        assert r["offline"] == 1

    async def test_asummary_devices_with_zone_code_filters(self):
        """zone_code 过滤：seed 2 防区 → 仅返指定防区。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device("D-Z1", zone_code="ZONE_A")
            await _seed_device("D-Z2", zone_code="ZONE_B")

            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            r = await asummary_devices_by_status(
                by="overall", zone_code="ZONE_A"
            )

        assert r["total"] == 1

    async def test_asummary_devices_by_type_with_domain_still_groups_type(self):
        """by='by_type' + domain='vessel' → 分桶按 device_type，仅含 vessel 设备。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device(
                "D-T1", domain_type="vessel", device_type="radar", status="online"
            )
            await _seed_device(
                "D-T2", domain_type="vessel", device_type="ais", status="offline"
            )
            await _seed_device(
                "D-T3", domain_type="air", device_type="radar", status="online"
            )

            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            r = await asummary_devices_by_status(by="by_type", domain="vessel")

        # vessel 域内 radar + ais 各 1；air radar 不计
        assert set(r.keys()) == {"radar", "ais"}
        assert r["radar"]["total"] == 1
        assert r["ais"]["total"] == 1

    async def test_asummary_devices_default_no_filter_backcompat(self):
        """domain=None + zone_code=None → 不加 WHERE，向后兼容旧行为。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_device("D-B1", domain_type="vessel")
            await _seed_device("D-B2", domain_type="air")
            await _seed_device("D-B3", domain_type="border")

            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            r = await asummary_devices_by_status(by="overall")

        assert r["total"] == 3

    async def test_asummary_devices_invalid_domain_raises(self):
        """domain='xxx' → ValueError（@tool 层会捕获转 ⚠️）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            from app.agent.tool._shared.repository import (
                asummary_devices_by_status,
            )
            with pytest.raises(ValueError):
                await asummary_devices_by_status(by="overall", domain="xxx")


# ============ @tool 设备段标题随作用域同步（P1.2 域码统一后续）============
class TestSituationToolDeviceScope:
    """query_situation_summary markdown 设备段标题随 domain/zone_code 变化。

    修复「主 agent 输出边海空在线率」问题：之前 @tool 不传 domain 给
    asummary_devices_by_status，设备段是全网汇总；现在透传 + 标题同步。
    """

    async def test_query_situation_summary_device_section_scope_in_title(self):
        """domain='vessel' → markdown 含「### 设备（海域）」。"""
        from app.agent.tool.situation import query_situation_summary

        targets_rows = [
            {"domain": "vessel", "target_type": "驱逐舰", "total": 1,
             "critical": 0, "high": 0, "medium": 0, "low": 1, "unassessed": 0},
        ]
        devices_dict = {"online": 1, "offline": 0, "total": 1, "online_rate": 1.0}

        with patch(
            "app.agent.tool.situation.asummary_targets_by_domain",
            new=AsyncMock(return_value=targets_rows),
        ), patch(
            "app.agent.tool.situation.asummary_devices_by_status",
            new=AsyncMock(return_value=devices_dict),
        ) as m_dev:
            result = await query_situation_summary.ainvoke({"domain": "vessel"})

        # 关键断言：repository 收到 domain 透传
        _, kwargs = m_dev.call_args
        assert kwargs.get("domain") == "vessel"
        # markdown 标题同步
        assert "### 设备（海域）" in result

    async def test_query_situation_summary_device_section_all_domain_no_suffix(self):
        """domain=None + zone_code=None → 标题就是「### 设备」（无后缀）。"""
        from app.agent.tool.situation import query_situation_summary

        targets_rows = [
            {"domain": "vessel", "target_type": "驱逐舰", "total": 1,
             "critical": 0, "high": 0, "medium": 0, "low": 1, "unassessed": 0},
        ]
        devices_dict = {"online": 1, "offline": 0, "total": 1, "online_rate": 1.0}

        with patch(
            "app.agent.tool.situation.asummary_targets_by_domain",
            new=AsyncMock(return_value=targets_rows),
        ), patch(
            "app.agent.tool.situation.asummary_devices_by_status",
            new=AsyncMock(return_value=devices_dict),
        ):
            result = await query_situation_summary.ainvoke({})

        assert "### 设备\n" in result


# ============ asummary_threats_recent 按目标去重（修复重复计数 bug）============
class TestThreatsRecentDedup:
    """asummary_threats_recent 按 target_id 去重（取窗口内最新评估）。

    修复「同目标多次评估被全部计入」bug：threat_assessments 是 append-only
    审计表，每评估一次写一行；直接 count(*) 会把同一目标的多次评估都统计，
    返回评估次数而非目标数。改造后用 ROW_NUMBER 子查询取每 target_id 窗口内
    最新评估，再聚合。
    """

    async def test_same_target_multiple_assessments_counted_once(self):
        """target 1 写 3 条 critical 评估（不同 assessed_at）
        → by_level critical count = 1（不是 3）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(1, threat_level="critical")
            now = datetime.now().replace(tzinfo=None)
            await _seed_assessment(1, level="critical", score=90.0,
                                   assessed_at=now - timedelta(hours=2))
            await _seed_assessment(1, level="critical", score=92.0,
                                   assessed_at=now - timedelta(hours=1))
            await _seed_assessment(1, level="critical", score=94.0,
                                   assessed_at=now)

            from app.agent.tool._shared.repository import asummary_threats_recent
            r = await asummary_threats_recent(since_hours=24)

        crit = [b for b in r["by_level"] if b["level"] == "critical"]
        assert len(crit) == 1
        assert crit[0]["count"] == 1
        assert r["total"] == 1

    async def test_latest_assessment_in_window_used(self):
        """target 2 写 [24h前 medium, 1h前 high] 两条
        → high count = 1, medium count = 0（取窗口内最新评估算等级）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(2, threat_level="high")
            now = datetime.now().replace(tzinfo=None)
            await _seed_assessment(2, level="medium", score=50.0,
                                   assessed_at=now - timedelta(hours=23))
            await _seed_assessment(2, level="high", score=70.0,
                                   assessed_at=now - timedelta(hours=1))

            from app.agent.tool._shared.repository import asummary_threats_recent
            r = await asummary_threats_recent(since_hours=24)

        levels = {b["level"]: b["count"] for b in r["by_level"]}
        assert levels.get("high") == 1
        assert levels.get("medium", 0) == 0
        assert r["total"] == 1

    async def test_total_equals_sum_of_unique_targets(self):
        """target 3,4,5 分别写 2/2/1 条评估
        → total = 3（不是 5）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(3, threat_level="high")
            await _seed_target(4, threat_level="medium")
            await _seed_target(5, threat_level="low")
            now = datetime.now().replace(tzinfo=None)
            for tid in (3, 4):
                await _seed_assessment(tid, level="medium", score=50.0,
                                       assessed_at=now - timedelta(hours=1))
                await _seed_assessment(tid, level="high", score=70.0,
                                       assessed_at=now)
            await _seed_assessment(5, level="low", score=20.0,
                                   assessed_at=now)

            from app.agent.tool._shared.repository import asummary_threats_recent
            r = await asummary_threats_recent(since_hours=24)

        assert r["total"] == 3

    async def test_avg_score_uses_latest_only(self):
        """target 6 写 [score=80, score=90] 两条 high 评估
        → by_level avg_score = 90（取最新评估，不是均值 85）。"""
        async with with_tenant_context(tenant_id=1, user_id=0, scopes=["*"]):
            await _seed_target(6, threat_level="high")
            now = datetime.now().replace(tzinfo=None)
            await _seed_assessment(6, level="high", score=80.0,
                                   assessed_at=now - timedelta(hours=1))
            await _seed_assessment(6, level="high", score=90.0,
                                   assessed_at=now)

            from app.agent.tool._shared.repository import asummary_threats_recent
            r = await asummary_threats_recent(since_hours=24)

        high = [b for b in r["by_level"] if b["level"] == "high"]
        assert len(high) == 1
        # 取最新评估的 score=90，不是均值 85
        assert abs(high[0]["avg_score"] - 90.0) < 0.1
        assert high[0]["min_score"] == 90.0
        assert high[0]["max_score"] == 90.0

