"""tracks 激活链单测：activator 定时器四道闸（开关 / worker 锁 / 近端推送
活跃闸 / busy-lock 跳拍）/ 直调研判图 / MaritimeError 分类处理 / 异常全捕 +
subscriber 坏包丢弃（不污染推送时间戳）/ 锁维护四态（active 续期降级、
passive 接管、Redis 异常维持现状）。
纯内存单测（mock ainvoke_maritime，不触 MySQL/Redis/LLM）。"""
from __future__ import annotations

import asyncio
import contextlib

import pytest

from app.agent.subagent.maritime import service as maritime_svc
from app.agent.subagent.maritime.exceptions import (
    MaritimeNoDataError,
    MaritimeTimeoutError,
)
from app.agent.tracks import activator as act_mod
from app.agent.tracks import subscriber as sub_mod
from app.agent.tracks.schemas import UpstreamTargetIncrement
from app.agent.tracks.window import track_registry

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
async def _clean_registry():
    await track_registry.clear()
    act_mod.set_auto_agent(None)
    act_mod._last_push_ts = 0.0
    yield
    await track_registry.clear()
    act_mod.set_auto_agent(None)
    act_mod._last_push_ts = 0.0


def _pts(tid="T-9", n=1):
    """当前时刻增量点——测试 ts 必须相对当前时间，写死历史日期跨天后会被
    TTL 窗口当过期点清掉（append_batch 返回 0 → 断言全崩，踩过的坑）。"""
    import time as _time

    return [
        UpstreamTargetIncrement(
            target_id=tid,
            timestamp=int(_time.time()),
            name="测试目标",
            type="fishing",
            iff="unknown",
            rcs=0.8,
            position={"x": 1.0, "y": 2.0, "lon": 121.63, "lat": 31.21, "alt": 0.0},
            motion={"speed": 5.14, "heading": 90.0},
            domain="vessel",
        )
        for _ in range(n)
    ]


