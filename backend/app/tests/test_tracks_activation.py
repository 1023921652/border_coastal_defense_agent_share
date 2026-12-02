"""tracks 激活链单测：activator 定时器四道闸（开关 / worker 锁 / 近端推送
活跃闸 / busy-lock 跳拍）/ 主控激活（变体 ainvoke 契约 + 激活开工
supervisor_activation_start / 收尾 supervisor_activation 双 span + 滑窗
裁剪）/ 研判轮工具（run_maritime_round 三态文案，mock service）/
subscriber 坏包丢弃（不污染推送时间戳）/ 锁维护四态（active 续期降级、
passive 接管、Redis 异常维持现状）。
纯内存单测（mock ainvoke_maritime / fake agent，不触 MySQL/Redis/LLM）。"""
from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.main import SCHEDULED_AGENT_SYSTEM_PROMPT
from app.agent.subagent.maritime import service as maritime_svc
from app.agent.subagent.maritime.exceptions import (
    MaritimeNoDataError,
    MaritimeTimeoutError,
)
from app.agent.tool.maritime_round import run_maritime_round
from app.agent.tracks import activator as act_mod
from app.agent.tracks import subscriber as sub_mod
from app.agent.tracks.schemas import UpstreamTargetIncrement
from app.agent.tracks.window import track_registry
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset


class FakeSupervisorAgent:
    """调度变体替身：记录 ainvoke 输入，可选抛异常 / 携带 state 消息。"""

    def __init__(self, *, state_messages=None):
        self.state_messages = state_messages or []
        self.config_seen = None
        self.messages_seen = None
        self.updates: list[tuple[dict, dict, str]] = []

    async def ainvoke(self, messages, config):
        self.config_seen = config
        self.messages_seen = messages
        # 对齐真实链路时序：决策轮（带 tool_calls）→ 工具返回（研判 md）→
        # 压制输出的空 AIMessage
        return {"messages": [
            AIMessage(content="", tool_calls=[{
                "name": "run_maritime_round", "args": {},
                "id": "call_round", "type": "tool_call",
            }]),
            ToolMessage(
                content="✅ 本轮海防研判完成：目标 2 个，全域威胁等级「严重」，态势卡已推送（1.2s）。研判结论：\n\n**T-17 越核心禁区**",
                tool_call_id="call_round",
            ),
            AIMessage(content=""),
        ]}

    async def aget_state(self, config):
        return SimpleNamespace(values={"messages": self.state_messages})

    async def aupdate_state(self, config, values, as_node):
        self.updates.append((config, values, as_node))

    def get_graph(self, xray=False):
        return SimpleNamespace(nodes={"__start__": None, "model": None})


@pytest.fixture(autouse=True)
async def _clean_registry():
    await track_registry.clear()
    act_mod.set_scheduled_agent(None)
    act_mod._last_push_ts = 0.0
    yield
    await track_registry.clear()
    act_mod.set_scheduled_agent(None)
    act_mod._last_push_ts = 0.0


def _pts(tid="T-9", n=1):
    """当前时刻增量点——测试 ts 必须相对当前时间，写死历史日期跨天后会被
    TTL 窗口当过期点清掉（append_batch 返回 0 → 断言全崩，踩过的坑）。"""
    import time as _time

    return [
        UpstreamTargetIncrement(
            uuid=tid,
            t=int(_time.time()),
            type="boat",
            iff="unknown",
            rcs=0.8,
            longitude=121.63,
            latitude=31.21,
            altitude=0.0,
            speed=5.14,
            domain="surface",
        )
        for _ in range(n)
    ]


