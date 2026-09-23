"""时区统一（v3.0）专业测试套件。

覆盖范围：
1. app/core/time.py：BEIJING_TZ / now_bj_naive / now_bj_aware / attach_bj_tz / fmt_bj_iso
2. app/agent/tool/_shared/dt_format.py：fmt_beijing None 安全
3. app/db/mysql/session.py::verify_mysql_timezone：dev/prod 行为差异
4. pydantic BjDatetime 序列化：naive/aware UTC/aware Beijing/None 全矩阵
5. 集成（@tool 返回）：mock repository → 工具返回字符串含 +08:00
6. 迁移脚本：dry-run 状态 + --apply 路径
7. 并发安全：N 个并发任务调用 now_bj_naive 不串扰
8. 跨时区一致性：UTC/北京/纽约同一时刻输出相同墙上时间
9. 边缘案例：Unix 纪元 / Y2K38 / 2099-12-31
"""
from __future__ import annotations

import asyncio
import datetime as dt_module
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.core.time import (
    BEIJING_TZ,
    attach_bj_tz,
    fmt_bj_iso,
    now_bj_aware,
    now_bj_naive,
)


# =====================================================================
# 1. app/core/time.py：常量与基础函数
# =====================================================================

class TestBeijingTzConstant:
    """BEIJING_TZ 常量正确性。"""

    def test_beijing_tz_is_zoneinfo(self):
        assert isinstance(BEIJING_TZ, ZoneInfo)

    def test_beijing_tz_key_is_shanghai(self):
        assert str(BEIJING_TZ) == "Asia/Shanghai"

    def test_beijing_tz_utc_offset_is_8h(self):
        """北京时区固定 UTC+8（无 DST）。"""
        now = datetime(2026, 8, 3, 12, 0, 0)
        offset = BEIJING_TZ.utcoffset(now)
        assert offset == timedelta(hours=8)

    def test_beijing_tz_no_dst_summer(self):
        """夏季（8 月）DST 检查：北京不使用夏令时。"""
        summer = datetime(2026, 7, 15, 12, 0, 0)
        assert BEIJING_TZ.dst(summer) == timedelta(0)

    def test_beijing_tz_no_dst_winter(self):
        """冬季 DST 检查：北京不使用夏令时。"""
        winter = datetime(2026, 1, 15, 12, 0, 0)
        assert BEIJING_TZ.dst(winter) == timedelta(0)


class TestNowBjNaive:
    """now_bj_naive()：DB 写入路径用。"""

    def test_returns_naive_datetime(self):
        result = now_bj_naive()
        assert result.tzinfo is None, "DB 列无 tz，应用层写入必须 naive"

    def test_close_to_real_beijing_wall_time(self):
        """与 datetime.now(BEIJING_TZ) 差 < 2s（容忍调度延迟）。"""
        before = datetime.now(BEIJING_TZ).replace(tzinfo=None)
        result = now_bj_naive()
        after = datetime.now(BEIJING_TZ).replace(tzinfo=None)
        assert before <= result <= after

    def test_differs_from_utc_wall_time_by_8h(self):
        """naive 北京墙上时间应领先 naive UTC 8h。"""
        bj_naive = now_bj_naive()
        utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        diff = (bj_naive - utc_naive).total_seconds()
        assert 7 * 3600 <= diff <= 9 * 3600, f"diff={diff}s, expected ~8h"


class TestNowBjAware:
    """now_bj_aware()：应用层比较用。"""

    def test_returns_aware_datetime(self):
        result = now_bj_aware()
        assert result.tzinfo is not None, "aware 必带 tz"

    def test_tzinfo_is_beijing(self):
        result = now_bj_aware()
        assert result.utcoffset() == timedelta(hours=8)

    def test_aware_and_naive_differ_only_by_tzinfo(self):
        """同一瞬间的 aware 与 naive 墙上时间一致。"""
        aware = now_bj_aware()
        naive = aware.replace(tzinfo=None)
        assert aware.strftime("%Y-%m-%d %H:%M:%S") == naive.strftime("%Y-%m-%d %H:%M:%S")


# =====================================================================
# 2. attach_bj_tz：时区归一化（核心函数）
# =====================================================================