async def _run_timer_briefly(monkeypatch, *, rounds, enabled=True,
                             maintain_result=True, hold_lock=False,
                             fresh_push=True):
    """起一个快节拍定时器跑 ~0.2s 后取消，回收 CancelledError。

    rounds：本拍 _run_maritime_round 替身（记录调用）；
    hold_lock=True 时预占 _activate_lock 模拟上一轮未完成；
    fresh_push=True 时先 mark_push_received 模拟近端刚收包（闸③开），
    False 时显式清零 ts 模拟剧本停推（闸③关）。
    """
    async def fake_round():
        rounds.append(True)

    async def fake_acquire():
        return True

    async def fake_maintain(active):
        return maintain_result

    async def fake_release():
        pass

    monkeypatch.setattr(act_mod, "_run_maritime_round", fake_round)
    monkeypatch.setattr(act_mod, "_acquire_worker_lock", fake_acquire)
    monkeypatch.setattr(act_mod, "_maintain_worker_lock", fake_maintain)
    monkeypatch.setattr(act_mod, "_release_worker_lock", fake_release)
    monkeypatch.setattr(act_mod.settings, "tracks_maritime_interval_sec", 0.05)
    monkeypatch.setattr(act_mod.settings, "tracks_auto_activation_enabled", enabled)
    # fresh 窗口取宽（10s）确保 0.2s 测试窗内一次 mark 后闸③持续开
    monkeypatch.setattr(act_mod.settings, "tracks_push_fresh_sec", 10.0)
    if fresh_push:
        act_mod.mark_push_received()
    else:
        act_mod._last_push_ts = 0.0

    ctx = act_mod._activate_lock if hold_lock else contextlib.nullcontext()
    async with ctx:
        task = asyncio.create_task(act_mod.run_maritime_timer())
        await asyncio.sleep(0.2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    # 确保占锁场景下锁被释放，不污染后续用例
    if hold_lock and act_mod._activate_lock.locked():
        act_mod._activate_lock.release()


# ============ activator：定时器四道闸 / 直调研判图 ============


class TestActivatorTimer:
    async def test_timer_round_runs(self, monkeypatch):
        """完整节拍：开关开 + 锁持有 + 近端刚收包 → 跑研判（多拍多次）。"""
        rounds: list[bool] = []
        await _run_timer_briefly(monkeypatch, rounds=rounds)
        assert len(rounds) >= 2   # 0.2s / 0.05s 节拍至少两拍

    async def test_timer_disabled_flag_skips(self, monkeypatch):
        """闸①总开关关闭 → 只入队不研判。"""
        rounds: list[bool] = []
        await _run_timer_briefly(monkeypatch, rounds=rounds, enabled=False)
        assert rounds == []

    async def test_timer_passive_skips(self, monkeypatch):
        """闸②worker 锁易主 → passive 跳过（多 worker 防双跑）。"""
        rounds: list[bool] = []
        await _run_timer_briefly(monkeypatch, rounds=rounds, maintain_result=False)
        assert rounds == []

    async def test_timer_stale_push_skips(self, monkeypatch):
        """闸③近端推送不活跃（ts=0 / 停推超窗）→ 跳过
        （剧本停推即静默，不空跑智能体 LLM；窗口内有无陈旧数据无关）。"""
        rounds: list[bool] = []
        # 窗口里塞陈旧数据仍须跳过——证明闸判的是「近端收包」而非「窗口非空」
        await track_registry.append_batch(_pts())
        await _run_timer_briefly(monkeypatch, rounds=rounds, fresh_push=False)
        assert rounds == []

    async def test_timer_busy_lock_skips(self, monkeypatch):
        """闸④busy-lock 占用 → 跳拍 drop-stale（不排队不重入）。"""
        rounds: list[bool] = []
        await _run_timer_briefly(monkeypatch, rounds=rounds, hold_lock=True)
        assert rounds == []


class TestActivatorRound:
    async def test_run_round_invokes_maritime_graph(self, monkeypatch):
        """直调 ainvoke_maritime（不经主控 LLM / nonstream_chat）。"""
        seen = []

        async def fake_ainvoke():
            seen.append(True)
            return {"matrix": {"T-1": {"threat_index": 0.4}},
                    "priority": "P2", "card": {},
                    "analysis_md": "x", "elapsed": 0.1}

        # _run_maritime_round 函数内 import，mock service 模块属性即生效
        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", fake_ainvoke)
        await act_mod._run_maritime_round()
        assert seen == [True]

    async def test_run_round_maritime_error_swallowed(self, monkeypatch):
        """MaritimeError（超时/无数据）不抛——下一拍自然重试。"""

        async def boom():
            raise MaritimeTimeoutError("超墙钟")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        await act_mod._run_maritime_round()   # 不抛即过

        async def no_data():
            raise MaritimeNoDataError("窗口空")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", no_data)
        await act_mod._run_maritime_round()   # 无数据是常态，同样不抛

    async def test_run_round_exception_swallowed(self, monkeypatch):
        async def boom():
            raise RuntimeError("图炸了")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        await act_mod._run_maritime_round()   # 全捕 WARN，不抛

    async def test_get_set_auto_agent(self):
        marker = object()
        act_mod.set_auto_agent(marker)
        assert act_mod.get_auto_agent() is marker
        act_mod.set_auto_agent(None)
        assert act_mod.get_auto_agent() is None


# ============ subscriber：坏包 / 入队（纯入队，零研判职责） ============


class TestSubscriber:
    async def test_bad_payload_dropped(self):
        # 非 JSON / 旧数组格式 / 缺必填字段：全部丢弃不炸，也不刷新推送时间戳（坏包不污染闸③）
        act_mod._last_push_ts = 0.0
        await sub_mod._handle_message("not-json")
        await sub_mod._handle_message('{"a": 1}')  # 缺 batch_timestamp/targets
        await sub_mod._handle_message('[{"target_id": "T-9"}]')  # 旧数组包格式已废
        await sub_mod._handle_message(
            '{"batch_timestamp": 1, "targets": [{"target_id": "T-9"}]}',  # 目标缺必填字段
        )
        ids = await track_registry.target_ids()
        assert ids == []
        assert act_mod._last_push_ts == 0.0

    async def test_good_payload_enqueue(self):
        import time as _time

        await sub_mod._handle_message(
            f'{{"batch_timestamp":{int(_time.time())},'
            f'"targets":[{{"target_id":"T-9","timestamp":{int(_time.time())},'
            f'"name":"渔船","type":"fishing","iff":"unknown","rcs":0.8,'
            f'"position":{{"x":1.0,"y":2.0,"lon":121.63,"lat":31.21,"alt":0.0}},'
            f'"motion":{{"speed":5.14,"heading":90.0}},"domain":"vessel"}}]}}',
        )
        assert await track_registry.target_ids() == ["T-9"]
        # 入队成功 → 刷新近端推送时间戳（activator 闸③依据）
        assert act_mod._last_push_ts > 0.0

    @staticmethod
    def _payload(entries: list[tuple[str, str]]) -> str:
        """构造一批 (target_id, iff) 增量点的合法 JSON 包（ts 取当前时刻，
        写死历史时间跨天会被 TTL 窗口清掉——踩过的坑）。"""
        import json as _json
        import time as _time

        now = int(_time.time())
        targets = [
            UpstreamTargetIncrement(
                target_id=tid, timestamp=now, name="测试目标", type="fishing",
                iff=iff, rcs=0.8,
                position={"x": 1.0, "y": 2.0, "lon": 121.63, "lat": 31.21, "alt": 0.0},
                motion={"speed": 5.14, "heading": 90.0}, domain="vessel",
            ).model_dump()
            for tid, iff in entries
        ]
        return _json.dumps({"batch_timestamp": now, "targets": targets})

    async def test_friendly_targets_filtered(self):
        # 友方目标入窗前整点丢弃：混合批只留非 friendly，窗口不残留友方点
        await sub_mod._handle_message(
            self._payload([("T-1", "friendly"), ("T-2", "hostile"), ("T-3", "unknown")])
        )
        assert await track_registry.target_ids() == ["T-2", "T-3"]

    async def test_friendly_only_batch_skips_enqueue_but_refreshes_activity(self):
        # 纯友方批：不入窗（append_batch 空列表安全），但活跃闸照刷——
        # producer 活着就是闸③依据，过滤不改变近端活跃语义
        await sub_mod._handle_message(self._payload([("T-1", "friendly")]))
        assert await track_registry.target_ids() == []
        assert act_mod._last_push_ts > 0.0

    async def test_watchdog_ping_distinguishes_connection_health(self):
        # 看门狗探活：ping 正常 → 连接健康（上游停推不空转重建）；ping 异常 → 真坏
        class _OkPubSub:
            async def ping(self):
                return True

        class _BadPubSub:
            async def ping(self):
                raise ConnectionError("broken")

        assert await sub_mod._connection_alive(_OkPubSub()) is True
        assert await sub_mod._connection_alive(_BadPubSub()) is False


# ============ worker 锁维护（activator）：active 续期/降级 / passive 接管 ============


class TestWorkerLockMaintain:
    """_maintain_worker_lock 四态（mock eval，不触 Redis）。

    背景 bug：active 只在启动时判定一次，passive 永不重抢锁 →
    Windows 强杀 worker 残留锁后新进程永远 passive，研判链死、重启才恢复。
    """

    @staticmethod
    def _mock_eval(monkeypatch, result):
        calls = []

        async def fake_eval(script, numkeys, key, worker_id, ttl):
            calls.append((key, worker_id, ttl))
            return result

        monkeypatch.setattr(act_mod.str_redis_client, "eval", fake_eval)
        return calls

    async def test_active_kept_when_lock_owned(self, monkeypatch):
        calls = self._mock_eval(monkeypatch, 1)
        assert await act_mod._maintain_worker_lock(True) is True
        assert len(calls) == 1

    async def test_active_demoted_when_lock_lost(self, monkeypatch):
        """锁易主（eval 返 nil）→ 立即降级 passive（防双 active 双跑）。"""
        self._mock_eval(monkeypatch, None)
        assert await act_mod._maintain_worker_lock(True) is False

    async def test_passive_promoted_on_acquire(self, monkeypatch):
        """passive 抢到锁 → 升级 active（崩溃接管路径）。"""
        self._mock_eval(monkeypatch, "OK")
        assert await act_mod._maintain_worker_lock(False) is True

    async def test_passive_kept_when_lock_held_elsewhere(self, monkeypatch):
        self._mock_eval(monkeypatch, None)
        assert await act_mod._maintain_worker_lock(False) is False

    async def test_redis_error_keeps_state(self, monkeypatch):
        """Redis 异常 → 维持现状（抖动不误降级 active / 不误升级 passive）。"""

        async def boom(*a, **kw):
            raise RuntimeError("redis down")

        monkeypatch.setattr(act_mod.str_redis_client, "eval", boom)
        assert await act_mod._maintain_worker_lock(True) is True
        assert await act_mod._maintain_worker_lock(False) is False