async def _run_timer_briefly(monkeypatch, *, rounds, enabled=True,
                             maintain_result=True, hold_lock=False,
                             fresh_push=True):
    """起一个快节拍定时器跑 ~0.2s 后取消，回收 CancelledError。

    rounds：本拍 _activate_supervisor 替身（记录调用）；
    hold_lock=True 时预占 _activate_lock 模拟上一拍激活未完成；
    fresh_push=True 时先 mark_push_received 模拟近端刚收包（闸③开），
    False 时显式清零 ts 模拟剧本停推（闸③关）。
    """
    async def fake_activate():
        rounds.append(True)

    async def fake_acquire():
        return True

    async def fake_maintain(active):
        return maintain_result

    async def fake_release():
        pass

    monkeypatch.setattr(act_mod, "_activate_supervisor", fake_activate)
    monkeypatch.setattr(act_mod, "_acquire_worker_lock", fake_acquire)
    monkeypatch.setattr(act_mod, "_maintain_worker_lock", fake_maintain)
    monkeypatch.setattr(act_mod, "_release_worker_lock", fake_release)
    monkeypatch.setattr(act_mod.settings, "tracks_supervisor_activation_interval_sec", 0.05)
    monkeypatch.setattr(act_mod.settings, "tracks_auto_activation_enabled", enabled)
    # fresh 窗口取宽（10s）确保 0.2s 测试窗内一次 mark 后闸③持续开
    monkeypatch.setattr(act_mod.settings, "tracks_push_fresh_sec", 10.0)
    if fresh_push:
        act_mod.mark_push_received()
    else:
        act_mod._last_push_ts = 0.0

    ctx = act_mod._activate_lock if hold_lock else contextlib.nullcontext()
    async with ctx:
        task = asyncio.create_task(act_mod.run_supervisor_timer())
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


class TestMaritimeRoundTool:
    """run_maritime_round @tool：主控调度变体的定时研判入口（@tool 永不抛）。"""

    async def test_success_message(self, monkeypatch):
        md = "**T-17 越核心禁区高速突防**\n\n【全局态势】两目标持续抵近。"
        async def fake_ainvoke():
            return {"matrix": {"T-17": {"threatIndex": 0.8},
                               "T-21": {"threatIndex": 0.6}},
                    "card": {"synthesis": {"globalLevelLabel": "严重"}},
                    "analysis_md": md, "elapsed": 0.1}

        # 工具函数体内延迟 import，mock service 模块属性即生效
        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", fake_ainvoke)
        text = await run_maritime_round.ainvoke({})
        assert "2 个" in text and "严重" in text
        assert "态势卡已推送" in text and "无需输出任何总结" in text
        # 结论 md 随工具返回（ToolMessage 落变体历史，替代旧 bridge 回写）
        assert md in text

    async def test_empty_md_falls_back_to_summary(self, monkeypatch):
        """analysis_md 空（防御分支）→ 回退短摘要，不含 md 框架。"""
        async def fake_ainvoke():
            return {"matrix": {"T-17": {}}, "card": {"synthesis": {}},
                    "analysis_md": "", "elapsed": 0.1}

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", fake_ainvoke)
        text = await run_maritime_round.ainvoke({})
        assert "态势卡已推送" in text and "无需输出任何总结" in text
        assert "研判结论" not in text

    async def test_no_data_message(self, monkeypatch):
        async def no_data():
            raise MaritimeNoDataError("窗口空")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", no_data)
        text = await run_maritime_round.ainvoke({})
        assert "无研判数据" in text  # 窗口空是常态

    async def test_maritime_error_swallowed(self, monkeypatch):
        """MaritimeError（超时等）不抛——⚠️ 文案，下一拍自然重试。"""

        async def boom():
            raise MaritimeTimeoutError("超墙钟")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        text = await run_maritime_round.ainvoke({})
        assert text.startswith("⚠️") and "M_TIMEOUT" in text

    async def test_exception_swallowed(self, monkeypatch):
        async def boom():
            raise RuntimeError("图炸了")

        monkeypatch.setattr(maritime_svc, "ainvoke_maritime", boom)
        text = await run_maritime_round.ainvoke({})
        assert text.startswith("⚠️") and "RuntimeError" in text  # 全捕 WARN，不抛