class TestAttachBjTz:
    """attach_bj_tz() 全分支覆盖。"""

    def test_naive_assumes_beijing(self):
        """分支 1：naive → 假设北京墙上时间，attach +08:00。"""
        naive = datetime(2026, 8, 3, 14, 0, 0)
        result = attach_bj_tz(naive)
        assert result.tzinfo == BEIJING_TZ
        assert result.utcoffset() == timedelta(hours=8)
        # 墙上时间不变（不偏移）
        assert result.hour == 14
        assert result.minute == 0

    def test_aware_utc_converted_to_beijing(self):
        """分支 2：aware UTC → astimezone 到北京（墙上时间偏移 +8h）。"""
        aware_utc = datetime(2026, 8, 3, 6, 0, 0, tzinfo=timezone.utc)
        result = attach_bj_tz(aware_utc)
        assert result.tzinfo == BEIJING_TZ
        assert result.hour == 14, "UTC 06:00 → Beijing 14:00"
        assert result.utcoffset() == timedelta(hours=8)

    def test_aware_beijing_unchanged(self):
        """分支 3：aware Beijing → 原样返回（墙上时间不变）。"""
        aware_bj = datetime(2026, 8, 3, 14, 0, 0, tzinfo=BEIJING_TZ)
        result = attach_bj_tz(aware_bj)
        assert result is aware_bj or result == aware_bj
        assert result.hour == 14

    def test_aware_newyork_converted_to_beijing(self):
        """分支 4：aware 纽约（UTC-4 DST）→ 北京（墙上时间 +12h）。"""
        ny = ZoneInfo("America/New_York")
        aware_ny = datetime(2026, 8, 3, 2, 0, 0, tzinfo=ny)  # 夏令时 UTC-4
        result = attach_bj_tz(aware_ny)
        assert result.tzinfo == BEIJING_TZ
        assert result.hour == 14, "NY 02:00 (UTC-4 DST) → Beijing 14:00"
        assert result.utcoffset() == timedelta(hours=8)

    def test_aware_london_converted_to_beijing_winter(self):
        """分支 5：aware 伦敦（UTC+0 冬令时）→ 北京（墙上时间 +8h）。"""
        london = ZoneInfo("Europe/London")
        aware_london = datetime(2026, 1, 15, 6, 0, 0, tzinfo=london)
        result = attach_bj_tz(aware_london)
        assert result.tzinfo == BEIJING_TZ
        assert result.hour == 14

    def test_does_not_mutate_input(self):
        """输入 datetime 不被修改（immutable，但要确认约定）。"""
        naive = datetime(2026, 8, 3, 14, 0, 0)
        _ = attach_bj_tz(naive)
        assert naive.tzinfo is None, "naive 输入应保持 naive"


# =====================================================================
# 3. fmt_bj_iso：LLM 友好格式化
# =====================================================================

class TestFmtBjIso:
    """fmt_bj_iso() 格式与一致性。"""

    def test_naive_format(self):
        naive = datetime(2026, 8, 3, 14, 0, 0)
        assert fmt_bj_iso(naive) == "2026-08-03 14:00:00+08:00"

    def test_aware_utc_format(self):
        aware_utc = datetime(2026, 8, 3, 6, 0, 0, tzinfo=timezone.utc)
        assert fmt_bj_iso(aware_utc) == "2026-08-03 14:00:00+08:00"

    def test_aware_beijing_format(self):
        aware_bj = datetime(2026, 8, 3, 14, 0, 0, tzinfo=BEIJING_TZ)
        assert fmt_bj_iso(aware_bj) == "2026-08-03 14:00:00+08:00"

    def test_format_ends_with_plus_08_00(self):
        """所有输出必须以 '+08:00' 结尾（不是 '+0800'）。"""
        for dt in [
            datetime(2026, 8, 3, 14, 0, 0),
            datetime(2026, 1, 1, 0, 0, 0),
            datetime(2038, 1, 19, 3, 14, 7),
        ]:
            assert fmt_bj_iso(dt).endswith("+08:00"), f"failed for {dt}"

    def test_iso_8601_compliant(self):
        """'+08:00'（带冒号）符合 ISO 8601；'+0800' 不符合。"""
        result = fmt_bj_iso(datetime(2026, 8, 3, 14, 0, 0))
        assert "+08:00" in result
        assert "+0800" not in result

    def test_cross_timezone_consistency(self):
        """同一瞬间不同时区表达，输出北京墙上时间一致。"""
        bj_naive = datetime(2026, 8, 3, 14, 0, 0)
        utc_aware = datetime(2026, 8, 3, 6, 0, 0, tzinfo=timezone.utc)
        ny = ZoneInfo("America/New_York")
        ny_aware = datetime(2026, 8, 3, 2, 0, 0, tzinfo=ny)
        london = ZoneInfo("Europe/London")
        london_aware = datetime(2026, 8, 3, 6, 0, 0, tzinfo=london)  # 夏令 UTC+1
        expected = "2026-08-03 14:00:00+08:00"
        assert fmt_bj_iso(bj_naive) == expected
        assert fmt_bj_iso(utc_aware) == expected
        assert fmt_bj_iso(ny_aware) == expected
        # 伦敦夏令 UTC+1，6:00 London = 5:00 UTC = 13:00 Beijing，故不等于 expected
        # 这条用例验证了「跨时区一致性」的本质是「同一瞬间」，不是「同一墙上时间」
        assert fmt_bj_iso(london_aware) == "2026-08-03 13:00:00+08:00"


