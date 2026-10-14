"""tracks 激活链单测：activator busy-lock 跳拍 / 开关 / 直调研判图 /
MaritimeError 分类处理 / 异常全捕 + subscriber 坏包丢弃 / passive 不激活
/ 锁维护四态（active 续期降级、passive 接管、Redis 异常维持现状）。
纯内存单测（mock ainvoke_maritime，不触 MySQL/Redis/LLM）。"""
from __future__ import annotations

import asyncio

import pytest

from app.agent.subagent.maritime import service as maritime_svc
from app.agent.subagent.maritime.exceptions import (
    MaritimeNoDataError,
    MaritimeTimeoutError,
)
from app.agent.tracks import activator as act_mod
from app.agent.tracks import subscriber as sub_mod
from app.agent.tracks.schemas import TrackPoint
from app.agent.tracks.window import track_registry

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
async def _clean_registry():
    await track_registry.clear()
    act_mod.set_auto_agent(None)
    yield
    await track_registry.clear()
    act_mod.set_auto_agent(None)


def _now_iso() -> str:
    """当前北京时刻 ISO 串——测试 ts 必须相对当前时间，写死历史日期跨天后会被
    TTL 窗口当过期点清掉（append_batch 返回 0 → 断言全崩，踩过的坑）。"""
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _pts(tid="T-9", n=1):
    return [
        TrackPoint(
            target_id=tid, lon=121.5, lat=31.2, sog=5.0, cog=90.0,
            ts=_now_iso(), flag="unknown", anomaly_tags=[],
        )
        for _ in range(n)
    ]


# ============ activator：busy-lock / 开关 / 直调研判图 ============


class TestActivator:
    async def test_busy_lock_skips(self, monkeypatch):
        called = []
        monkeypatch.setattr(act_mod, "_run_maritime_round", called.append)
        # 模拟上一轮未完成：先占锁
        async with act_mod._activate_lock:
            await act_mod.maybe_activate(3)
        assert called == []   # 跳拍，不排队

    async def test_disabled_flag_skips(self, monkeypatch):
        called = []
        monkeypatch.setattr(act_mod, "_run_maritime_round", called.append)
        monkeypatch.setattr(act_mod.settings, "tracks_auto_activation_enabled", False)
        await act_mod.maybe_activate(3)
        assert called == []

    async def test_run_round_invokes_maritime_graph(self, monkeypatch):
        """直调 ainvoke_maritime（不经主控 LLM / nonstream_chat）。"""
        seen = []

        async def fake_ainvoke():
            seen.append(True)
            return {"matrix": {"T-1": {"threat_score": 40}}, "gate_passed": True,
                    "priority": "P2", "gate_reason": "心跳", "card": {},
                    "analysis_md": "x", "elapsed": 0.1}

        # _run_maritime_round 函数内 import，mock service 模块属性即生效
        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", fake_ainvoke)
        await act_mod._run_maritime_round(3)
        assert seen == [True]

    async def test_run_round_maritime_error_swallowed(self, monkeypatch):
        """MaritimeError（超时/无数据）不抛——下秒节拍自然重试。"""

        async def boom():
            raise MaritimeTimeoutError("超墙钟")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        await act_mod._run_maritime_round(3)   # 不抛即过

        async def no_data():
            raise MaritimeNoDataError("窗口空")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", no_data)
        await act_mod._run_maritime_round(3)   # 无数据是常态，同样不抛

    async def test_run_round_exception_swallowed(self, monkeypatch):
        async def boom():
            raise RuntimeError("图炸了")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        await act_mod._run_maritime_round(3)   # 全捕 WARN，不抛

    async def test_get_set_auto_agent(self):
        marker = object()
        act_mod.set_auto_agent(marker)
        assert act_mod.get_auto_agent() is marker
        act_mod.set_auto_agent(None)
        assert act_mod.get_auto_agent() is None


# ============ subscriber：坏包 / 入队 / passive 不激活 ============


class TestSubscriber:
    async def test_bad_payload_dropped(self):
        # 非 JSON / 非数组 / 缺字段：全部丢弃不炸
        await sub_mod._handle_message("not-json", activate=True)
        await sub_mod._handle_message('{"a": 1}', activate=True)
        await sub_mod._handle_message('[{"target_id": "T-9"}]', activate=True)  # 缺必填字段
        ids = await track_registry.target_ids()
        assert ids == []

    async def test_good_payload_enqueue_no_activate(self):
        await sub_mod._handle_message(
            f'[{{"target_id":"T-9","lon":121.5,"lat":31.2,"sog":5.0,"cog":90.0,'
            f'"ts":"{_now_iso()}"}}]',
            activate=False,
        )
        assert await track_registry.target_ids() == ["T-9"]

    async def test_activate_called_when_active(self, monkeypatch):
        called = []

        async def fake_maybe_activate(n):
            called.append(n)

        # subscriber 函数内 import 的是 activator 模块属性，monkeypatch 模块级生效
        monkeypatch.setattr(act_mod, "maybe_activate", fake_maybe_activate)
        await sub_mod._handle_message(
            f'[{{"target_id":"T-9","lon":121.5,"lat":31.2,"sog":5.0,"cog":90.0,'
            f'"ts":"{_now_iso()}"}}]',
            activate=True,
        )
        # _handle_message 用 create_task 发射激活（不阻塞收包循环），须让事件循环
        # 跑一拍任务才被调度——直接断言是固有竞态
        for _ in range(3):
            await asyncio.sleep(0)
        assert called == [1]


# ============ subscriber 锁维护：active 续期/降级 / passive 接管 ============


class TestSubscriberLockMaintain:
    """_maintain_worker_lock 四态（mock eval，不触 Redis）。

    背景 bug：active 只在订阅循环建立时判定一次，passive 永不重抢锁
    （1Hz 持续消息下看门狗永不触发）→ Windows 强杀 worker 残留锁后
    新进程永远 passive，研判链死、重启才恢复。
    """

    @staticmethod
    def _mock_eval(monkeypatch, result):
        calls = []

        async def fake_eval(script, numkeys, key, worker_id, ttl):
            calls.append((key, worker_id, ttl))
            return result

        monkeypatch.setattr(sub_mod.str_redis_client, "eval", fake_eval)
        return calls

    async def test_active_kept_when_lock_owned(self, monkeypatch):
        calls = self._mock_eval(monkeypatch, 1)
        assert await sub_mod._maintain_worker_lock(True) is True
        assert len(calls) == 1

    async def test_active_demoted_when_lock_lost(self, monkeypatch):
        """锁易主（eval 返 nil）→ 立即降级 passive（防双 active 双跑）。"""
        self._mock_eval(monkeypatch, None)
        assert await sub_mod._maintain_worker_lock(True) is False

    async def test_passive_promoted_on_acquire(self, monkeypatch):
        """passive 抢到锁 → 升级 active（崩溃接管路径）。"""
        self._mock_eval(monkeypatch, "OK")
        assert await sub_mod._maintain_worker_lock(False) is True

    async def test_passive_kept_when_lock_held_elsewhere(self, monkeypatch):
        self._mock_eval(monkeypatch, None)
        assert await sub_mod._maintain_worker_lock(False) is False

    async def test_redis_error_keeps_state(self, monkeypatch):
        """Redis 异常 → 维持现状（抖动不误降级 active / 不误升级 passive）。"""

        async def boom(*a, **kw):
            raise RuntimeError("redis down")

        monkeypatch.setattr(sub_mod.str_redis_client, "eval", boom)
        assert await sub_mod._maintain_worker_lock(True) is True
        assert await sub_mod._maintain_worker_lock(False) is False