class TestSupervisorActivation:
    """_activate_supervisor：变体 ainvoke 契约 / span / 滑窗 / 异常全捕。"""

    async def test_prompt_and_config(self, monkeypatch):
        """激活指令含节拍 + 工具名压制收尾输出；config 带 thread/三元组/
        空 callbacks（后台 LLM 防 handler 泄漏铁律）。"""
        agent = FakeSupervisorAgent()
        act_mod.set_scheduled_agent(agent)
        await act_mod._activate_supervisor()
        msgs = agent.messages_seen["messages"]  # 输入是 state dict（图输入契约）
        assert len(msgs) == 1 and isinstance(msgs[0], HumanMessage)
        assert "定时研判节拍" in msgs[0].content
        assert "run_maritime_round" in msgs[0].content
        assert "不要输出任何内容" in msgs[0].content
        cfg = agent.config_seen
        assert cfg["configurable"]["thread_id"] == "supervisor-timer"
        assert cfg["configurable"]["tenant_id"] > 0
        assert cfg["configurable"]["user_id"] > 0
        assert cfg["callbacks"] == []

    async def test_none_agent_skips(self):
        """调度变体未装配（构建失败注入 None）→ 本拍跳过，不抛无 span
        （激活开工与收尾两类 span 均无）。"""
        recorder.reset_for_test()
        try:
            await act_mod._activate_supervisor()
            assert not [s for s in recorder._BUFFER
                        if s["interface"] == "supervisor_activation"]
            assert not [s for s in recorder._BUFFER
                        if s["interface"] == "supervisor_activation_start"]
        finally:
            recorder.reset_for_test()

    async def test_success_records_span(self, monkeypatch):
        agent = FakeSupervisorAgent()
        act_mod.set_scheduled_agent(agent)
        recorder.reset_for_test()
        try:
            await act_mod._activate_supervisor()
            buffer = list(recorder._BUFFER)
        finally:
            recorder.reset_for_test()
        starts = [s for s in buffer
                  if s["interface"] == "supervisor_activation_start"]
        spans = [s for s in buffer if s["interface"] == "supervisor_activation"]
        assert len(starts) == 1 and len(spans) == 1
        # 激活开工叙事 span（LLM 调用前落库，轮首锚点=请求期即切新轮）：
        # 同 trace、buffer 序在收尾 span 之前、瞬时动作 duration 0
        start = starts[0]
        span = spans[0]
        assert start["ok"] is True and start["duration_ms"] == 0.0
        assert start["name"] == "激活主控调度智能体"
        assert start["agent"] == "supervisor" and start["stage_no"] == 1
        assert start["trace_id"] == span["trace_id"]
        assert start["attributes"] == {
            "trigger": "timer", "thread_id": "supervisor-timer",
        }
        assert start["output_summary"] == "调度变体 LLM 决策中"
        assert "定时研判节拍" in start["input_summary"]
        assert buffer.index(start) < buffer.index(span)
        assert span["ok"] is True
        assert span["name"] == "周期性激活主控调度智能体"
        assert span["agent"] == "supervisor" and span["stage_no"] == 1
        # 对话面 flat 五消息键 + 元属性（详情 JSON 顶层键，「其他字段不显示」）
        flat = span["flat"]
        assert flat["SystemMessage"] == SCHEDULED_AGENT_SYSTEM_PROMPT  # 调度变体专用系统提示原文
        assert "定时研判节拍" in flat["HumanMessage"]
        assert "run_maritime_round" in flat["HumanMessage"]
        assert flat["AIMessageToolCall"] == {  # 决策轮发起的工具调用
            "name": "run_maritime_round", "args": {},
        }
        assert "本轮海防研判完成" in flat["ToolMessage"]
        assert flat["AIMessage"] is None  # 收尾被激活指令压制（空 AIMessage）
        assert flat["trigger"] == "timer"
        assert flat["thread_id"] == "supervisor-timer"
        # 键序锁：构造序即对话时序显示序（MySQL JSON 列会重排，读侧
        # aspan_detail 按 _DETAIL_KEY_ORDER 恢复——此处锁写侧源头序）
        assert list(flat.keys()) == [
            "SystemMessage", "HumanMessage", "AIMessageToolCall",
            "ToolMessage", "AIMessage", "trigger", "thread_id",
        ]
        # 旧嵌套结构不再存在
        assert span["request"] is None and span["response"] is None
        assert span["attributes"] is None
        # output_summary（列表 tooltip 用）回退链：AI 空 → 取工具返回的结论
        assert span["output_summary"] == flat["ToolMessage"]
        assert span["output_summary"].startswith("✅ 本轮海防研判完成")
        assert span["error_text"] is None
        assert "定时研判节拍" in span["input_summary"]

    async def test_variant_reply_preferred(self):
        """变体收尾轮有实际输出时：variant_reply 有值且 output_summary 取 AI
        文本（回退链 AI 优先）。"""
        class ReplyAgent(FakeSupervisorAgent):
            async def ainvoke(self, messages, config):
                self.config_seen = config
                self.messages_seen = messages
                return {"messages": [
                    AIMessage(content="", tool_calls=[{
                        "name": "run_maritime_round", "args": {},
                        "id": "c1", "type": "tool_call",
                    }]),
                    ToolMessage(content="研判结论 md", tool_call_id="c1"),
                    AIMessage(content="收尾轮输出"),
                ]}

        act_mod.set_scheduled_agent(ReplyAgent())
        recorder.reset_for_test()
        try:
            await act_mod._activate_supervisor()
            spans = [s for s in recorder._BUFFER
                     if s["interface"] == "supervisor_activation"]
        finally:
            recorder.reset_for_test()
        span = spans[0]
        assert span["flat"]["AIMessage"] == "收尾轮输出"
        assert span["flat"]["ToolMessage"] == "研判结论 md"
        assert span["output_summary"] == "收尾轮输出"

    async def test_ainvoke_failure_records_error_span(self, monkeypatch):
        class BoomAgent(FakeSupervisorAgent):
            async def ainvoke(self, messages, config):
                raise RuntimeError("变体炸了")

        act_mod.set_scheduled_agent(BoomAgent())
        recorder.reset_for_test()
        try:
            await act_mod._activate_supervisor()  # 不抛即过
            buffer = list(recorder._BUFFER)
        finally:
            recorder.reset_for_test()
        # start span 在 ainvoke 前已落（激活动作真实发生，锚点已切新轮、
        # W1 Ⅰ hold 可见），LLM 失败由收尾 span ok=False 承载
        starts = [s for s in buffer
                  if s["interface"] == "supervisor_activation_start"]
        assert len(starts) == 1 and starts[0]["ok"] is True
        spans = [s for s in buffer if s["interface"] == "supervisor_activation"]
        assert spans and spans[-1]["ok"] is False
        assert spans[-1]["stage_no"] == 1
        # 失败详情：error 带异常类名+消息；对话面无输出两键 None
        assert spans[-1]["error_text"] is not None
        assert spans[-1]["error_text"].startswith("RuntimeError")
        flat = spans[-1]["flat"]
        assert flat["ToolMessage"] is None and flat["AIMessage"] is None
        assert flat["AIMessageToolCall"] is None  # 未走到决策轮即炸
        # 系统提示与激活指令仍在（失败也可审计当时发了什么）
        assert flat["SystemMessage"] == SCHEDULED_AGENT_SYSTEM_PROMPT
        assert "定时研判节拍" in flat["HumanMessage"]

    async def test_memory_pruned_after_activation(self):
        """激活成功后 supervisor-timer 滑窗：80 条 → 删 20 条（10 轮对话对）。"""
        msgs = []
        for i in range(40):
            msgs.extend((HumanMessage(content=f"q{i}", id=f"h{i}"),
                         AIMessage(content=f"a{i}", id=f"ai{i}")))
        agent = FakeSupervisorAgent(state_messages=msgs)
        act_mod.set_scheduled_agent(agent)
        await act_mod._activate_supervisor()
        assert len(agent.updates) == 1
        _, values, as_node = agent.updates[0]
        removes = values["messages"]
        assert len(removes) == 20  # 80 - tracks_supervisor_memory_max_messages(60)
        assert removes[0].id == "h0"
        assert as_node == "model"

    async def test_memory_under_limit_not_pruned(self):
        msgs = []
        for i in range(10):
            msgs.extend((HumanMessage(content=f"q{i}", id=f"h{i}"),
                         AIMessage(content=f"a{i}", id=f"ai{i}")))
        agent = FakeSupervisorAgent(state_messages=msgs)
        act_mod.set_scheduled_agent(agent)
        await act_mod._activate_supervisor()
        assert agent.updates == []

    async def test_prune_failure_swallowed(self):
        class PruneBoomAgent(FakeSupervisorAgent):
            async def aget_state(self, config):
                raise RuntimeError("redis 挂了")

        act_mod.set_scheduled_agent(PruneBoomAgent())
        await act_mod._activate_supervisor()  # 裁剪失败仅 WARN，不抛

    async def test_get_set_agents(self):
        sched = object()
        act_mod.set_scheduled_agent(sched)
        assert act_mod.get_scheduled_agent() is sched
        act_mod.set_scheduled_agent(None)
        assert act_mod.get_scheduled_agent() is None