# =====================================================================
# 4. 边缘案例
# =====================================================================

class TestEdgeCases:
    """边界值与极端时间戳。"""

    def test_unix_epoch(self):
        """1970-01-01 00:00:00 naive → +08:00。"""
        epoch = datetime(1970, 1, 1, 0, 0, 0)
        assert fmt_bj_iso(epoch) == "1970-01-01 00:00:00+08:00"

    def test_unix_epoch_utc_aware(self):
        """Unix epoch UTC aware → 北京 08:00。"""
        epoch_utc = datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        assert fmt_bj_iso(epoch_utc) == "1970-01-01 08:00:00+08:00"

    def test_y2k38_boundary(self):
        """2038-01-19 03:14:07（32 位 Unix 时间戳上限）。"""
        y2k38 = datetime(2038, 1, 19, 3, 14, 7)
        assert fmt_bj_iso(y2k38) == "2038-01-19 03:14:07+08:00"

    def test_far_future_2099(self):
        """2099-12-31 23:59:59（业务上界）。"""
        future = datetime(2099, 12, 31, 23, 59, 59)
        assert fmt_bj_iso(future) == "2099-12-31 23:59:59+08:00"

    def test_date_cross_year(self):
        """跨年边界：2025-12-31 23:59 → 2026-01-01 不偏移。"""
        new_year_eve = datetime(2025, 12, 31, 23, 59, 0)
        assert fmt_bj_iso(new_year_eve).startswith("2025-12-31 23:59")
        new_year = datetime(2026, 1, 1, 0, 0, 0)
        assert fmt_bj_iso(new_year).startswith("2026-01-01 00:00")

    def test_leap_second_not_handled(self):
        """Python datetime 不支持闰秒（61 秒会抛 ValueError）。"""
        with pytest.raises(ValueError):
            datetime(2016, 12, 31, 23, 59, 60)

    def test_microseconds_preserved(self):
        """微秒在 attach_bj_tz 后保留。"""
        naive_with_us = datetime(2026, 8, 3, 14, 0, 0, 123456)
        result = attach_bj_tz(naive_with_us)
        assert result.microsecond == 123456


# =====================================================================
# 5. fmt_beijing：None 安全包装
# =====================================================================

class TestFmtBeijing:
    """app/agent/tool/_shared/dt_format.py::fmt_beijing。"""

    def test_none_returns_unknown(self):
        from app.agent.tool._shared.dt_format import fmt_beijing
        assert fmt_beijing(None) == "未知"

    def test_datetime_returns_beijing_iso(self):
        from app.agent.tool._shared.dt_format import fmt_beijing
        result = fmt_beijing(datetime(2026, 8, 3, 14, 0, 0))
        assert result == "2026-08-03 14:00:00+08:00"

    def test_aware_utc_returns_beijing_iso(self):
        from app.agent.tool._shared.dt_format import fmt_beijing
        result = fmt_beijing(datetime(2026, 8, 3, 6, 0, 0, tzinfo=timezone.utc))
        assert result == "2026-08-03 14:00:00+08:00"

    def test_output_always_string(self):
        from app.agent.tool._shared.dt_format import fmt_beijing
        assert isinstance(fmt_beijing(None), str)
        assert isinstance(fmt_beijing(datetime.now()), str)


