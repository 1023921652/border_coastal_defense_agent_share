"""VoiceSession 状态机测试（替身流，不连 dashscope）。

monkeypatch session 模块内的 AsrStream / TtsStream / stream_chat / get_llm_no_thinking，
FakeAsrStream 暴露 emit_partial / emit_final 测试钩子直接驱动 ASR 事件路径。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.agent.voice import session as session_mod
from app.agent.voice.session import (
    _TTS_PLAYBACK_TAIL_SEC,
    LISTENING,
    SPEAKING,
    THINKING,
    VoiceSession,
)
from app.auth.deps import AuthContext
from app.core.config import settings


def _ctx() -> AuthContext:
    return AuthContext(
        user_id=1, tenant_id=1, roles=["owner"], scopes=["*"],
        jti="test-jti", exp=int(time.time()) + 3600,
    )


class FakeAsrStream:
    """替身 ASR：emit_* 钩子模拟 SDK 事件到达。"""

    def __init__(self, *, on_partial, on_final, on_error=None):
        self._on_partial = on_partial
        self._on_final = on_final
        self._on_error = on_error
        self.sent: list[bytes] = []
        self.cancelled = False

    async def start(self):
        pass

    async def send(self, pcm):
        self.sent.append(pcm)

    async def stop(self):
        pass

    async def cancel(self):
        self.cancelled = True

    async def emit_partial(self, text):
        await self._on_partial(text)

    async def emit_final(self, text):
        await self._on_final(text)

    async def emit_error(self, exc):
        await self._on_error(exc)


class FakeTtsStream:
    """替身 TTS：记录喂句；finish 触发 on_end；不产真实音频。"""

    instances: list["FakeTtsStream"] = []

    def __init__(self, *, on_audio, on_end=None, on_error=None):
        self._on_audio = on_audio
        self._on_end = on_end
        self._on_error = on_error
        self.fed: list[str] = []
        self.finished = False
        self.cancelled = False
        FakeTtsStream.instances.append(self)

    async def start(self):
        pass

    async def feed_text(self, text):
        self.fed.append(text)

    async def finish(self):
        self.finished = True
        if self._on_end is not None:
            await self._on_end()

    async def cancel(self):
        self.finished = True
        self.cancelled = True

    async def emit_audio(self, pcm: bytes):
        """模拟 cancel 后 SDK consumer 竞态残留的迟到 on_audio。"""
        await self._on_audio(pcm)


def _sse(tok: str) -> str:
    body = {"choices": [{"index": 0, "delta": {"content": tok}, "finish_reason": None}]}
    return f"data: {json.dumps(body)}\n\n"


class _Gated:
    """受控 agent 流：吐完首句后挂起，直到 gate set（barge-in 场景用）。"""

    def __init__(self):
        self.gate = asyncio.Event()

    async def stream(self, agent, llm, req, thread_id, ctx):
        yield _sse("你好。")
        await self.gate.wait()
        yield _sse("不该到达的内容。")
        yield "data: [DONE]\n\n"


@pytest.fixture()
def sent() -> list[dict]:
    return []


@pytest.fixture()
def make_session(monkeypatch, sent):
    """构造接好替身的 VoiceSession；返回 (session, gated) 工厂。"""

    async def _send(msg: dict):
        sent.append(msg)

    def _factory(stream_impl=None):
        FakeTtsStream.instances.clear()
        gated = _Gated()

        async def default_stream(agent, llm, req, thread_id, ctx):
            # token 间隔模拟真实 LLM 节奏：给轮询协程观察中间态的窗口
            # （无间隔时 turn 单调度片跑完，SPEAKING 瞬态不可观察）
            for tok in ("你好。", "今天", "天气", "不错。"):
                yield _sse(tok)
                await asyncio.sleep(0.02)
            yield "data: [DONE]\n\n"

        monkeypatch.setattr(session_mod, "AsrStream", FakeAsrStream)
        monkeypatch.setattr(session_mod, "TtsStream", FakeTtsStream)
        monkeypatch.setattr(
            session_mod, "stream_chat", stream_impl or default_stream
        )
        monkeypatch.setattr(session_mod, "get_llm_no_thinking", lambda: None)
        # 固定判定参数：默认值会随版本调整（且可能被 .env 覆盖），测试需确定值
        monkeypatch.setattr(settings, "voice_barge_in_min_chars", 2)
        monkeypatch.setattr(settings, "voice_echo_guard_enabled", True)
        monkeypatch.setattr(settings, "voice_echo_min_chars", 2)
        s = VoiceSession(ctx=_ctx(), agent=object(), send=_send)
        return s, gated

    return _factory


async def _wait_for(pred, timeout=2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


def _types(sent):
    return [m["type"] for m in sent]


class TestStateMachine:
    async def test_full_turn_lifecycle(self, make_session, sent):
        s, _ = make_session()
        await s.start()
        assert s.state == LISTENING
        assert {"type": "state", "state": "listening"} in sent

        await s._asr.emit_final("今天天气怎么样")
        # THINKING → 首句喂 TTS 即 SPEAKING → agent_done + tts finish → LISTENING
        assert await _wait_for(lambda: s.state == SPEAKING)
        assert await _wait_for(lambda: s.state == LISTENING)

        types = _types(sent)
        assert "asr-final" in types
        assert "thinking" in [m.get("state") for m in sent if m["type"] == "state"]
        assert "speaking" in [m.get("state") for m in sent if m["type"] == "state"]
        assert "agent-chunk" in types
        assert "agent-done" in types
        assert "tts-end" in types
        # TTS 收到切句（你好。 + 尾句合并）
        tts = FakeTtsStream.instances[0]
        assert any("你好" in f for f in tts.fed)

    async def test_thinking_feeds_asr(self, make_session, sent):
        gated = _Gated()

        # 首句前挂起：agent 思考中（无任何输出），state 停在 THINKING
        async def slow_stream(agent, llm, req, thread_id, ctx):
            await gated.gate.wait()
            yield _sse("首句。")
            yield "data: [DONE]\n\n"

        s, g = make_session(slow_stream)
        await s.start()
        await s._asr.emit_final("问点啥")
        assert await _wait_for(lambda: s.state == THINKING)
        # THINKING 态也喂 ASR（思考中可打断改口；丢弃会导致「说了话没反应」）
        await s.handle_audio(b"\x00" * 3200)
        assert s._asr.sent == [b"\x00" * 3200]
        g.gate.set()
        await s.close()

    async def test_speaking_still_feeds_asr(self, make_session, sent):
        """SPEAKING 态音频继续喂 ASR（barge-in 判定源，连续对话关键）。"""
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("问点啥")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s.handle_audio(b"\x01" * 3200)
        assert s._asr.sent == [b"\x01" * 3200]
        await s.close()


class TestBargeIn:
    async def test_partial_above_threshold_interrupts(self, make_session, sent):
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield _sse("后续内容。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)

        await s._asr.emit_partial("别说了好吗")  # 5 汉字 ≥ 阈值 2
        assert await _wait_for(lambda: s.state == LISTENING)

        types = _types(sent)
        assert "interrupted" in types
        # 状态广播带 barge-in 原因
        states = [m for m in sent if m["type"] == "state"]
        assert any(m.get("state") == "listening" and m.get("reason") == "barge-in" for m in states)
        # agent task 已被取消：gate 打开后也不应再有后续 agent-chunk
        g.gate.set()
        await asyncio.sleep(0.1)
        assert "不该到达" not in json.dumps(sent, ensure_ascii=False)
        # TTS 被 cancel
        assert FakeTtsStream.instances[0].cancelled
        await s.close()

    async def test_partial_below_threshold_no_interrupt(self, make_session, sent):
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        n_before = len(sent)
        await s._asr.emit_partial("好")  # 1 汉字 < 阈值
        assert s.state == SPEAKING
        await s.close()

    async def test_final_during_speaking_interrupts(self, make_session, sent):
        """播报中说完一整句（partial 未及阈值）也必须打断。"""
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("第一句")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_final("我要打断你")
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        await s.close()

    async def test_partial_after_finish_is_not_interrupt(self, make_session, sent):
        """turn 正常完成后回 LISTENING：无音频下发（窗口未建立）时 partial 只是字幕不打断。"""
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("第一句")
        assert await _wait_for(lambda: s.state == LISTENING)
        await s._asr.emit_partial("下一句话")
        assert s.state == LISTENING
        assert "interrupted" not in _types(sent)
        await s.close()

    async def test_barge_in_drops_late_tts_audio(self, make_session, sent):
        """打断后 TTS consumer 竞态窗口内残留的迟到 on_audio 不得入队（代际机制）。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield _sse("后续。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)

        await s._asr.emit_partial("别说了好吗")
        assert await _wait_for(lambda: s.state == LISTENING)

        # 模拟竞态：cancel 已发生，但 SDK consumer 残留分片仍回调 on_audio
        await FakeTtsStream.instances[0].emit_audio(b"\x02\x00" * 160)
        assert "tts-chunk" not in _types(sent)  # 从源头被 gen 校验拦截
        g.gate.set()
        await s.close()

    async def test_thinking_barge_in_cancels_turn(self, make_session, sent):
        """THINKING 态（agent 思考中）说话达阈值也打断：取消 turn + interrupted。"""
        gated = _Gated()

        async def slow_stream(agent, llm, req, thread_id, ctx):
            await gated.gate.wait()  # 长时间无输出，state 停在 THINKING
            yield _sse("首句。")
            yield "data: [DONE]\n\n"

        s, g = make_session(slow_stream)
        await s.start()
        await s._asr.emit_final("问点啥")
        assert await _wait_for(lambda: s.state == THINKING)

        old_task = s._turn_task
        await s._asr.emit_partial("我改主意了")  # 5 汉字 ≥ 阈值 2
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        assert await _wait_for(lambda: old_task.cancelled())
        g.gate.set()
        await s.close()

    async def test_old_turn_finally_not_clobber_new_turn(self, make_session, sent):
        """barge-in 后立即开新 turn：旧 turn 的 finally 不得污染新 turn 状态/引用。"""
        gated = _Gated()
        calls = {"n": 0}

        async def dual_stream(agent, llm, req, thread_id, ctx):
            calls["n"] += 1
            if calls["n"] == 1:
                # turn A：吐首句进 SPEAKING 后挂起
                yield _sse("你好。")
                await gated.gate.wait()
                yield "data: [DONE]\n\n"
            else:
                # turn B：无输出挂起，保持 THINKING
                await asyncio.sleep(10)
                yield "data: [DONE]\n\n"

        s, g = make_session(dual_stream)
        await s.start()
        await s._asr.emit_final("第一句")
        assert await _wait_for(lambda: s.state == SPEAKING)

        await s._asr.emit_partial("我要打断你")  # barge-in：cancel turn A
        assert await _wait_for(lambda: s.state == LISTENING)
        await s._asr.emit_final("改问另一个")  # 同句 final 立即开 turn B
        assert await _wait_for(lambda: s.state == THINKING)

        new_task = s._turn_task
        assert new_task is not None and not new_task.done()
        # 让 turn A 的 CancelledError finally 跑完（cancel 异步传播）
        await asyncio.sleep(0.1)
        # 旧 finally 不得把新 turn 的 THINKING 打回 LISTENING / 清掉新 task 引用
        assert s.state == THINKING
        assert s._turn_task is new_task
        await s.close()

    async def test_interrupted_carries_turn_id(self, make_session, sent):
        """interrupted 消息回传当前 turn 的 message_id（前端拒收迟到分片用）。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)

        chunks = [m for m in sent if m["type"] == "agent-chunk"]
        current_mid = chunks[0]["message_id"] if chunks else None
        assert current_mid  # 已有 chunk 可对号

        await s._asr.emit_partial("别说了好吗")
        assert await _wait_for(lambda: "interrupted" in _types(sent))
        interrupted_msgs = [m for m in sent if m["type"] == "interrupted"]
        assert interrupted_msgs[-1].get("turn_id") == current_mid
        g.gate.set()
        await s.close()

    async def test_barge_in_counts_latin_letters(self, make_session, sent):
        """英文逐字母计入有效字数：说 "stop now" 也必须打断。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_partial("stop now")  # 7 个字母 ≥ 阈值 2
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        g.gate.set()
        await s.close()

    async def test_single_char_interrupts_at_threshold_1(self, monkeypatch, make_session, sent):
        """阈值 1（新默认）：单音节「停」立即打断，不等 1300ms VAD final。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        # 须在 factory 之后覆盖（factory 会固定阈值 2）
        monkeypatch.setattr(settings, "voice_barge_in_min_chars", 1)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_partial("停")
        assert await _wait_for(lambda: s.state == LISTENING)
        g.gate.set()
        await s.close()


class TestPlaybackWindowFlush:
    """残留播放冲刷：turn 收尾（state 回 LISTENING）后前端仍在播缓冲的窗口期内，
    barge-in 仍下发 interrupted 冲刷播放——「打断不彻底」根因回归。"""

    async def test_deadline_accumulates_per_chunk(self, make_session, sent):
        """窗口按 PCM 字节累加（非 max 单片）：3 片 1s 音频 ≈ 3s + 尾量。"""
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("问点啥")
        assert await _wait_for(lambda: s.state == SPEAKING)
        t0 = time.monotonic()
        for _ in range(3):
            await FakeTtsStream.instances[0].emit_audio(b"\x00" * 48000)
        d = s._tts_playback_deadline
        assert d is not None
        # 累加：t0 + 3s + 尾量（max 单片公式只会给 ~1s + 尾量，无法过下界）
        assert d - t0 >= 3.0 + _TTS_PLAYBACK_TAIL_SEC - 0.2
        assert d - t0 <= 3.0 + _TTS_PLAYBACK_TAIL_SEC + 0.5
        await s.close()

    async def test_partial_within_window_flushes(self, make_session, sent):
        """窗口内 LISTENING 态 partial 达阈值 → 仅发 interrupted 冲刷（无任务可取消）。"""
        s = await self._turn_finished_with_audio(make_session, sent)
        mid = s._active_message_id
        assert mid is not None
        assert s._tts_playback_deadline is not None
        n_before = len(sent)
        await s._asr.emit_partial("别说了好吗")  # 5 汉字 ≥ 阈值 2
        assert await _wait_for(
            lambda: any(m["type"] == "interrupted" for m in sent[n_before:])
        )
        flush = next(m for m in sent[n_before:] if m["type"] == "interrupted")
        assert flush["turn_id"] == mid
        assert s._active_message_id is None
        assert s._tts_playback_deadline is None
        # 仅冲刷：无 state 转移、不开新 turn、不 cancel（本无在飞任务）
        assert not [m for m in sent[n_before:] if m["type"] == "state"]
        assert s._turn_task is None
        assert s.state == LISTENING
        await s.close()

    async def test_partial_below_threshold_no_flush(self, make_session, sent):
        s = await self._turn_finished_with_audio(make_session, sent)
        await s._asr.emit_partial("好")  # 1 汉字 < 阈值 2
        await asyncio.sleep(0.05)
        assert "interrupted" not in _types(sent)
        assert s._active_message_id is not None
        await s.close()

    async def test_partial_after_window_expired_no_flush(self, make_session, sent):
        """窗口过期（前端确已播完）：LISTENING 态 partial 不再打扰。"""
        s = await self._turn_finished_with_audio(make_session, sent)
        s._tts_playback_deadline = time.monotonic() - 0.1
        await s._asr.emit_partial("别说了好吗")
        await asyncio.sleep(0.05)
        assert "interrupted" not in _types(sent)
        assert s.state == LISTENING
        await s.close()

    async def test_final_within_window_flush_before_asr_final(self, make_session, sent):
        """窗口内 final：interrupted 必须先于 asr-final（前端 asr-final 即建新 turn
        占位符，interrupted 后到会误杀占位符致 agent-chunk 全丢）。"""
        s = await self._turn_finished_with_audio(make_session, sent)
        mid = s._active_message_id
        n_before = len(sent)
        await s._asr.emit_final("下一个问题")
        await asyncio.sleep(0.05)
        seq = _types(sent[n_before:])
        assert "interrupted" in seq and "asr-final" in seq
        assert seq.index("interrupted") < seq.index("asr-final")
        flush = next(m for m in sent[n_before:] if m["type"] == "interrupted")
        assert flush["turn_id"] == mid
        # 冲刷后新 turn 正常开启（THINKING 瞬态可能快于轮询间隔，断言持久的
        # state 消息而非瞬时 state）
        assert await _wait_for(lambda: any(
            m["type"] == "state" and m.get("state") == "thinking"
            for m in sent[n_before:]
        ))
        await s.close()

    async def test_new_turn_resets_window(self, make_session, sent):
        """新 turn 启动作废旧窗口（防跨 turn 残留误判）。"""
        s = await self._turn_finished_with_audio(make_session, sent)
        assert s._tts_playback_deadline is not None
        n_before = len(sent)
        await s._asr.emit_final("再讲一个")
        # THINKING 瞬态可能快于轮询间隔，以持久 state 消息确认 turn 已启动
        assert await _wait_for(lambda: any(
            m["type"] == "state" and m.get("state") == "thinking"
            for m in sent[n_before:]
        ))
        assert s._tts_playback_deadline is None
        await s.close()

    async def test_manual_interrupt_flushes_window(self, make_session, sent):
        """手动 interrupt()（session-control:interrupt）在 LISTENING+窗口内同样冲刷。"""
        s = await self._turn_finished_with_audio(make_session, sent)
        mid = s._active_message_id
        await s.interrupt()
        assert await _wait_for(lambda: "interrupted" in _types(sent))
        assert next(m for m in sent if m["type"] == "interrupted")["turn_id"] == mid
        assert s._tts_playback_deadline is None
        await s.close()

    async def test_speaking_barge_in_clears_window(self, make_session, sent):
        """全量打断路径同时作废播放窗口与 message_id（防后续 spurious flush）。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield _sse("后续。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await FakeTtsStream.instances[0].emit_audio(b"\x00" * 48000)
        assert s._tts_playback_deadline is not None
        await s._asr.emit_partial("别说了好吗")
        assert await _wait_for(lambda: s.state == LISTENING)
        assert s._tts_playback_deadline is None
        assert s._active_message_id is None
        g.gate.set()
        await s.close()

    async def _turn_finished_with_audio(self, make_session, sent) -> VoiceSession:
        """跑完一轮正常 turn（SPEAKING → LISTENING + turn_task 收尾），
        期间模拟 TTS 产 1s 音频（走真实 _send_audio 闭包建立播放窗口）。"""
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("问点啥")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await FakeTtsStream.instances[0].emit_audio(b"\x00" * 48000)
        assert await _wait_for(lambda: s.state == LISTENING)
        assert await _wait_for(lambda: s._turn_task is None)
        assert any(m["type"] == "tts-chunk" for m in sent)
        return s



    """回声防御：ASR 识别回 TTS 播报内容时拦截（防自打断 / agent 自问自答）。"""

    async def test_echo_partial_does_not_barge_in(self, make_session, sent):
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        # 已喂 TTS「你好。」→ 回声 partial 命中归一化缓冲
        await s._asr.emit_partial("你好")
        await asyncio.sleep(0.1)
        assert s.state == SPEAKING  # 未被打断
        assert "interrupted" not in _types(sent)
        # 回声不发字幕（噪声）
        assert not [m for m in sent if m["type"] == "asr-partial"]
        g.gate.set()
        await s.close()

    async def test_echo_final_does_not_start_new_turn(self, make_session, sent):
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("问点啥")
        # 以 agent-done 为完成信号（LISTENING 在 turn 前即为真，不能做门）
        assert await _wait_for(lambda: "agent-done" in _types(sent))
        assert await _wait_for(lambda: s.state == LISTENING)
        assert await _wait_for(lambda: s._turn_task is None)
        finals_before = len([m for m in sent if m["type"] == "asr-final"])
        n_before = len(sent)
        # turn 结束后迟到回声（= 已喂 TTS 的文本）不得当作用户新提问
        await s._asr.emit_final("你好。")
        await asyncio.sleep(0.1)
        assert len([m for m in sent if m["type"] == "asr-final"]) == finals_before
        assert s._turn_task is None
        new_states = [m.get("state") for m in sent[n_before:] if m["type"] == "state"]
        assert "thinking" not in new_states
        await s.close()

    async def test_echo_guard_disabled_flag(self, monkeypatch, make_session, sent):
        """flag off：回声照常触发打断（回滚路径可用）。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        # 须在 factory 之后覆盖（factory 会固定 flag True）
        monkeypatch.setattr(settings, "voice_echo_guard_enabled", False)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_partial("你好")
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        g.gate.set()
        await s.close()

    async def test_short_input_passes_echo_guard(self, monkeypatch, make_session, sent):
        """长度门槛：单字（即使恰为 TTS 文本子串）也放行打断——间歇性打不断主诉回归。

        v2 无门槛时：已喂「请停下当前操作。」含「停」→ 单字打断语被 echo
        吞（partial 与 final 均无响应）。门槛 2 后 norm=1 放行，阈值 1 即打断。
        """
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("请停下当前操作。")
            await gated.gate.wait()
            yield _sse("后续内容。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        # 须在 factory 之后覆盖（factory 会固定阈值 2）
        monkeypatch.setattr(settings, "voice_barge_in_min_chars", 1)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_partial("停")
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        g.gate.set()
        await s.close()

    async def test_echo_guard_min_chars_boundary(self, monkeypatch, make_session, sent):
        """门槛可配：=3 时两字回声（norm=2 < 3）放行打断；默认 2 时拦截。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield _sse("后续内容。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        # 须在 factory 之后覆盖（factory 会固定门槛 2）
        monkeypatch.setattr(settings, "voice_echo_min_chars", 3)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        # 「你好」是已喂 TTS 子串，但 norm=2 < 3 → 不做 echo 判定放行；
        # 2 units ≥ 阈值 2 → 打断
        await s._asr.emit_partial("你好")
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        g.gate.set()
        await s.close()

    async def test_single_char_final_passes_echo_and_interrupts(self, monkeypatch, make_session, sent):
        """单字 final 同样放行：SPEAKING 态无条件打断 + 广播 asr-final。"""
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("请停下当前操作。")
            await gated.gate.wait()
            yield _sse("后续内容。")
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_final("停。")  # norm="停" 长度 1 < 门槛 2 → 放行
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "interrupted" in _types(sent)
        # final 未被吞：照常广播 asr-final（打断语成为新提问）
        assert any(m.get("text") == "停。" for m in sent if m["type"] == "asr-final")
        g.gate.set()
        await s.close()


class TestManualInterrupt:
    """手动打断通道（session-control interrupt）：ASR/AEC 失败时的确定性兜底。"""

    async def test_manual_interrupt_cancels_turn(self, make_session, sent):
        gated = _Gated()

        async def hang_stream(agent, llm, req, thread_id, ctx):
            yield _sse("你好。")
            await gated.gate.wait()
            yield "data: [DONE]\n\n"

        s, g = make_session(hang_stream)
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        old_task = s._turn_task

        await s.interrupt()
        assert s.state == LISTENING
        assert "interrupted" in _types(sent)
        chunks = [m for m in sent if m["type"] == "agent-chunk"]
        interrupted_msgs = [m for m in sent if m["type"] == "interrupted"]
        assert interrupted_msgs[-1].get("turn_id") == chunks[0]["message_id"]
        assert await _wait_for(lambda: old_task.cancelled())

        # LISTENING 态再调：幂等 no-op（不多发 interrupted）
        n_before = len(interrupted_msgs)
        await s.interrupt()
        assert len([m for m in sent if m["type"] == "interrupted"]) == n_before
        g.gate.set()
        await s.close()

    async def test_tts_cancel_timeout_does_not_stall_barge_in(self, monkeypatch, make_session, sent):
        """tts.cancel 挂起（SDK wss 收尾卡死）时 barge-in 仍须及时完成。"""
        class SlowCancelTts(FakeTtsStream):
            async def cancel(self):
                await asyncio.sleep(10)

        monkeypatch.setattr(session_mod, "TtsStream", SlowCancelTts)
        monkeypatch.setattr(session_mod, "_TTS_CANCEL_TIMEOUT_SEC", 0.1)
        s, _ = make_session()
        await s.start()
        await s._asr.emit_final("讲个笑话")
        assert await _wait_for(lambda: s.state == SPEAKING)
        await s._asr.emit_partial("别说了好吗")
        # 超时保护生效：不等 10s，~0.1s 内回到 LISTENING
        assert await _wait_for(lambda: s.state == LISTENING, timeout=2.0)
        assert "interrupted" in _types(sent)
        await s.close()


class TestLifecycle:
    async def test_stop_closes_idempotently(self, make_session, sent):
        s, _ = make_session()
        await s.start()
        await s.handle_stop()
        assert s.closed and s.done.is_set()
        await s.close()  # 幂等
        assert s._asr.cancelled

    async def test_asr_error_rebuild_once_then_fatal(self, make_session, sent):
        from app.agent.voice.exceptions import AsrError

        s, _ = make_session()
        await s.start()
        first_asr = s._asr
        await s._asr.emit_error(AsrError("boom"))
        assert await _wait_for(lambda: s._asr is not first_asr)  # 重建
        await s._asr.emit_error(AsrError("boom again"))  # 二次 → fatal
        assert await _wait_for(lambda: s.closed)
        errs = [m for m in sent if m["type"] == "error"]
        assert errs and errs[-1]["code"] == "asr_error" and errs[-1]["fatal"]

    async def test_agent_error_non_fatal_back_to_listening(self, make_session, sent):
        async def broken_stream(agent, llm, req, thread_id, ctx):
            raise RuntimeError("agent exploded")
            yield  # pragma: no cover

        s, _ = make_session(broken_stream)
        await s.start()
        await s._asr.emit_final("你好")
        # 等错误消息落地（LISTENING 初始即真，不能作为 turn 完成信号）
        assert await _wait_for(
            lambda: any(m["type"] == "error" for m in sent)
        )
        assert await _wait_for(lambda: s.state == LISTENING)
        errs = [m for m in sent if m["type"] == "error"]
        assert errs and errs[-1]["code"] == "agent_error" and not errs[-1]["fatal"]

    async def test_tts_start_failure_degrades_to_text(self, monkeypatch, make_session, sent):
        """TTS 起不来 → 纯文本模式：agent 文本照发，会话不终结。"""
        class BrokenTts(FakeTtsStream):
            async def start(self):
                raise RuntimeError("tts wss refused")

        # 先走 fixture（其内部会补丁为 FakeTtsStream），再覆盖为 BrokenTts
        s, _ = make_session()
        monkeypatch.setattr(session_mod, "TtsStream", BrokenTts)

        await s.start()
        await s._asr.emit_final("你好")
        assert await _wait_for(lambda: "agent-done" in _types(sent))
        assert await _wait_for(lambda: s.state == LISTENING)
        assert "tts-chunk" not in _types(sent)
        await s.close()
