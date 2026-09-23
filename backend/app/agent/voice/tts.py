"""DashScope TTS v2 封装（qwen-audio-3.0-tts-flash）。

SpeechSynthesizer v2 流式接口：streaming_call(text) 可多次追加 →
streaming_complete() 必须（否则尾部分片丢失）→ streaming_cancel() 打断。

约束与设计：
- 两次 streaming_call 间隔必须 ≤23s（DashScope 限制）。agent 工具调用期间
  可能长时间无新句子，因此本类按「段」管理：一个实例对应一段连续喂句；
  间隔将超时的场景由 session 层 watchdog 调 finish() 收尾本段，下一句
  新开实例（音频 seq 由 session 全局自增，前端无感）
- cancel 与 finish 的竞态用 _done 标志幂等吸收（先到者生效，后者 no-op）：
  barge-in 取消 vs 正常播完几乎同时发生时的边界
- SDK 同步回调 → asyncio 桥与 asr.py 同款（call_soon_threadsafe + Queue）
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

import dashscope
from dashscope.audio.tts_v2 import AudioFormat, ResultCallback, SpeechSynthesizer

from app.agent.voice.exceptions import TtsError
from app.core.config import settings

logger = logging.getLogger("voice")

# 事件元组：("audio", pcm_bytes) / ("complete",) / ("error", message)


class _TtsBridgeCallback(ResultCallback):
    """SDK 同步回调 → asyncio Queue 桥（回调在 SDK 内部线程执行）。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        self._loop = loop
        self._queue = queue

    def _put(self, item: tuple) -> None:
        self._loop.call_soon_threadsafe(self._queue.put_nowait, item)

    def on_open(self, metadata: object = None) -> None:
        logger.debug("[voice-tts] wss opened")

    def on_complete(self) -> None:
        self._put(("complete",))

    def on_error(self, message: object) -> None:
        self._put(("error", str(message)))

    def on_close(self) -> None:
        logger.debug("[voice-tts] wss closed")

    def on_data(self, data: bytes) -> None:
        self._put(("audio", data))


class TtsStream:
    """一段 TTS 合成流（连续 streaming_call 序列）。

    回调签名（均 async）：
    - on_audio(pcm)：24kHz s16le mono 分片（seq 由 session 层分配）
    - on_end()：本段合成完成（streaming_complete 的 complete 回调后）
    - on_error(exc)：本段失败（session 降级为纯文本，不终结会话）
    """

    def __init__(
        self,
        *,
        on_audio: Callable[[bytes], Awaitable[None]],
        on_end: Optional[Callable[[], Awaitable[None]]] = None,
        on_error: Optional[Callable[[TtsError], Awaitable[None]]] = None,
    ):
        self._on_audio = on_audio
        self._on_end = on_end
        self._on_error = on_error
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._synthesizer: Optional[SpeechSynthesizer] = None
        self._call_lock = asyncio.Lock()
        self._consumer: Optional[asyncio.Task] = None
        self._done = False  # finish/cancel 先到者置位，后者 no-op（竞态幂等）
        self._started = False

    @property
    def finished(self) -> bool:
        """finish() 或 cancel() 已生效。之后 session 应新开实例喂下一句。"""
        return self._done

    async def start(self) -> None:
        """建立 wss 连接。首个完整句子到达时才调（降首响，且规避 23s 空闲限制）。"""
        if not dashscope.api_key and settings.dashscope_api_key:
            dashscope.api_key = settings.dashscope_api_key
        callback = _TtsBridgeCallback(self._loop, self._queue)

        def _create() -> SpeechSynthesizer:
            return SpeechSynthesizer(
                model=settings.voice_tts_model,
                voice=settings.voice_tts_voice,
                format=AudioFormat.PCM_24000HZ_MONO_16BIT,
                callback=callback,
            )

        try:
            self._synthesizer = await self._loop.run_in_executor(None, _create)
        except Exception as e:
            raise TtsError(f"tts init failed: {e}") from e
        self._started = True
        # streaming_call 首调时 SDK 才真正建立连接；consumer 先就位等分片
        self._consumer = asyncio.create_task(self._consume(), name="voice-tts-consumer")

    async def feed_text(self, text: str) -> None:
        """喂一句文本（streaming_call）。"""
        if self._done or self._synthesizer is None or not text:
            return
        async with self._call_lock:
            try:
                await self._loop.run_in_executor(
                    None, self._synthesizer.streaming_call, text
                )
            except Exception as e:
                raise TtsError(f"tts streaming_call failed: {e}") from e

    async def finish(self) -> None:
        """正常收尾（streaming_complete，等待尾部分片推送完毕）。幂等。"""
        if self._done:
            return
        self._done = True
        if self._synthesizer is None:
            return
        try:
            await self._loop.run_in_executor(None, self._synthesizer.streaming_complete)
        except Exception as e:
            logger.warning("[voice-tts] streaming_complete error: %s", e)
        # complete 回调经 queue 到达后 consumer 结束；这里只等 consumer 退出
        await self._wait_consumer()

    async def cancel(self) -> None:
        """打断取消（streaming_cancel）。幂等，与 finish 竞态先到者生效。"""
        if self._done:
            return
        self._done = True
        if self._synthesizer is None:
            return
        try:
            await self._loop.run_in_executor(None, self._synthesizer.streaming_cancel)
        except Exception as e:
            # 部分 SDK 版本对已完成的流 cancel 会抛错，吞掉即可（幂等语义）
            logger.debug("[voice-tts] streaming_cancel error: %s", e)
        await self._wait_consumer()

    async def _wait_consumer(self) -> None:
        if self._consumer is None:
            return
        self._consumer.cancel()
        try:
            await self._consumer
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("[voice-tts] consumer finished with error")
        self._consumer = None

    async def _consume(self) -> None:
        """消费 SDK 事件队列：audio 分片 → on_audio；complete → on_end 收尾。"""
        try:
            while True:
                item = await self._queue.get()
                kind = item[0]
                if kind == "audio":
                    await self._on_audio(item[1])
                elif kind == "error":
                    logger.warning("[voice-tts] sdk error: %s", item[1])
                    # 置 _done 让 session 的 _tts_feed 检测到本段终结，
                    # 后续句不再喂坏实例（降级或新段由 session 决定）
                    self._done = True
                    if self._on_error is not None:
                        await self._on_error(TtsError(item[1]))
                    return
                elif kind == "complete":
                    self._done = True  # 段终结（正常 finish 或 SDK 提前 complete）
                    if self._on_end is not None:
                        await self._on_end()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[voice-tts] dispatch error")
