"""tracks 激活链单测：activator busy-lock 跳拍 / 开关 / agent 未就绪降级 /
摘要构造 / 异常全捕 + subscriber 坏包丢弃 / passive 不激活。
纯内存单测（mock nonstream_chat，不触 MySQL/Redis）。"""
from __future__ import annotations

import asyncio

import pytest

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


# ============ activator：busy-lock / 开关 / 降级 ============


class TestActivator:
    async def test_busy_lock_skips(self, monkeypatch):
        called = []
        monkeypatch.setattr(act_mod, "_run_supervisor_round", called.append)
        # 模拟上一轮未完成：先占锁
        async with act_mod._activate_lock:
            await act_mod.maybe_activate(3)
        assert called == []   # 跳拍，不排队

    async def test_disabled_flag_skips(self, monkeypatch):
        called = []
        monkeypatch.setattr(act_mod, "_run_supervisor_round", called.append)
        monkeypatch.setattr(act_mod.settings, "tracks_auto_activation_enabled", False)
        await act_mod.maybe_activate(3)
        assert called == []

    async def test_run_round_agent_not_ready_no_raise(self):
        # agent 未注入（None）→ WARN 跳过，不抛
        await act_mod._run_supervisor_round(3)

    async def test_run_round_exception_swallowed(self, monkeypatch):
        act_mod.set_auto_agent(object())   # 假 agent：走到 nonstream_chat 才炸

        async def boom(*a, **kw):
            raise RuntimeError("主控 LLM 挂了")

        # nonstream_chat 是函数内 import，mock 模块属性即生效
        import app.chat.service as chat_svc
        monkeypatch.setattr(chat_svc, "nonstream_chat", boom)
        await act_mod._run_supervisor_round(3)   # 全捕 WARN，不抛

    async def test_snapshot_summary_lines(self):
        await track_registry.append_batch(_pts("T-17", 2))
        s = await act_mod._snapshot_summary(2)
        assert s.startswith("[态势事件 ")
        assert "T-17" in s and "route_to_maritime" in s
        assert "本轮增量 2" in s

    async def test_snapshot_summary_empty_window(self):
        assert await act_mod._snapshot_summary(1) is None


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