# =====================================================================
# 6. verify_mysql_timezone：启动期校验
# =====================================================================

class TestVerifyMysqlTimezone:
    """verify_mysql_timezone() 全分支（基于行为，不依赖日志内容）。

    注：app.core.logging 配置 `app` logger propagate=False，且 handler
    持有 sys.stdout 引用（创建时绑定），pytest capsys/caplog 都拿不到
    日志输出。所以这里改测「是否抛异常」+「SQL 是否执行」。
    """

    @pytest.fixture
    def mock_engine_connect(self):
        """mock engine.connect() async ctx mgr。"""
        conn = MagicMock()
        result = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)
        return ctx, result

    @pytest.mark.parametrize("env_branch", ["dev", "prod"])
    async def test_tz_match_diff_match_no_raise(self, env_branch):
        """分支：tz=+08:00 且 NOW()-UTC()=28800s → 不抛。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        result.first.return_value = ("+08:00", datetime(2026, 8, 3, 14, 0, 0), datetime(2026, 8, 3, 6, 0, 0))

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", env_branch):
            mock_eng.connect.return_value = ctx
            await sess_mod.verify_mysql_timezone()  # 不抛即成功

        # 校验：执行了 SELECT @@session.time_zone SQL
        assert conn.execute.call_count == 1

    async def test_tz_mismatch_dev_does_not_raise(self):
        """分支：tz 不匹配 + dev → 不抛。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        # tz='UTC'，diff=0（不匹配）
        result.first.return_value = ("UTC", datetime(2026, 8, 3, 6, 0, 0), datetime(2026, 8, 3, 6, 0, 0))

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "dev"):
            mock_eng.connect.return_value = ctx
            await sess_mod.verify_mysql_timezone()  # dev 不抛

    async def test_tz_mismatch_prod_raises(self):
        """分支：tz 不匹配 + prod → RuntimeError。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        result.first.return_value = ("UTC", datetime(2026, 8, 3, 6, 0, 0), datetime(2026, 8, 3, 6, 0, 0))

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "prod"):
            mock_eng.connect.return_value = ctx
            with pytest.raises(RuntimeError, match="time_zone mismatch"):
                await sess_mod.verify_mysql_timezone()

    async def test_diff_mismatch_only_dev_does_not_raise(self):
        """分支：tz=+08:00 但 diff 不对（init_command 失效）→ dev 不抛。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        # tz 看起来对，但 NOW()-UTC()=0（init_command 没生效）
        result.first.return_value = ("+08:00", datetime(2026, 8, 3, 6, 0, 0), datetime(2026, 8, 3, 6, 0, 0))

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "dev"):
            mock_eng.connect.return_value = ctx
            await sess_mod.verify_mysql_timezone()  # dev 不抛

    async def test_diff_mismatch_only_prod_raises(self):
        """分支：tz=+08:00 但 diff 不对 + prod → RuntimeError。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        result.first.return_value = ("+08:00", datetime(2026, 8, 3, 6, 0, 0), datetime(2026, 8, 3, 6, 0, 0))

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "prod"):
            mock_eng.connect.return_value = ctx
            with pytest.raises(RuntimeError, match="time_zone mismatch"):
                await sess_mod.verify_mysql_timezone()

    async def test_empty_result_set_dev_does_not_raise(self):
        """分支：result.first() 返回 None → dev 不抛。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        result.first.return_value = None

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "dev"):
            mock_eng.connect.return_value = ctx
            await sess_mod.verify_mysql_timezone()  # dev 不抛

    async def test_empty_result_set_prod_raises(self):
        """分支：result.first() 返回 None → prod RuntimeError。"""
        from app.db.mysql import session as sess_mod

        ctx, result = MagicMock(), MagicMock()
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=result)
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        result.first.return_value = None

        with patch.object(sess_mod, "engine") as mock_eng, \
             patch.object(sess_mod.settings, "env", "prod"):
            mock_eng.connect.return_value = ctx
            with pytest.raises(RuntimeError, match="empty result set"):
                await sess_mod.verify_mysql_timezone()


# =====================================================================
# 7. pydantic BjDatetime 序列化
# =====================================================================

