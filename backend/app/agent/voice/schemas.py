"""WS 语音会话消息协议（Pydantic 模型）。

帧格式：单 WebSocket 全 JSON + base64 音频。
- 上行（C→S）：audio-chunk / session-control / ping
- 下行（S→C）：session-ready / asr-partial / asr-final / state / agent-chunk /
  agent-done / tts-chunk / tts-end / interrupted / error

音频规格：
- 上行 ASR：16kHz s16le mono PCM，约 100ms/3200B 一包
- 下行 TTS：24kHz s16le mono PCM（AudioFormat.PCM_24000HZ_MONO_16BIT）
"""
from __future__ import annotations

import time
from typing import Literal, Optional

from pydantic import BaseModel, Field


def now_ts() -> int:
    """消息信封时间戳（毫秒）。"""
    return int(time.time() * 1000)


# ==========================================
# 上行（客户端 → 服务端）
# ==========================================
class AudioChunkIn(BaseModel):
    type: Literal["audio-chunk"]
    data: str = Field(..., description="base64 编码的 16kHz s16le mono PCM，约 100ms 一包")


class SessionControlIn(BaseModel):
    type: Literal["session-control"]
    action: Literal["stop", "interrupt"]
    # interrupt：手动打断请求（服务端取消当前 turn + TTS；前端已乐观本地停播）


class PingIn(BaseModel):
    type: Literal["ping"]


# ==========================================
# 下行（服务端 → 客户端）
# ==========================================
VoiceState = Literal["listening", "thinking", "speaking"]


class SessionReadyOut(BaseModel):
    type: Literal["session-ready"] = "session-ready"
    ts: int = Field(default_factory=now_ts)
    session_id: str
    voice: str
    state: VoiceState = "listening"


class AsrPartialOut(BaseModel):
    type: Literal["asr-partial"] = "asr-partial"
    ts: int = Field(default_factory=now_ts)
    text: str
    sentence_id: int = 1


class AsrFinalOut(BaseModel):
    type: Literal["asr-final"] = "asr-final"
    ts: int = Field(default_factory=now_ts)
    text: str
    sentence_id: int = 1


class StateOut(BaseModel):
    type: Literal["state"] = "state"
    ts: int = Field(default_factory=now_ts)
    state: VoiceState
    reason: Optional[str] = None  # 如 "barge-in" / "tts-degraded" / "timeout"


class AgentChunkOut(BaseModel):
    """agent 文本增量。delta 结构与 /v1/chat/completions SSE chunk 的
    choices[0].delta 对齐（content / tool_status / role），前端复用
    onStreamChunk 的解析逻辑。"""

    type: Literal["agent-chunk"] = "agent-chunk"
    ts: int = Field(default_factory=now_ts)
    message_id: str
    delta: dict


class AgentDoneOut(BaseModel):
    type: Literal["agent-done"] = "agent-done"
    ts: int = Field(default_factory=now_ts)
    message_id: str
    finish_reason: Optional[str] = "stop"


class TtsChunkOut(BaseModel):
    type: Literal["tts-chunk"] = "tts-chunk"
    ts: int = Field(default_factory=now_ts)
    message_id: str
    seq: int  # 会话内全局自增（跨 TTS 段连续），前端按 seq 排队播放
    data: str  # base64 PCM 24kHz s16le mono


class TtsEndOut(BaseModel):
    type: Literal["tts-end"] = "tts-end"
    ts: int = Field(default_factory=now_ts)
    message_id: str


class InterruptedOut(BaseModel):
    """服务端确认 barge-in / 手动打断：剩余 TTS 已取消，前端立即停止播放。"""

    type: Literal["interrupted"] = "interrupted"
    ts: int = Field(default_factory=now_ts)
    turn_id: Optional[str] = None  # 被打断 turn 的 message_id（前端拒收迟到分片）


class ErrorOut(BaseModel):
    type: Literal["error"] = "error"
    ts: int = Field(default_factory=now_ts)
    code: Literal[
        "auth_failed", "session_busy", "quota_exceeded",
        "asr_error", "tts_error", "agent_error", "timeout", "internal",
    ]
    message: str
    fatal: bool = True  # fatal=True 时前端必须终止会话


# 上行消息联合（voice.py 接收循环按 type 判别后二次校验）
CLIENT_TYPES = frozenset({"audio-chunk", "session-control", "ping"})
