"""aassess_threat_batch 单测（生产级批量评估）。

覆盖：
- 空输入 / 去重保序 / 并发限制 / 单目标超时 / 失败收集 / TargetNotFound / 幂等透传

约定：
- patch `app.agent.subagent.threat_assessment.service.aassess_threat`，
  不实际执行 PACT 算法也不写 DB
- 行为断言（assessed/failed/skipped 列表 + 计数属性）
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.subagent.threat_assessment.service import (
    BatchAssessResult,
    aassess_threat_batch,
)
from app.agent.subagent.threat_assessment.exceptions import TargetNotFoundError


# patch 目标：service 模块内部对 aassess_threat 的引用
_AASSESS_PATH = "app.agent.subagent.threat_assessment.service.aassess_threat"


class TestAassessThreatBatch:
    """批量评估 7 项单测。"""

    async def test_empty_input_returns_empty(self):
        """空列表 → 返空 BatchAssessResult，计数全 0。"""
        result = await aassess_threat_batch([])
        assert isinstance(result, BatchAssessResult)
        assert result.assessed == []
        assert result.failed == []
        assert result.skipped == []
        assert result.assessed_count == 0
        assert result.failed_count == 0
        assert result.skipped_count == 0

    async def test_dedup_preserves_order(self):
        """[1, 2, 1, 3] → 评估 [1, 2, 3]，顺序保留。"""
        with patch(_AASSESS_PATH, new=AsyncMock()) as mock_assess:
            # 模拟成功评估
            mock_assess.return_value = object()
            result = await aassess_threat_batch([1, 2, 1, 3])

        assert result.assessed == [1, 2, 3]
        assert result.failed == []
        assert result.skipped == []
        # 调用次数 = 3（去重后）
        assert mock_assess.call_count == 3

    async def test_concurrency_respected(self):
        """Semaphore(2) + 5 目标 → 任意时刻并发 <= 2。"""
        current = 0
        peak = 0

        async def _mock_assess(tid, *, only_if_unassessed=False):
            nonlocal current, peak
            current += 1
            peak = max(peak, current)
            await asyncio.sleep(0.05)  # 模拟 PACT 计算 + DB 写
            current -= 1

        with patch(_AASSESS_PATH, side_effect=_mock_assess):
            await aassess_threat_batch(
                [1, 2, 3, 4, 5], concurrency=2, timeout_per_target=2.0,
            )

        # peak <= concurrency (2)
        assert peak <= 2, f"concurrency exceeded: peak={peak}"
        # 至少发生过并发（>1），否则测不出限制效果
        assert peak >= 2, f"concurrency never reached 2: peak={peak}"

    async def test_single_target_timeout_skipped(self):
        """aassess_threat 卡 10s + timeout_per_target=0.1 → 计 skipped 不阻塞其它。"""
        async def _mock_assess(tid, *, only_if_unassessed=False):
            if tid == 666:
                await asyncio.sleep(10)  # 这个目标会超时
            return object()

        with patch(_AASSESS_PATH, side_effect=_mock_assess):
            result = await aassess_threat_batch(
                [666, 1, 2], concurrency=3, timeout_per_target=0.2,
            )

        # 666 计入 skipped，其它正常评估
        assert 666 in result.skipped
        assert 1 in result.assessed
        assert 2 in result.assessed
        assert result.failed == []

    async def test_single_target_failure_recorded(self):
        """aassess_threat 抛 RuntimeError → 计 failed，其它目标继续。"""
        async def _mock_assess(tid, *, only_if_unassessed=False):
            if tid == 42:
                raise RuntimeError("PACT algorithm crashed")
            return object()

        with patch(_AASSESS_PATH, side_effect=_mock_assess):
            result = await aassess_threat_batch(
                [42, 1, 2], concurrency=3, timeout_per_target=5.0,
            )

        # 42 计入 failed，其它正常评估
        assert any(tid == 42 for tid, _ in result.failed)
        assert 1 in result.assessed
        assert 2 in result.assessed
        assert result.skipped == []

    async def test_target_not_found_skipped(self):
        """TargetNotFoundError → 计 skipped（不是 failed）。"""
        async def _mock_assess(tid, *, only_if_unassessed=False):
            if tid == 999:
                raise TargetNotFoundError("target_id=999")
            return object()

        with patch(_AASSESS_PATH, side_effect=_mock_assess):
            result = await aassess_threat_batch(
                [999, 1], concurrency=2, timeout_per_target=5.0,
            )

        # 999 计 skipped（业务幂等：已被删 / 跨租户 / 不存在）
        assert 999 in result.skipped
        assert 1 in result.assessed
        assert result.failed == []

    async def test_only_if_unassessed_passed_through(self):
        """aassess_threat_batch 内部强制 only_if_unassessed=True（防并发脏写）。"""
        with patch(_AASSESS_PATH, new=AsyncMock()) as mock_assess:
            mock_assess.return_value = object()
            await aassess_threat_batch([1, 2])

        # 验证每次调用都传了 only_if_unassessed=True
        for call in mock_assess.call_args_list:
            assert call.kwargs.get("only_if_unassessed") is True, (
                f"expected only_if_unassessed=True, got {call}"
            )

    async def test_invalid_ids_filtered(self):
        """非法 id（None / <=0 / 非整数）应被过滤，不计入任何桶。"""
        with patch(_AASSESS_PATH, new=AsyncMock()) as mock_assess:
            mock_assess.return_value = object()
            result = await aassess_threat_batch([1, None, 0, -5, 2, "x", 1])  # type: ignore

        # 仅 1, 2 通过过滤（去重后）
        assert result.assessed == [1, 2]
        assert mock_assess.call_count == 2