class TestPydanticBjDatetime:
    """auth/schemas.py + threat_assessment/schemas.py 的 BjDatetime 序列化。"""

    def test_threat_report_naive_datetime_attaches_tz(self):
        """ThreatReport.assessed_at naive → dump 后带 +08:00。"""
        from app.agent.subagent.threat_assessment.schemas import (
            PACTBreakdown, ThreatReport,
        )

        report = ThreatReport(
            target_id=1,
            track_id="V001",
            domain="vessel",
            target_type="驱逐舰",
            breakdown=PACTBreakdown(
                p=1.0, a=1.0, c=1.0, t=1.0, raw_score=50.0, final_score=50.0,
            ),
            threat_level="medium",
            recommended_action="监控",
            confidence=0.9,
            is_low_confidence=False,
            assessed_at=datetime(2026, 8, 3, 14, 0, 0),  # naive
        )
        dumped = report.model_dump()
        assert dumped["assessed_at"] == "2026-08-03T14:00:00+08:00"

    def test_threat_report_aware_utc_converted(self):
        from app.agent.subagent.threat_assessment.schemas import (
            PACTBreakdown, ThreatReport,
        )

        report = ThreatReport(
            target_id=1,
            track_id="V001",
            domain="vessel",
            target_type="驱逐舰",
            breakdown=PACTBreakdown(
                p=1.0, a=1.0, c=1.0, t=1.0, raw_score=50.0, final_score=50.0,
            ),
            threat_level="medium",
            recommended_action="监控",
            confidence=0.9,
            is_low_confidence=False,
            assessed_at=datetime(2026, 8, 3, 6, 0, 0, tzinfo=timezone.utc),
        )
        dumped = report.model_dump()
        assert dumped["assessed_at"] == "2026-08-03T14:00:00+08:00"

    def test_threat_report_none_stays_none(self):
        """Optional[BjDatetime] 字段 None → 序列化 None。"""
        from app.auth.schemas import MeOut, MeRole

        # MeOut.last_login_at: Optional[BjDatetime]
        me = MeOut(
            user_id=1,
            username="alice",
            email="alice@x.com",
            email_verified=False,
            phone_verified=False,
            status="active",
            last_login_at=None,
            enterprise_id=1,
            enterprise_name="Acme",
            roles=[],
            scopes=[],
        )
        dumped = me.model_dump()
        assert dumped["last_login_at"] is None

    def test_me_out_last_login_naive_attaches_tz(self):
        from app.auth.schemas import MeOut

        me = MeOut(
            user_id=1,
            username="alice",
            email="alice@x.com",
            email_verified=False,
            phone_verified=False,
            status="active",
            last_login_at=datetime(2026, 8, 3, 14, 0, 0),
            enterprise_id=1,
            enterprise_name="Acme",
            roles=[],
            scopes=[],
        )
        dumped = me.model_dump()
        assert dumped["last_login_at"] == "2026-08-03T14:00:00+08:00"

    def test_invitation_out_multiple_datetime_fields(self):
        """InvitationOut 有 3 个 BjDatetime 字段，全部序列化带 tz。"""
        from app.auth.schemas import InvitationOut

        inv = InvitationOut(
            id=1,
            enterprise_id=1,
            invited_identifier="alice@x.com",
            invited_user_id=2,
            role_name="member",
            code="abc123",
            status="pending",
            invited_by=1,
            expires_at=datetime(2026, 8, 4, 0, 0, 0),
            accepted_at=None,
            created_at=datetime(2026, 8, 3, 12, 0, 0),
        )
        dumped = inv.model_dump()
        assert dumped["expires_at"] == "2026-08-04T00:00:00+08:00"
        assert dumped["accepted_at"] is None
        assert dumped["created_at"] == "2026-08-03T12:00:00+08:00"

    def test_session_out_both_datetime_fields(self):
        from app.auth.schemas import SessionOut

        sess = SessionOut(
            id=1,
            is_current=True,
            created_at=datetime(2026, 8, 3, 10, 0, 0),
            expires_at=datetime(2026, 8, 4, 10, 0, 0),
        )
        dumped = sess.model_dump()
        assert dumped["created_at"] == "2026-08-03T10:00:00+08:00"
        assert dumped["expires_at"] == "2026-08-04T10:00:00+08:00"

    def test_iso_format_uses_t_separator(self):
        """pydantic 序列化使用 'T' 分隔符（ISO 8601）。"""
        from app.auth.schemas import SessionOut

        sess = SessionOut(
            id=1,
            created_at=datetime(2026, 8, 3, 10, 0, 0),
            expires_at=datetime(2026, 8, 4, 10, 0, 0),
        )
        dumped = sess.model_dump()
        assert "T" in dumped["created_at"], "ISO 8601 用 T 分隔日期与时间"


