"""语音会话状态机与编排。

状态流转：
    LISTENING → THINKING → SPEAKING → LISTENING → …（连续对话循环）

- LISTENING：audio-chunk 喂 ASR；asr-final 触发 agent turn（转 THINKING）
- THINKING：仍消费 audio-chunk 喂 ASR（思考中可打断改口）；agent 文本流 →
  转发 WS + 切句喂 TTS；首句产出即转 SPEAKING（降首响），文本继续到达继续喂
- SPEAKING：仍消费 audio-chunk 喂 ASR（barge-in 判定源）；
  asr-partial 有效字数（CJK 逐字 + 英文逐字母）≥ 阈值（或收到 asr-final）
  → 打断：转 LISTENING(reason=barge-in) + 下发 interrupted + 取消 agent task 与 TTS

回声防御（echo guard）：外放时浏览器 AEC 消除不完全，TTS 播报会被 ASR
识别回来（partial/final）——误触 barge-in、误开新 turn（agent 自问自答）。
本 turn 已喂 TTS 的归一化文本记入 _tts_fed_norm，ASR 文本命中即拦截
（voice_echo_guard_enabled 可关）；归一化长度低于 voice_echo_min_chars
的短输入（如单字「停」）直接放行——它是长播报文本子串的概率极高，
拦了会把用户打断语全吞（间歇性打不断）。手动打断入口 interrupt()：
ASR/AEC 物理层失败时的确定性兜底。

barge-in 迟到分片防御（turn 代际机制）：打断时 _turn_gen 自增，旧 turn 的
agent-chunk / tts-chunk 发送闭包持有创建时的 gen，不匹配即丢弃——堵住
turn cancel 异步传播窗口内 TTSStream consumer 残留 on_audio 继续入队的竞态
（这些分片本会排在 interrupted 之后到达前端，seq 又是全局递增，前端 seq
防迟到机制拦不住）。前端另有 interruptedTurnIds 拒收作双保险。

残留播放冲刷（playback window）：后端「tts-chunk 全部下发」≠「前端播完」
（下发远快于实时播放，浏览器 AudioContext 有排队缓冲），turn 正常收尾后
state 已回 LISTENING，此时 barge-in 若被状态守卫吞掉，前端缓冲会继续播。
每个 tts-chunk 按 PCM 字节数累加 _tts_playback_deadline（播完时刻估计），
LISTENING 态窗口内的 barge-in 仍下发 interrupted（仅冲刷播放，无任务可取消），
窗口外视为确已播完、不再打扰。

依赖倒置：session 不 import WebSocket，构造注入 send 回调（voice.py 提供，
内部经 asyncio.Queue 由单一 sender task 串行下发，保证 tts-chunk seq 与
state 消息顺序）。agent turn 复用 app/chat/service.stream_chat（SSE 行），
历史持久化由其内部 _deferred_persist 自动完成。
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from app.agent.llm import get_llm_no_thinking
from app.agent.voice.asr import AsrStream
from app.agent.voice.exceptions import AsrError, StateError
from app.agent.voice.tts import TtsStream
from app.chat.schemas import ChatCompletionRequest, ChatMessage
from app.chat.service import stream_chat
from app.core.config import settings
from app.auth.deps import AuthContext

logger = logging.getLogger("voice")

# 会话状态
LISTENING = "listening"
THINKING = "thinking"
SPEAKING = "speaking"

# barge-in 有效字判定：CJK 逐字 + 英文逐字母（说英文 "stop" 也能触发打断，
# 过滤标点/空白/噪声）
_BARGE_IN_UNIT_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_SENTENCE_ENDINGS = "。！？!?；;\n"

# 回声防御：ASR 文本归一化只保留 CJK/字母/数字（去标点空白，lower），
# 与本 turn 已喂 TTS 的归一化文本比对
_ECHO_KEEP_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf A-Za-z0-9]")
# _tts_fed_norm 滚动缓冲上限（防长回答内存增长；ASR 回声只匹配最近播报内容）
_ECHO_BUFFER_MAX = 400

# TTS 段空闲 watchdog：距上次喂句超过此秒数则收尾当前段（DashScope 限 23s）
_TTS_FEED_GAP_SEC = 20.0
_WATCHDOG_INTERVAL_SEC = 5.0

# tts.cancel 硬上限：SDK streaming_cancel 在 executor 线程内收尾 wss，
# 极端时可能长时间不返回——超时后放弃等待（loop 不被卡住，state 得以广播）
_TTS_CANCEL_TIMEOUT_SEC = 2.0

# 播放窗口余量：吸收网络传输 + 前端解码/调度延迟。宁可窗口偏保守（过期后
# 多发一次 interrupted，前端对空闲 player 的 stop 幂等无害），不能提前关门
# 漏掉真实打断（前端缓冲音频继续播，即「打断不彻底」根因）
_TTS_PLAYBACK_TAIL_SEC = 2.0


def _norm_text(text: str) -> str:
    """回声比对归一化：去标点/空白 + lowercase。"""
    return "".join(_ECHO_KEEP_RE.findall(text)).lower()

SendFn = Callable[[dict], Awaitable[None]]


class SentenceSplitter:
    """agent 文本流 → TTS 句子切分（纯函数式，可独立单测）。

    规则：遇句终标点（。！？!?；;换行）切出；缓冲超过 max_len 字符强切
    （防超长无标点文本让 TTS 首包过晚）。
    """

    def __init__(self, max_len: int = 80):
        self._buf = ""
        self._max_len = max_len

    def feed(self, text: str) -> list[str]:
        """喂入增量文本，返回本次切出的完整句列表。"""
        self._buf += text
        out: list[str] = []
        while True:
            idx = -1
            for i, ch in enumerate(self._buf):
                if ch in _SENTENCE_ENDINGS:
                    idx = i
                    break
            if idx >= 0:
                # 贪婪合并连续句终标点（"!?" / "？！" 等算一句）
                end = idx + 1
                while end < len(self._buf) and self._buf[end] in _SENTENCE_ENDINGS:
                    end += 1
                out.append(self._buf[:end])
                self._buf = self._buf[end:]
            elif len(self._buf) >= self._max_len:
                out.append(self._buf[: self._max_len])
                self._buf = self._buf[self._max_len :]
            else:
                break
        return out

    def flush(self) -> str:
        """流结束后取走残余缓冲（无标点结尾的尾巴句）。"""
        rest, self._buf = self._buf, ""
        return rest


@dataclass(eq=False)  # eq=False 保留身份哈希：实例需可入 set（_active_sessions registry）
class VoiceSession:
    """一次实时语音会话（由 voice.py WS 端点创建驱动）。

    send：下行消息回调（dict，经 voice.py 的 sender queue 串行下发）
    """

    ctx: AuthContext
    agent: object
    send: SendFn
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    closed: bool = False

    # 内部状态（init 后由 start() 建立）
    _state: str = LISTENING
    _state_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _asr: Optional[AsrStream] = None
    _tts: Optional[TtsStream] = None
    _turn_task: Optional[asyncio.Task] = None
    _watchdog_task: Optional[asyncio.Task] = None
    _tts_seq: itertools.count = field(default_factory=lambda: itertools.count(1), repr=False)
    _asr_rebuild_count: int = 0
    _tts_last_feed_ts: float = 0.0
    _turn_gen: int = 0  # turn 代际：barge-in 自增，使旧 turn 在飞行发送立即失效
    _active_message_id: Optional[str] = None  # 当前 turn 的 message_id（interrupted 回传）
    # 前端缓冲播完的时刻估计（monotonic）。后端「tts-chunk 全部下发」≠「前端
    # 播完」（下发远快于实时，浏览器 AudioContext 有排队缓冲），turn 收尾后
    # state 已回 LISTENING 的窗口期内，barge-in 仍需发 interrupted 冲刷播放
    _tts_playback_deadline: Optional[float] = None
    # 本 turn 已喂 TTS 文本的归一化滚动缓冲（回声防御比对源；下个 turn 开头清空）
    _tts_fed_norm: str = ""
    _done: asyncio.Event = field(default_factory=asyncio.Event)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def done(self) -> asyncio.Event:
        """会话终结信号（voice.py 的 receive 循环等待它做清理）。"""
        return self._done

    async def start(self) -> None:
        """启动 ASR 并进入 LISTENING。失败抛 AsrError（端点转 error 消息）。"""
        self._asr = self._create_asr()
        await self._asr.start()
        await self._send_state(LISTENING)

    async def handle_audio(self, pcm: bytes) -> None:
        """上行音频分派：三态均喂 ASR。

        LISTENING/SPEAKING 供断句与 barge-in 判定；THINKING 也喂（思考中
        说话 = 打断改口，否则用户在 agent 思考期间说的话会被整段丢弃，
        等 SPEAKING 开始后已无音频可触发打断）。
        """
        if self.closed or self._asr is None:
            return
        await self._asr.send(pcm)

    async def handle_stop(self) -> None:
        """客户端主动结束：干净关闭（等待收尾，不发 interrupted）。"""
        await self.close()

    async def interrupt(self) -> None:
        """手动打断当前播报/思考（session-control interrupt 入口；幂等）。

        ASR/AEC 物理层失败时的确定性兜底；LISTENING 态经播放窗口自分流
        （窗口内冲刷前端残留播放，窗口外 no-op）。
        """
        if self.closed:
            return
        logger.info("[voice] manual interrupt requested")
        await self._barge_in()

    async def close(self) -> None:
        """终结会话（幂等）：取消 turn/watchdog，收尾 ASR 与 TTS。"""
        if self.closed:
            return
        self.closed = True
        for t in (self._turn_task, self._watchdog_task):
            if t is not None and not t.done():
                t.cancel()
        if self._tts is not None and not self._tts.finished:
            await self._cancel_tts_guarded()
        if self._asr is not None:
            await self._asr.cancel()
        self._done.set()

    async def _cancel_tts_guarded(self) -> None:
        """tts.cancel 带硬超时：SDK streaming_cancel 在 executor 线程收尾 wss，
        极端时长时间不返回——超时放弃等待，不让会话收尾/打断流程卡死。"""
        try:
            await asyncio.wait_for(self._tts.cancel(), timeout=_TTS_CANCEL_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            logger.warning("[voice] tts cancel timeout (%.1fs), abandoning segment", _TTS_CANCEL_TIMEOUT_SEC)

    # ------------------------------------------------------------------
    # ASR 回调（consumer task 在本 loop 内调用）
    # ------------------------------------------------------------------
    def _create_asr(self) -> AsrStream:
        return AsrStream(
            on_partial=self._on_asr_partial,
            on_final=self._on_asr_final,
            on_error=self._on_asr_error,
        )

    def _is_echo(self, text: str) -> bool:
        """回声判定：ASR 文本命中本 turn 已喂 TTS 的内容（AEC 消除不完全时，
        TTS 播报会被识别回来，误触 barge-in / 误开新 turn）。

        最小长度门槛：短输入（如单字「停」）是长播报文本子串的概率极高，
        无门槛会误吞用户打断语；真回声片段 ≥ voice_echo_min_chars 才判定。
        """
        if not settings.voice_echo_guard_enabled:
            return False
        norm = _norm_text(text)
        if len(norm) < settings.voice_echo_min_chars:
            return False
        return norm in self._tts_fed_norm
    # 用于通过websocket发送给前端，来显示识别到的部分字幕
    async def _on_asr_partial(self, text: str) -> None:
        if self.closed:
            return
        if self._is_echo(text):
            # 回声：不发字幕（噪声）、不参与 barge-in 判定
            logger.info("[voice] echo-guard suppressed partial: %r", text)
            return
        await self.send({"type": "asr-partial", "text": text})
        # barge-in：用户开口（有效字数达到阈值）。SPEAKING/THINKING 全量打断；
        # LISTENING 播放窗口内冲刷前端残留播放
        units = self._barge_in_units(text)
        if self._state in (SPEAKING, THINKING):
            # INFO 而非 DEBUG：voice logger 落 root（INFO），DEBUG 不输出——
            # 间歇性打断问题靠这行定位（ASR 收到什么/判定结果）
            logger.info(
                "[voice] barge-in check: state=%s units=%d threshold=%d text=%r",
                self._state, units, settings.voice_barge_in_min_chars, text,
            )
            if units >= settings.voice_barge_in_min_chars:
                await self._barge_in()
        elif units >= settings.voice_barge_in_min_chars:
            # LISTENING 间隙：turn 已收尾但前端可能在播残留缓冲（echo partial
            # 已被上方 _is_echo 拦截，到达这里的都是真实用户语音）
            logger.info(
                "[voice] playback flush check: units=%d threshold=%d text=%r",
                units, settings.voice_barge_in_min_chars, text,
            )
            await self._barge_in()

    async def _on_asr_final(self, text: str) -> None:
        if self.closed:
            return
        if self._is_echo(text):
            # 回声终稿：不广播、不打断、更不得当作用户新提问开 turn
            # （否则 agent 会「自问自答」，AEC 差的外放场景高发）
            logger.info("[voice] echo-guard suppressed final: %r", text)
            return
        # 打断/冲刷必须先于 asr-final 下发：前端收到 asr-final 即建新 turn 占位
        # 符，若 interrupted 后到会误杀占位符（voiceStreamingIdx=-1），新 turn 的
        # agent-chunk 全被前端丢弃。SPEAKING/THINKING 全量打断；LISTENING 播放
        # 窗口内冲刷残留播放、窗口外 no-op——_barge_in 内部按状态自分流
        await self._barge_in()
        await self.send({"type": "asr-final", "text": text})
        if self._state != LISTENING or self.closed:
            return
        self._turn_task = asyncio.create_task(
            self._agent_turn(text), name=f"voice-turn-{self.session_id[:8]}"
        )

    async def _on_asr_error(self, exc: AsrError) -> None:
        if self.closed:
            return
        logger.warning("[voice] asr error (rebuild=%d): %s", self._asr_rebuild_count, exc)
        if self._asr_rebuild_count >= 1:
            # 二次失败终结会话（避免无限重建循环）
            await self.send({
                "type": "error", "code": "asr_error",
                "message": f"语音识别持续异常：{exc}", "fatal": True,
            })
            await self.close()
            return
        self._asr_rebuild_count += 1
        if self._asr is not None:
            await self._asr.cancel()
        try:
            self._asr = self._create_asr()
            await self._asr.start()
        except AsrError as e:
            await self.send({
                "type": "error", "code": "asr_error",
                "message": f"语音识别重建失败：{e}", "fatal": True,
            })
            await self.close()

    @staticmethod
    def _barge_in_units(text: str) -> int:
        """有效字数：CJK 逐字 + 英文逐字母（过滤标点/空白/噪声，防呼吸声误触发）。"""
        return len(_BARGE_IN_UNIT_RE.findall(text))

    # ------------------------------------------------------------------
    # barge-in
    # ------------------------------------------------------------------
    async def _barge_in(self) -> None:
        flush_only = False
        async with self._state_lock:
            if self.closed:
                return
            if self._state == LISTENING:
                # turn 已收尾（全部 tts-chunk 已下发、state 已回 LISTENING）但
                # 前端缓冲可能尚未播完：播放窗口内仍发 interrupted 冲刷前端
                # 播放（此时无在飞任务可取消，仅冲刷）；过期则无事可做
                if (
                    self._active_message_id is None
                    or self._tts_playback_deadline is None
                    or time.monotonic() >= self._tts_playback_deadline
                ):
                    return
                interrupted_turn_id = self._active_message_id
                # 锁内先清再发：并发重复调用天然 no-op（幂等）
                self._active_message_id = None
                self._tts_playback_deadline = None
                flush_only = True
            elif self._state in (SPEAKING, THINKING):
                self._state = LISTENING
                # 代际失效必须在锁内、cancel 之前：使旧 turn 在飞行的发送立即作废
                self._turn_gen += 1
                interrupted_turn_id = self._active_message_id
            else:
                return
        # turn_id 可能为 None（THINKING 期打断、首句未产出），前端自然忽略
        await self.send({"type": "interrupted", "turn_id": interrupted_turn_id})
        if flush_only:
            logger.info(
                "[voice] playback flush: turn_id=%s", interrupted_turn_id,
            )
            return
        self._active_message_id = None
        self._tts_playback_deadline = None  # 全量打断后前端 player 已停，窗口作废
        # 先取消 agent turn（截断文本与 TTS 喂入），再取消 TTS 剩余合成
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()
        if self._tts is not None and not self._tts.finished:
            await self._cancel_tts_guarded()
        await self._send_state(LISTENING, reason="barge-in")

    # ------------------------------------------------------------------
    # agent turn（stream_chat 复用 + 切句喂 TTS）
    # ------------------------------------------------------------------
    async def _agent_turn(self, user_text: str) -> None:
        """一轮问答：THINKING → 流式转发 + TTS → SPEAKING → 收尾回 LISTENING。"""
        async with self._state_lock:
            if self._state != LISTENING or self.closed:
                raise StateError(f"turn started in state={self._state}")
            self._state = THINKING
            # 锁内捕获本 turn 代际：此后任何 barge-in 自增 gen 都会让本 turn
            # 的发送路径（agent-chunk / tts-chunk / finally 状态回写）失效
            gen = self._turn_gen
        await self._send_state(THINKING)

        message_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        self._active_message_id = message_id  # barge-in 时经 interrupted 回传前端
        splitter = SentenceSplitter()
        self._tts = None
        self._tts_fed_norm = ""  # 回声防御缓冲随新 turn 重置
        self._tts_playback_deadline = None  # 播放窗口随新 turn 重新起算
        self._tts_last_feed_ts = time.monotonic()
        self._watchdog_task = asyncio.create_task(
            self._tts_watchdog(), name=f"voice-tts-wd-{self.session_id[:8]}"
        )
        tts_degraded = False

        try:
            req = ChatCompletionRequest(
                model=settings.default_model,
                messages=[ChatMessage(role="user", content=user_text)],
                stream=True,
            )
            # thread_id 与前端打字链路一致（= user_id）：语音消息自动进同一
            # 会话历史（stream_chat 内部 _deferred_persist 落库，可回放）
            thread_id = str(self.ctx.user_id)
            async for raw in stream_chat(self.agent, get_llm_no_thinking(), req, thread_id, self.ctx):
                for payload in self._parse_sse(raw):
                    if payload is None:
                        continue
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                        choice = (chunk.get("choices") or [{}])[0]
                    except (json.JSONDecodeError, IndexError):
                        continue
                    delta = choice.get("delta") or {}
                    # gen 校验：cancel 传播窗口内的旧 turn 不再发（随后
                    # CancelledError 会终止循环，此处只堵窗口期）
                    if gen != self._turn_gen:
                        return
                    await self.send({"type": "agent-chunk", "message_id": message_id, "delta": delta})
                    content = delta.get("content") or ""
                    if content:
                        for sentence in splitter.feed(content):
                            degraded = await self._tts_feed(message_id, sentence, gen)
                            tts_degraded = tts_degraded or degraded

            # flush 尾句
            rest = splitter.flush()
            if rest:
                degraded = await self._tts_feed(message_id, rest, gen)
                tts_degraded = tts_degraded or degraded

            if gen != self._turn_gen:
                return
            await self.send({"type": "agent-done", "message_id": message_id, "finish_reason": "stop"})
            if self._tts is not None and not self._tts.finished:
                await self._tts.finish()
            if self._tts is not None:
                await self.send({"type": "tts-end", "message_id": message_id})
        except asyncio.CancelledError:
            # barge-in / 会话关闭：turn 中断不落库（stream_chat 的
            # _deferred_persist 在流末尾，generator 被 cancel 时不执行——
            # 被打断的半截对话不留历史，符合预期）
            raise
        except Exception as e:
            logger.exception("[voice] agent turn failed")
            await self.send({
                "type": "error", "code": "agent_error",
                "message": f"回答失败：{e}", "fatal": False,
            })
            if self._tts is not None and not self._tts.finished:
                await self._tts.cancel()
        finally:
            if self._watchdog_task is not None and not self._watchdog_task.done():
                self._watchdog_task.cancel()
            # gen 不匹配 = 已被 barge-in 打断且新 turn 可能已开：旧 turn 不得
            # 回写状态 / 清 _turn_task 引用（那会取消不了新 turn）/ 发多余
            # state。不能用 return（finally 中 return 会吞 CancelledError）
            if gen == self._turn_gen:
                async with self._state_lock:
                    # barge-in 已抢先转 LISTENING（或已关闭）时不覆盖
                    if self._state in (THINKING, SPEAKING) and not self.closed:
                        self._state = LISTENING
                if not self.closed:
                    await self._send_state(
                        LISTENING, reason="tts-degraded" if tts_degraded else None
                    )
                self._turn_task = None

    async def _tts_feed(self, message_id: str, sentence: str, gen: int) -> bool:
        """喂一句给 TTS；返回是否触发降级（True=TTS 已失败，纯文本模式）。"""
        if self.closed or gen != self._turn_gen:
            return True
        # 段管理：无实例 / 上一段已 finish（watchdog 收尾）→ 新开
        if self._tts is None or self._tts.finished:
            tts = TtsStream(
                on_audio=self._make_tts_audio_sender(message_id, gen),
                on_error=self._on_tts_error,
            )
            try:
                await tts.start()
            except Exception:
                logger.exception("[voice] tts start failed, degrading to text-only")
                return True
            self._tts = tts
            # 首句产出即开始播报（降首响； THINKING → SPEAKING）
            async with self._state_lock:
                if self._state == THINKING:
                    self._state = SPEAKING
                    await self._send_state(SPEAKING)
        self._tts_last_feed_ts = time.monotonic()
        try:
            await self._tts.feed_text(sentence)
        except Exception:
            logger.exception("[voice] tts feed failed, degrading to text-only")
            await self._tts.cancel()
            return True
        # 记入回声比对缓冲（ASR 若把这段播报识别回来，可判为回声拦截）
        self._tts_fed_norm = (self._tts_fed_norm + _norm_text(sentence))[-_ECHO_BUFFER_MAX:]
        return False

    def _make_tts_audio_sender(self, message_id: str, gen: int) -> Callable[[bytes], Awaitable[None]]:
        async def _send_audio(pcm: bytes) -> None:
            # gen 在闭包创建时捕获（执行时读 self._turn_gen 永远是当前值，
            # 无法失效）。cancel 传播窗口内 TtsStream consumer 残留的
            # on_audio 到达这里即被丢弃，不再入 sender queue
            if self.closed or gen != self._turn_gen:
                return
            if pcm:
                # 播放窗口累加（不是 max(now+dur)：下发远快于实时，max 只覆盖
                # 最后一片的时长——60s 音频若 2s 发完，窗口会严重偏短）。
                # 24kHz s16le = 48000 字节/秒。读改写在无 await 的同步段内完成，
                # asyncio 不可能被抢占，无需加锁
                dur = len(pcm) / 48000.0
                now = time.monotonic()
                if self._tts_playback_deadline is None or self._tts_playback_deadline < now:
                    self._tts_playback_deadline = now + dur + _TTS_PLAYBACK_TAIL_SEC
                else:
                    self._tts_playback_deadline += dur
            await self.send({
                "type": "tts-chunk",
                "message_id": message_id,
                "seq": next(self._tts_seq),
                "data": base64.b64encode(pcm).decode("ascii"),
            })

        return _send_audio

    async def _on_tts_error(self, exc: Exception) -> None:
        # TTS 失败降级：文本显示不受影响，剩余句不再合成（feed 端检测 finished）
        logger.warning("[voice] tts error (degraded): %s", exc)
        await self.send({
            "type": "error", "code": "tts_error",
            "message": "语音播报暂不可用，已切换为纯文本", "fatal": False,
        })

    async def _tts_watchdog(self) -> None:
        """TTS 段空闲看门狗：喂句间隔将超 DashScope 23s 限制时收尾当前段。

        收尾后下一句由 _tts_feed 新开实例（seq 全局连续，前端无感）。
        """
        try:
            while not self.closed:
                await asyncio.sleep(_WATCHDOG_INTERVAL_SEC)
                tts = self._tts
                if (
                    tts is not None
                    and not tts.finished
                    and time.monotonic() - self._tts_last_feed_ts > _TTS_FEED_GAP_SEC
                ):
                    logger.debug("[voice] tts watchdog: finishing idle segment")
                    await tts.finish()
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_sse(raw: str) -> list[str]:
        """stream_chat yield 的 SSE 行 → data payload 列表（含 '[DONE]' 哨兵）。"""
        out: list[str] = []
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data: "):
                out.append(line[len("data: "):])
        return out

    async def _send_state(self, state: str, reason: Optional[str] = None) -> None:
        msg: dict = {"type": "state", "state": state}
        if reason:
            msg["reason"] = reason
        await self.send(msg)
