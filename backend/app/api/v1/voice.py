"""实时语音对话 WebSocket 端点（/api/v3/voice/session）。

链路：浏览器 AudioWorklet 16k PCM → WS audio-chunk → AsrStream（DashScope
流式 ASR）→ 断句 → stream_chat（复用 /v1/chat/completions 管线）→ 文本
经 agent-chunk 下发 + 切句喂 TtsStream → tts-chunk（24k PCM）下行播放。

横切关注点：
- 认证：浏览器 WS 无法带 Authorization header → query param ?token=，
  复用 build_auth_context_from_token（与 HTTP Bearer 同一校验链）
- 单会话互斥：Redis SET NX（value=会话 uuid，Lua 比对释放，防 TTL 过期后
  误删他人 key）；Redis 不可达降级进程内 set
- 并发上限：进程级 Semaphore（voice_max_concurrent_sessions）
- 下行串行化：所有下行消息经 asyncio.Queue + 单一 sender task，保证
  tts-chunk seq 与 state 消息顺序
- 会话时长：min(voice_max_session_duration_sec, token 剩余寿命) 硬超时
- 心跳：receive 60s 无消息视为死连接（前端 30s ping 保活）
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, WebSocketException

from app.agent.voice import VoiceSession, register_session, unregister_session
from app.agent.voice.schemas import CLIENT_TYPES
from app.auth.deps import AuthContext, build_auth_context_from_token
from app.core.config import settings
from app.db.redis.clients import str_redis_client

logger = logging.getLogger("voice")

router = APIRouter(tags=["voice"])

# 进程级并发闸（与 concurrency.py 的 Semaphore 模式一致）
VOICE_SESSION_SEMAPHORE = asyncio.Semaphore(settings.voice_max_concurrent_sessions)

# WS 关闭码（4xxx 应用层自定义段）
_CLOSE_AUTH_FAILED = 4401
_CLOSE_SESSION_BUSY = 4409
_CLOSE_QUOTA = 4429

# 互斥信号量释放：value 比对一致才删（Lua 原子，防 TTL 过期后误删他人的 key）
_RELEASE_SEM_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then return redis.call('del', KEYS[1]) else return 0 end"
)

# receive 循环空闲上限（前端 30s ping，两倍冗余）
_RECEIVE_IDLE_TIMEOUT_SEC = 60.0


async def get_ws_ctx(websocket: WebSocket) -> AuthContext:
    """WS 认证依赖：query token → 完整校验链（HTTP 与 WS 单一事实源）。

    做成 Depends 保留 dependency_overrides 可测性。
    """
    token = websocket.query_params.get("token")
    if not token:
        raise WebSocketException(code=_CLOSE_AUTH_FAILED, reason="missing token")
    try:
        return await build_auth_context_from_token(token)
    except Exception:
        raise WebSocketException(code=_CLOSE_AUTH_FAILED, reason="invalid token")


async def _send_error_and_close(
    websocket: WebSocket, code: str, message: str, close_code: int
) -> None:
    """accept 后发一条 fatal error 并关闭（握手前失败场景统一走这里）。"""
    try:
        await websocket.accept()
        await websocket.send_text(json.dumps({
            "type": "error", "code": code, "message": message, "fatal": True,
        }, ensure_ascii=False))
        await websocket.close(code=close_code)
    except Exception:  # noqa: BLE001 客户端可能已断开
        pass


async def _acquire_sem(ctx: AuthContext, token_val: str, ttl_sec: int) -> bool:
    """单用户单会话互斥。Redis 不可达时降级进程内 set（同 pod 仍互斥）。"""
    key = f"voice:session_sem:{ctx.tenant_id}:{ctx.user_id}"
    try:
        return bool(await str_redis_client.set(key, token_val, ex=ttl_sec, nx=True))
    except Exception:
        logger.warning("[voice] redis unavailable, fallback to in-process mutex", exc_info=True)
        return await _inprocess_sem_add(key, token_val)


async def _release_sem(ctx: AuthContext, token_val: str) -> None:
    key = f"voice:session_sem:{ctx.tenant_id}:{ctx.user_id}"
    try:
        await str_redis_client.eval(_RELEASE_SEM_LUA, 1, key, token_val)
    except Exception:
        logger.debug("[voice] sem release error", exc_info=True)
    _inprocess_sem_remove(key, token_val)


# ---- 进程内降级互斥（Redis 故障时兜底；value 比对同款语义） ----
_inprocess_sems: dict[str, str] = {}
_inprocess_lock = asyncio.Lock()


async def _inprocess_sem_add(key: str, token_val: str) -> bool:
    async with _inprocess_lock:
        if key in _inprocess_sems:
            return False
        _inprocess_sems[key] = token_val
        return True


def _inprocess_sem_remove(key: str, token_val: str) -> None:
    # 不加锁（dict 赋值/删除在单线程 event loop 内原子）
    if _inprocess_sems.get(key) == token_val:
        _inprocess_sems.pop(key, None)


@router.websocket("/api/v3/voice/session")
async def voice_session_ws(
    websocket: WebSocket,
    ctx: AuthContext = Depends(get_ws_ctx),
) -> None:
    agent = getattr(websocket.app.state, "agent", None)
    if agent is None:
        await _send_error_and_close(
            websocket, "internal", "Agent 未就绪，请稍后重试", 1013
        )
        return

    if VOICE_SESSION_SEMAPHORE.locked():
        # quota_exceeded配额超限
        await _send_error_and_close(
            websocket, "quota_exceeded", "语音并发已达上限，请稍后重试", _CLOSE_QUOTA
        )
        return

    # 会话时长：硬上限与 token 剩余寿命取小（token 过期后无法再校验，提前收）
    ttl_sec = min(
        settings.voice_max_session_duration_sec,
        max(60, int(ctx.exp - time.time()) + 30),
    )
    sem_token = uuid.uuid4().hex
    # 同一用户同一时间只能使用一个实时语音
    if not await _acquire_sem(ctx, sem_token, ttl_sec):
        await _send_error_and_close(
            websocket, "session_busy",
            "已有进行中的语音会话（可能来自其他窗口）", _CLOSE_SESSION_BUSY,
        )
        return
    # 进程级别并发限制
    async with VOICE_SESSION_SEMAPHORE:
        # websocket.accept() 是 WebSocket 握手的完成动作——完成 HTTP 到 WebSocket 的协议升级（101 Switching
        #   Protocols）。在此调用之前，端点虽被触发但连接未真正建立，还不能 send_text / receive。
        await websocket.accept()

        # ---- 下行发送侧：单一 sender task 串行化（保证 seq / state 顺序） ----
        send_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()

        async def _sender() -> None:
            while True:
                msg = await send_queue.get()
                if msg is None:
                    return
                await websocket.send_text(json.dumps(msg, ensure_ascii=False))

        sender_task = asyncio.create_task(_sender(), name="voice-ws-sender")
        session = VoiceSession(
            ctx=ctx, agent=agent, send=send_queue.put, session_id=sem_token
        )
        register_session(session)

        async def _send(msg: dict) -> None:
            send_queue.put_nowait(msg)

        # ---- 会话硬超时定时器 ----
        timeout_task = asyncio.create_task(_session_timer(session, ttl_sec))

        logger.info(
            "[voice] session started eid=%s uid=%s session=%s",
            ctx.tenant_id, ctx.user_id, session.session_id[:8],
        )
        error_message: Optional[dict] = None
        try:
            # 协议约定 session-ready 必须是首条下行消息，session.start 内的
            # state(listening) 随后；start 失败由下方 except 转 error
            await _send({
                "type": "session-ready",
                "session_id": session.session_id,
                "voice": settings.voice_tts_voice,
                "state": "listening",
            })
            await session.start()

            # ---- 接收循环 ----
            while not session.closed:
                try:
                    raw = await asyncio.wait_for(
                        websocket.receive_text(), timeout=_RECEIVE_IDLE_TIMEOUT_SEC
                    )
                except asyncio.TimeoutError:
                    logger.info("[voice] receive idle timeout, closing session")
                    break
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                mtype = msg.get("type")
                if mtype not in CLIENT_TYPES:
                    continue
                if mtype == "audio-chunk":
                    try:
                        pcm = base64.b64decode(msg.get("data", ""))
                    except (ValueError, TypeError):
                        continue
                    await session.handle_audio(pcm)
                elif mtype == "session-control":
                    if msg.get("action") == "stop":
                        break
                    if msg.get("action") == "interrupt":
                        # 手动打断当前播报/思考（ASR/AEC 失败时的确定性兜底；
                        # 前端已乐观本地停播，此处服务端取消 turn + TTS）
                        await session.interrupt()
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.exception("[voice] session loop error")
            error_message = {
                "type": "error", "code": "internal",
                "message": "语音会话内部错误", "fatal": True,
            }
        finally:
            timeout_task.cancel()
            await session.close()
            unregister_session(session)
            if error_message is not None:
                send_queue.put_nowait(error_message)
            # 哨兵 flush sender 队列后退出，再关 WS
            send_queue.put_nowait(None)
            try:
                await asyncio.wait_for(sender_task, timeout=5.0)
            except asyncio.TimeoutError:
                sender_task.cancel()
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001 客户端可能已断开
                pass
            await _release_sem(ctx, sem_token)
            logger.info(
                "[voice] session closed eid=%s uid=%s session=%s",
                ctx.tenant_id, ctx.user_id, session.session_id[:8],
            )


async def _session_timer(session: VoiceSession, ttl_sec: int) -> None:
    """会话硬超时：到点发 timeout error 并终结（前端提示会话结束）。"""
    await asyncio.sleep(ttl_sec)
    if not session.closed:
        await session.send({
            "type": "error", "code": "timeout",
            "message": "语音会话已达最长时长，请重新开启", "fatal": True,
        })
        await session.close()