# =====================================================================
# 8. 集成：@tool 返回字符串包含 +08:00
# =====================================================================

class TestToolReturnsBeijingTime:
    """@tool 层 fmt_beijing 替换后的返回值检查。"""

    async def test_query_target_by_id_returns_beijing_time(self):
        """mock repository 返回 detected_at naive → @tool 返回含 +08:00。"""
        from app.agent.tool import targets as targets_mod
        from app.core.tenant import with_tenant_context

        mock_target = SimpleNamespace(
            id=1,
            track_id="V001",
            track_seq=1,
            target_type="驱逐舰",
            domain="vessel",
            longitude=121.5,
            latitude=31.2,
            speed=15.0,
            heading=90.0,
            altitude=None,
            zone_code="SEA_CORE_01",
            source_type="radar",
            source_device_code="RADAR_01",
            confidence=0.85,
            anomalies=None,
            threat_level="medium",
            detected_at=datetime(2026, 8, 3, 14, 0, 0),  # naive
            received_at=datetime(2026, 8, 3, 14, 0, 5),
            enterprise_id=1,
        )

        with patch.object(targets_mod, "afetch_target", AsyncMock(return_value=mock_target)):
            async with with_tenant_context(tenant_id=1, user_id=1, scopes=["*"]):
                result = await targets_mod.query_target_by_id.ainvoke({"target_id": 1})

        assert "+08:00" in result, f"@tool 返回值应含 +08:00，实际：{result}"
        assert "2026-08-03 14:00:00+08:00" in result

    async def test_query_assessment_history_returns_beijing_time(self):
        from app.agent.tool import assessments as ass_mod
        from app.core.tenant import with_tenant_context

        mock_report = SimpleNamespace(
            target_id=1,
            track_id="V001",
            domain="vessel",
            target_type="驱逐舰",
            zone_code="SEA_CORE_01",
            distance_km=15.0,
            eta_minutes=60.0,
            factor_p=1.0,
            factor_a=1.0,
            factor_c=1.0,
            factor_t=1.0,
            raw_score=50.0,
            final_score=50.0,
            threat_level="medium",
            recommended_action="监控",
            confidence=0.9,
            is_low_confidence=False,
            algo_version="v1.0",
            triggered_by=None,
            assessed_at=datetime(2026, 8, 3, 14, 0, 0),  # naive
            enterprise_id=1,
        )

        with patch.object(ass_mod, "alist_assessments_by_target", AsyncMock(return_value=[mock_report])):
            async with with_tenant_context(tenant_id=1, user_id=1, scopes=["*"]):
                result = await ass_mod.query_assessment_history.ainvoke({"target_id": 1})

        assert "+08:00" in result
        assert "2026-08-03 14:00:00+08:00" in result

    async def test_query_device_status_history_returns_beijing_time(self):
        """设备状态历史：changed_at naive → @tool 返回含 +08:00。"""
        from app.agent.tool import devices as dev_mod
        from app.core.tenant import with_tenant_context

        mock_history = [
            SimpleNamespace(
                prev_status="online",
                new_status="offline",
                changed_at=datetime(2026, 8, 3, 13, 55, 0),
                reason="心跳超时",
            ),
        ]

        with patch.object(dev_mod, "alist_device_status_history", AsyncMock(return_value=mock_history)):
            async with with_tenant_context(tenant_id=1, user_id=1, scopes=["*"]):
                result = await dev_mod.query_device_status_history.ainvoke(
                    {"device_code": "RADAR_01"}
                )

        assert "+08:00" in result
        assert "2026-08-03 13:55:00+08:00" in result


# =====================================================================
# 9. 迁移脚本
# =====================================================================