# ============ subscriber：坏包 / 入队（纯入队，零研判职责） ============


class TestSubscriber:
    async def test_bad_payload_dropped(self):
        # 非 JSON / 旧数组格式 / 缺必填字段：全部丢弃不炸，也不刷新推送时间戳（坏包不污染闸③）
        act_mod._last_push_ts = 0.0
        await sub_mod._handle_message("not-json")
        await sub_mod._handle_message('{"a": 1}')  # 缺 batchTimestamp/targets
        await sub_mod._handle_message('[{"uuid": "T-9"}]')  # 旧数组包格式已废
        await sub_mod._handle_message(
            '{"batchTimestamp": 1, "targets": [{"uuid": "T-9"}]}',  # 目标缺必填字段
        )
        ids = await track_registry.target_ids()
        assert ids == []
        assert act_mod._last_push_ts == 0.0

    async def test_good_payload_enqueue(self):
        import time as _time

        now = int(_time.time())
        await sub_mod._handle_message(
            f'{{"batchTimestamp":{now},'
            f'"targets":[{{"t":{now},"uuid":"T-9","type":"boat","iff":"unknown","rcs":0.8,'
            f'"longitude":121.63,"latitude":31.21,"altitude":0.0,"speed":5.14,'
            f'"domain":"surface"}}]}}',
        )
        assert await track_registry.target_ids() == ["T-9"]
        # 入队成功 → 刷新近端推送时间戳（activator 闸③依据）
        assert act_mod._last_push_ts > 0.0

    @staticmethod
    def _payload(entries: list[tuple[str, str]]) -> str:
        """构造一批 (uuid, iff) 增量点的合法 JSON 包（ts 取当前时刻，
        写死历史时间跨天会被 TTL 窗口清掉——踩过的坑）。"""
        import json as _json
        import time as _time

        now = int(_time.time())
        targets = [
            UpstreamTargetIncrement(
                uuid=tid, t=now, type="boat",
                iff=iff, rcs=0.8,
                longitude=121.63, latitude=31.21, altitude=0.0, speed=5.14,
                domain="surface",
            ).model_dump()
            for tid, iff in entries
        ]
        return _json.dumps({"batchTimestamp": now, "targets": targets})

    async def test_friendly_targets_enqueued(self):
        # 友方目标全量入窗（态势显示需要：队列/海图尾迹出友方）——
        # 「友方不参与研判」的过滤在研判入口统一做（research_targets_from_snap）
        await sub_mod._handle_message(
            self._payload([("T-1", "friendly"), ("T-2", "hostile"), ("T-3", "unknown")])
        )
        assert await track_registry.target_ids() == ["T-1", "T-2", "T-3"]

    async def test_friendly_only_batch_enqueued_and_refreshes_activity(self):
        # 纯友方批：照常入窗，活跃闸照刷——producer 活着就是闸③依据
        await sub_mod._handle_message(self._payload([("T-1", "friendly")]))
        assert await track_registry.target_ids() == ["T-1"]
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
