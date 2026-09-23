"""DashScope 流式 ASR 封装（qwen-audio-3.0-asr-flash-streaming）。

dashscope SDK 的 Recognition 是同步阻塞式（回调在其内部线程池执行），
本模块负责两件事：
1. asyncio 桥接：SDK 回调线程 → loop.call_soon_threadsafe → asyncio.Queue
   → 消费 task 分派 on_partial / on_final（回调体内只做入队，不做重活）
2. 接口 async 化：start / send_audio_frame / stop 经 run_in_executor 执行；
   send 用 asyncio.Lock 串行化（executor 多线程并发调同一 SDK 实例不安全）

断句：SDK 端 VAD（max_sentence_silence=1300ms）切句；on_event 的
result.is_sentence_end() 为 True 表示句终（final），否则为中间结果（partial）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback, RecognitionResult

from app.agent.voice.exceptions import AsrError
from app.core.config import settings

logger = logging.getLogger("voice")

# SDK 回调线程 → asyncio 的事件元组：
# ("event", sentence_dict, is_final) / ("error", message) / ("complete",)


def _ensure_api_key() -> None:
    """SDK 无显式 api_key 构造参数，统一走全局 dashscope.api_key。

    .env 的 DASHSCOPE_API_KEY 经 load_dotenv 已入 os.environ，SDK 自身也会
    读环境变量；这里显式设置一次全局值兜底（幂等，不覆盖已设置值）。
    """
    if not dashscope.api_key and settings.dashscope_api_key:
        dashscope.api_key = settings.dashscope_api_key


class _AsyncioBridgeCallback(RecognitionCallback):
    """SDK 同步回调 → asyncio Queue 桥。

    所有回调在 SDK 内部线程执行，体内只做线程安全入队，禁止 await / 重活。
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        self._loop = loop
        self._queue = queue

    def _put(self, item: tuple) -> None:
        # loop.call_soon_threadsafe(fn, *args) 是 asyncio 提供的线程安全投递入口：请求主事件循环在下一次迭代时、在循环自己的线程里执行
        #   queue.put_nowait(item)。入队动作被「搬运」回主线程，竞争消除。
        self._loop.call_soon_threadsafe(self._queue.put_nowait, item)

    def on_open(self, metadata: object = None) -> None:
        logger.debug("[voice-asr] wss opened")

    def on_close(self) -> None:
        logger.debug("[voice-asr] wss closed")

    def on_complete(self) -> None:
        self._put(("complete",))

    def on_error(self, message: object) -> None:
        # 注意：不能直接 str(message)，dashscope 的 RecognitionResult.__str__
        # 会调 RecognitionResponse.from_api_response(self)，其访问 self.headers，
        # 而 RecognitionResult 没有该属性 → AttributeError 在回调线程抛出，
        # 反而掩盖真实错误信息。这里走 getattr 兜底 + 取最常见字段。
        if message is None:
            text = "unknown asr error"
        else:
            text = (
                getattr(message, "message", None)
                or getattr(message, "error_msg", None)
                or getattr(message, "error", None)
                or repr(message)
            )
        self._put(("error", text))

    def on_event(self, result: RecognitionResult) -> None:
        try:
            sentence = result.get_sentence() or {}
            # is_sentence_end 是 staticmethod，需显式传 sentence（SDK 内部只看
            # 是否有非空 end_time 字段判定句终）
            is_final = RecognitionResult.is_sentence_end(sentence)
        except Exception:  # SDK 返回异常结构防御
            logger.exception("[voice-asr] malformed on_event payload")
            return
        self._put(("event", sentence, is_final))


class AsrStream:
    """一条流式 ASR 会话。生命周期：start() → 多次 send() → stop()。

    回调签名（均 async）：
    - on_partial(text)：中间识别结果（barge-in 判定源）
    - on_final(text)：断句终稿（触发 agent turn）
    - on_error(exc)：SDK 错误（会话层决定重建或终结）
    """

    def __init__(
        self,
        *,
        on_partial: Callable[[str], Awaitable[None]],
        on_final: Callable[[str], Awaitable[None]],
        on_error: Optional[Callable[[AsrError], Awaitable[None]]] = None,
    ):
        self._on_partial = on_partial
        self._on_final = on_final
        self._on_error = on_error
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._recognition: Optional[Recognition] = None
        self._send_lock = asyncio.Lock()
        self._consumer: Optional[asyncio.Task] = None
        self._closed = False

    async def start(self) -> None:
        """建立 wss 连接（阻塞至 on_open 后返回）。"""
        _ensure_api_key()
        callback = _AsyncioBridgeCallback(self._loop, self._queue)

        def _create() -> Recognition:
            return Recognition(
                model=settings.voice_asr_model,
                callback=callback,
                format="pcm",
                sample_rate=16000,
                max_sentence_silence=settings.voice_asr_max_sentence_silence_ms,
            )

        try:
            # 为 None，使用默认的线程池（ThreadPoolExecutor）
            self._recognition = await self._loop.run_in_executor(None, _create)
            await self._loop.run_in_executor(None, self._recognition.start)
        except Exception as e:
            raise AsrError(f"asr start failed: {e}") from e
        self._consumer = asyncio.create_task(self._consume(), name="voice-asr-consumer")

    async def send(self, pcm: bytes) -> None:
        """上行一包 PCM（~100ms/3200B）。会话已关闭时静默丢弃。"""
        if self._closed or self._recognition is None:
            return
        async with self._send_lock:
            try:
                await self._loop.run_in_executor(
                    None, self._recognition.send_audio_frame, pcm
                )
            except Exception as e:
                # SDK 已断开：入队 error 事件，由消费 task 统一分派
                self._queue.put_nowait(("error", f"send_audio_frame failed: {e}"))

    async def stop(self) -> None:
        """正常收尾：stop() 阻塞至 on_complete，随后取消消费 task。"""
        if self._closed or self._recognition is None:
            return
        self._closed = True
        try:
            await self._loop.run_in_executor(None, self._recognition.stop)
        except Exception as e:
            logger.warning("[voice-asr] stop error: %s", e)
        await self._wait_consumer()

    async def cancel(self) -> None:
        """异常路径强制关闭（不等待 SDK 收尾）。幂等。"""
        self._closed = True
        await self._wait_consumer()

    async def _wait_consumer(self) -> None:
        if self._consumer is None:
            return
        self._consumer.cancel()
        try:
            await self._consumer
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 消费 task 内部异常在此吞掉（已在内部记日志）
            logger.exception("[voice-asr] consumer finished with error")
        self._consumer = None

    async def _consume(self) -> None:
        """消费 SDK 事件队列，分派到 async 回调。"""
        while True:
            item = await self._queue.get()
            try:
                kind = item[0]
                if kind == "event":
                    _, sentence, is_final = item
                    text = (sentence or {}).get("text", "")
                    if not text:
                        continue
                    if is_final:
                        await self._on_final(text)
                    else:
                        await self._on_partial(text)
                elif kind == "error":
                    logger.warning("[voice-asr] sdk error: %s", item[1])
                    if self._on_error is not None:
                        await self._on_error(AsrError(item[1]))
                elif kind == "complete":
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                # 回调异常不终结消费循环（单条事件失败不拖垮整个流）
                logger.exception("[voice-asr] dispatch error")
