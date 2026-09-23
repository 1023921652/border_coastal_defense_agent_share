"""实时语音对话子包：流式 ASR / TTS 封装 + 会话状态机。

对外导出：
- VoiceSession / SentenceSplitter：核心编排（voice.py 端点驱动）
- voice_shutdown()：lifespan 关闭段调用，终结全部活跃会话
"""
from __future__ import annotations

import asyncio
import logging

from app.agent.voice.exceptions import (
    AsrError,
    SessionConflictError,
    StateError,
    TtsError,
    VoiceError,
)
from app.agent.voice.session import LISTENING, SPEAKING, THINKING, SentenceSplitter, VoiceSession

logger = logging.getLogger("voice")

__all__ = [
    "AsrError",
    "TtsError",
    "VoiceError",
    "SessionConflictError",
    "StateError",
    "VoiceSession",
    "SentenceSplitter",
    "LISTENING",
    "THINKING",
    "SPEAKING",
    "register_session",
    "unregister_session",
    "voice_shutdown",
]

# 进程内活跃会话注册表（lifespan 关闭时批量终结；与 Redis 互斥信号量正交）
_active_sessions: set[VoiceSession] = set()


def register_session(session: VoiceSession) -> None:
    _active_sessions.add(session)


def unregister_session(session: VoiceSession) -> None:
    _active_sessions.discard(session)


async def voice_shutdown(timeout_sec: float = 5.0) -> None:
    """lifespan 关闭段：终结全部活跃语音会话（总预算 timeout_sec）。"""
    sessions = list(_active_sessions)
    if not sessions:
        return
    logger.info("[voice] shutting down %d active session(s)", len(sessions))
    try:
        await asyncio.wait_for(
            asyncio.gather(*(s.close() for s in sessions), return_exceptions=True),
            timeout=timeout_sec,
        )
    except asyncio.TimeoutError:
        logger.warning("[voice] shutdown timeout with %d session(s) left", len(_active_sessions))
    _active_sessions.clear()
