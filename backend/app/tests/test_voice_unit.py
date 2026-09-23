"""Voice 单元测试：SentenceSplitter 纯函数 + dashscope SDK 同步回调→asyncio 桥。

桥测试用假 Recognition/SpeechSynthesizer + 真 threading.Thread 模拟
SDK 内部回调线程，验证 call_soon_threadsafe 桥的线程安全分派。
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from app.agent.voice.session import SentenceSplitter


# ============ SentenceSplitter ============
class TestSentenceSplitter:
    def test_feed_empty(self):
        sp = SentenceSplitter()
        assert sp.feed("") == []
        assert sp.flush() == ""

    def test_sentence_endings(self):
        sp = SentenceSplitter()
        # 各句终标点切分，标点归属前句
        assert sp.feed("你好。") == ["你好。"]
        assert sp.feed("今天天气") == []
        assert sp.feed("怎么样？") == ["今天天气怎么样？"]

    def test_multiple_endings_one_feed(self):
        sp = SentenceSplitter()
        assert sp.feed("a。b！c？") == ["a。", "b！", "c？"]

    def test_newline_and_semicolon(self):
        sp = SentenceSplitter()
        assert sp.feed("第一行\n第二行；") == ["第一行\n", "第二行；"]

    def test_force_cut_at_max_len(self):
        sp = SentenceSplitter(max_len=10)
        text = "一二三四五六七八九十百千万亿"  # 13 字无标点
        out = sp.feed(text)
        assert out == [text[:10]]
        assert sp.flush() == text[10:]

    def test_flush_takes_remainder(self):
        sp = SentenceSplitter()
        sp.feed("没有标点的尾巴")
        assert sp.flush() == "没有标点的尾巴"
        assert sp.flush() == ""  # 二次 flush 为空

    def test_english_question_mark(self):
        sp = SentenceSplitter()
        assert sp.feed("hello world!? ok") == ["hello world!?"]


# ============ ASR 桥（假 SDK + 真线程回调） ============
class TestAsrBridge:
    async def test_sdk_thread_callbacks_dispatched_to_asyncio(self, monkeypatch):
        from app.agent.voice import asr as asr_mod

        created = {}

        class FakeRecognitionResult(dict):
            """dict 即可：真 RecognitionResult 也是 dict 子类。"""

            def get_sentence(self):
                sentence = {"text": self.get("text", "")}
                if self.get("_final", False):
                    # 对齐真实 SDK 语义：is_sentence_end(sentence) 是
                    # staticmethod，只看 sentence["end_time"] 是否非空
                    sentence["end_time"] = 100
                return sentence

        class FakeRecognition:
            def __init__(self, **kwargs):
                created["callback"] = kwargs["callback"]

            def start(self):
                pass

            def send_audio_frame(self, frame):
                pass

            def stop(self):
                created["callback"].on_complete()

        monkeypatch.setattr(asr_mod, "Recognition", FakeRecognition)

        got_partial = asyncio.Event()
        got_final = asyncio.Event()
        seen: dict[str, str] = {}

        async def on_partial(text):
            seen["partial"] = text
            got_partial.set()

        async def on_final(text):
            seen["final"] = text
            got_final.set()

        stream = asr_mod.AsrStream(on_partial=on_partial, on_final=on_final)
        await stream.start()
        cb = created["callback"]

        # 从非 asyncio 线程（模拟 SDK 内部线程池）触发回调
        def sdk_thread():
            cb.on_event(FakeRecognitionResult(text="你好"))
            cb.on_event(FakeRecognitionResult(text="你好。", _final=True))

        t = threading.Thread(target=sdk_thread)
        t.start()
        assert await asyncio.wait_for(got_partial.wait(), 2)
        assert await asyncio.wait_for(got_final.wait(), 2)
        t.join()
        assert seen == {"partial": "你好", "final": "你好。"}

        # stop → complete 事件 → 消费 task 自然结束
        await stream.stop()

    async def test_sdk_error_dispatched(self, monkeypatch):
        from app.agent.voice import asr as asr_mod

        created = {}

        class FakeRecognition:
            def __init__(self, **kwargs):
                created["callback"] = kwargs["callback"]

            def start(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(asr_mod, "Recognition", FakeRecognition)
        got_error = asyncio.Event()
        errs: list = []

        async def on_error(exc):
            errs.append(exc)
            got_error.set()

        stream = asr_mod.AsrStream(
            on_partial=lambda t: None, on_final=lambda t: None, on_error=on_error
        )
        await stream.start()

        def sdk_thread():
            created["callback"].on_error("wss broken")

        threading.Thread(target=sdk_thread).start()
        assert await asyncio.wait_for(got_error.wait(), 2)
        assert "wss broken" in str(errs[0])
        await stream.cancel()


# ============ TTS 桥 ============
class TestTtsBridge:
    async def test_streaming_sequence_and_audio_dispatch(self, monkeypatch):
        from app.agent.voice import tts as tts_mod

        created = {}

        class FakeSynthesizer:
            def __init__(self, **kwargs):
                created["callback"] = kwargs["callback"]
                created["calls"] = []

            def streaming_call(self, text):
                created["calls"].append(text)

            def streaming_complete(self):
                created["callback"].on_complete()

            def streaming_cancel(self):
                created["cancel_called"] = True

        monkeypatch.setattr(tts_mod, "SpeechSynthesizer", FakeSynthesizer)

        got_audio = asyncio.Event()
        got_end = asyncio.Event()
        audio: list[bytes] = []

        async def on_audio(pcm):
            audio.append(pcm)
            got_audio.set()

        async def on_end():
            got_end.set()

        tts = tts_mod.TtsStream(on_audio=on_audio, on_end=on_end)
        await tts.start()
        await tts.feed_text("你好。")
        assert created["calls"] == ["你好。"]

        def sdk_thread():
            created["callback"].on_data(b"\x01\x02")
            created["callback"].on_complete()

        threading.Thread(target=sdk_thread).start()
        assert await asyncio.wait_for(got_audio.wait(), 2)
        assert await asyncio.wait_for(got_end.wait(), 2)
        assert audio == [b"\x01\x02"]
        assert tts.finished

    async def test_cancel_after_finish_is_noop(self, monkeypatch):
        from app.agent.voice import tts as tts_mod

        class FakeSynthesizer:
            def __init__(self, **kwargs):
                pass

            def streaming_call(self, text):
                pass

            def streaming_complete(self):
                pass

            def streaming_cancel(self):
                raise AssertionError("finished 流不应再调 streaming_cancel")

        monkeypatch.setattr(tts_mod, "SpeechSynthesizer", FakeSynthesizer)
        tts = tts_mod.TtsStream(on_audio=lambda p: None)
        await tts.start()
        await tts.finish()
        await tts.cancel()  # 幂等 no-op，不触发 AssertionError
        assert tts.finished

    async def test_error_marks_finished(self, monkeypatch):
        """SDK error 后 finished 必须为 True（session 依赖它换段/降级）。"""
        from app.agent.voice import tts as tts_mod

        created = {}

        class FakeSynthesizer:
            def __init__(self, **kwargs):
                created["callback"] = kwargs["callback"]

            def streaming_call(self, text):
                pass

            def streaming_complete(self):
                pass

            def streaming_cancel(self):
                pass

        monkeypatch.setattr(tts_mod, "SpeechSynthesizer", FakeSynthesizer)
        got_error = asyncio.Event()

        async def on_error(exc):
            got_error.set()

        tts = tts_mod.TtsStream(on_audio=lambda p: None, on_error=on_error)
        await tts.start()

        def sdk_thread():
            created["callback"].on_error("quota exceeded")

        threading.Thread(target=sdk_thread).start()
        assert await asyncio.wait_for(got_error.wait(), 2)
        assert tts.finished