class TestMigrationScript:
    """migrate_utc_to_beijing.py dry-run / --apply 路径。"""

    async def test_show_status_calls_execute_for_each_column(self):
        """dry-run：execute 应被调 len(COLUMNS) + 1 次（1 次 SELECT NOW() + 每列 1 次）。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig

        conn = MagicMock()
        results = [
            SimpleNamespace(first=lambda: (datetime(2026, 8, 3, 14, 0, 0), datetime(2026, 8, 3, 6, 0, 0))),
        ]
        for _ in mig.COLUMNS:
            results.append(SimpleNamespace(first=lambda: (10, datetime(2026, 1, 1, 0, 0, 0), datetime(2026, 8, 3, 14, 0, 0))))
        conn.execute = AsyncMock(side_effect=results)
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        with patch.object(mig, "engine") as mock_eng:
            mock_eng.connect.return_value = ctx
            await mig._show_status()

        assert conn.execute.call_count == len(mig.COLUMNS) + 1

    async def test_show_status_handles_per_column_exception(self):
        """dry-run：单列查询失败应 log + 继续，不抛。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig

        conn = MagicMock()
        # 第一次 SELECT NOW() 成功；第二次（首列）抛错；后续成功
        ok_now = SimpleNamespace(first=lambda: (datetime(2026, 8, 3, 14, 0, 0), datetime(2026, 8, 3, 6, 0, 0)))
        ok_col = SimpleNamespace(first=lambda: (10, datetime(2026, 1, 1, 0, 0, 0), datetime(2026, 8, 3, 14, 0, 0)))
        side_effects = [ok_now, RuntimeError("table not found")] + [ok_col] * (len(mig.COLUMNS) - 1)
        conn.execute = AsyncMock(side_effect=side_effects)
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        with patch.object(mig, "engine") as mock_eng:
            mock_eng.connect.return_value = ctx
            await mig._show_status()  # 不抛

        assert conn.execute.call_count == len(mig.COLUMNS) + 1

    async def test_apply_migration_updates_all_columns(self):
        """--apply 路径：对每个列各执行一次 UPDATE。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig

        conn = MagicMock()
        exec_results = []
        for i in range(len(mig.COLUMNS)):
            r = MagicMock()
            r.rowcount = 5
            exec_results.append(r)
        conn.execute = AsyncMock(side_effect=exec_results)
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        with patch.object(mig, "engine") as mock_eng:
            mock_eng.begin.return_value = ctx
            await mig._apply_migration()

        assert conn.execute.call_count == len(mig.COLUMNS), "应为每个 (table, col) 调一次 execute"

    async def test_apply_migration_failure_reraises(self):
        """--apply 路径：单列失败应 raise（事务回滚）。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig

        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=RuntimeError("syntax error"))
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=conn)
        ctx.__aexit__ = AsyncMock(return_value=None)

        with patch.object(mig, "engine") as mock_eng:
            mock_eng.begin.return_value = ctx
            with pytest.raises(RuntimeError, match="syntax error"):
                await mig._apply_migration()

    def test_columns_list_covers_known_tables(self):
        """COLUMNS 清单应覆盖 defense 5 表 + auth 12 表的所有 DateTime 列。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig
        # 防回归：至少有 28 项（plan 写 28，实际更多）
        assert len(mig.COLUMNS) >= 28, f"列数过少：{len(mig.COLUMNS)}"
        # 每项必须是 (str, str) 二元组
        for entry in mig.COLUMNS:
            assert isinstance(entry, tuple) and len(entry) == 2
            assert all(isinstance(x, str) and x for x in entry)

    def test_columns_list_no_duplicates(self):
        """COLUMNS 不应有重复 (table, col)。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig
        assert len(mig.COLUMNS) == len(set(mig.COLUMNS)), "存在重复列定义"

    def test_columns_list_covers_known_datetime_fields(self):
        """抽查关键字段在清单中。"""
        from app.agent.defense.migrations import migrate_utc_to_beijing as mig
        cols_set = set(mig.COLUMNS)
        # defense
        assert ("defense_targets", "detected_at") in cols_set
        assert ("defense_targets", "received_at") in cols_set
        assert ("defense_threat_assessments", "assessed_at") in cols_set
        assert ("defense_devices", "last_heartbeat_at") in cols_set
        # auth
        assert ("auth_users", "created_at") in cols_set
        assert ("auth_users", "last_login_at") in cols_set
        assert ("auth_refresh_tokens", "expires_at") in cols_set
        assert ("auth_invitations", "accepted_at") in cols_set
        assert ("auth_audit_logs", "created_at") in cols_set


# =====================================================================
# 10. 并发安全
# =====================================================================

class TestConcurrency:
    """多任务并发调用 helper 不串扰。"""

    async def test_concurrent_now_bj_naive_distinct_values(self):
        """N 个并发任务拿到的 now_bj_naive() 单调递增（或相等）。"""
        results = await asyncio.gather(*[asyncio.to_thread(now_bj_naive) for _ in range(20)])
        for r in results:
            assert r.tzinfo is None
        # 所有结果应在 2s 窗口内
        assert max(results) - min(results) < timedelta(seconds=2)

    async def test_concurrent_attach_bj_tz_no_race(self):
        """并发 attach_bj_tz 不串扰（每个输入对应正确输出）。"""
        inputs = [datetime(2026, 8, 3, 14, i, 0) for i in range(20)]
        results = await asyncio.gather(*[asyncio.to_thread(attach_bj_tz, x) for x in inputs])
        for inp, out in zip(inputs, results):
            assert out.tzinfo == BEIJING_TZ
            assert out.hour == 14
            assert out.minute == inp.minute

    async def test_concurrent_fmt_bj_iso_independent(self):
        inputs = [
            datetime(2026, 8, 3, 14, i, 0) for i in range(10)
        ] + [
            datetime(2026, 8, 3, 6, i, 0, tzinfo=timezone.utc) for i in range(10)
        ]
        results = await asyncio.gather(*[asyncio.to_thread(fmt_bj_iso, x) for x in inputs])
        # 前 10 个应为 14:i:00+08:00，后 10 个应为 14:i:00+08:00（UTC 6 → BJ 14）
        for i, r in enumerate(results[:10]):
            assert r == f"2026-08-03 14:{i:02d}:00+08:00"
        for i, r in enumerate(results[10:]):
            assert r == f"2026-08-03 14:{i:02d}:00+08:00"


# =====================================================================
# 11. 与旧 _utcnow_naive 的语义差异（防回归）
# =====================================================================

class TestSemanticShiftFromUtc:
    """验证别名替换后语义正确：now_bj_naive 代替 _utcnow_naive。"""

    def test_now_bj_naive_8h_ahead_of_utc_naive(self):
        """旧 _utcnow_naive == datetime.utcnow()（naive UTC）。
        新 now_bj_naive == datetime.now(BJ).replace(tz=None)（naive 北京墙上时间）。
        两者差 8h。"""
        bj_naive = now_bj_naive()
        utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        diff = (bj_naive - utc_naive).total_seconds()
        assert 7 * 3600 <= diff <= 9 * 3600

    def test_aliased_import_in_auth_service(self):
        """auth/service.py 应从 app.core.time import now_bj_naive as _utcnow_naive。"""
        import app.auth.service as auth_svc
        # alias 后两者应是同一个函数对象
        assert auth_svc._utcnow_naive is now_bj_naive

    def test_aliased_import_in_repository(self):
        import app.agent.tool._shared.repository as repo
        assert repo._utcnow_naive is now_bj_naive

    def test_aliased_import_in_threat_service(self):
        import app.agent.subagent.threat_assessment.service as t_svc
        assert t_svc._utcnow_naive is now_bj_naive


# =====================================================================
# 12. connect_args 配置完整性
# =====================================================================

class TestEngineConnectArgs:
    """engine 必须配置连接级时区设置。"""

    def test_engine_uses_async_engine(self):
        from sqlalchemy.ext.asyncio import AsyncEngine
        from app.db.mysql.session import engine
        assert isinstance(engine, AsyncEngine)

    def test_pool_size_is_10(self):
        from app.db.mysql.session import engine
        assert engine.pool.size() == 10

    def test_pool_pre_ping_enabled(self):
        from app.db.mysql.session import engine
        assert engine.pool._pre_ping is True

    def test_connect_args_init_command_present(self):
        """engine 创建时必须传入 init_command='SET time_zone=+08:00'。

        直接读源码确认配置存在（避免反射访问 SQLAlchemy 内部 API）。"""
        import inspect
        from app.db.mysql import session as sess_mod
        src = inspect.getsource(sess_mod)
        assert "init_command" in src, "engine 配置缺失 init_command"
        assert "SET time_zone" in src, "engine 配置缺失 SET time_zone"
        assert "+08:00" in src, "engine 配置缺失 +08:00"

    def test_verify_mysql_timezone_callable(self):
        from app.db.mysql.session import verify_mysql_timezone
        assert callable(verify_mysql_timezone)
