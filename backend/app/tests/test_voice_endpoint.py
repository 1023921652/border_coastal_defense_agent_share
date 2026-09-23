"""WS 端点 /api/v3/voice/session 测试（TestClient 同步 WS，替身 ASR 不连 dashscope）。

覆盖：无 token / 垃圾 token / wrong type 4401；session-ready 首条下行；
session_busy 互斥；quota_exceeded；Redis 故障降级进程内互斥；session-control
stop 正常关闭；audio-chunk 分派与畸形消息容错。

Redis 说明：全局 str_redis_client 的连接池绑定首个使用它的 event loop
（其它测试文件在 session loop），TestClient 端点跑在独立 portal loop——
为避免跨 loop 复用，这里 monkeypatch 独立 client（新连接池，惰性绑定
portal loop），占 key / 清 key 一律经 client.portal.call 在同一 loop 执行。
"""
from __future__ import annotations

import asyncio
import base64
import json
import time

import jwt as pyjwt
import pytest
import redis.asyncio as redis
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.v1 import voice as voice_api
from app.api.v1.voice import get_ws_ctx
from app.agent.voice import session as session_mod
from app.auth.deps import AuthContext
from app.core.config import settings
from app.main import app

SEM_KEY = "voice:session_sem:11:101"


def _ctx() -> AuthContext:
    return AuthContext(
        user_id=101, tenant_id=11, roles=["owner"], scopes=["*"],
        jti="test-jti", exp=int(time.time()) + 3600,
    )


class FakeAsrStream:
    def __init__(self, *, on_partial, on_final, on_error=None):
        pass

    async def start(self):
        pass

    async def send(self, pcm):
        pass

    async def stop(self):
        pass

    async def cancel(self):
        pass


@pytest.fixture()
def client(monkeypatch):
    """替身 ASR + 独立 Redis + 假 agent 单例 + ctx override。"""
    test_redis = redis.Redis(
        host=settings.redis_host, port=settings.redis_port,
        db=settings.redis_db, decode_responses=True,
    )
    monkeypatch.setattr(session_mod, "AsrStream", FakeAsrStream)
    monkeypatch.setattr(voice_api, "str_redis_client", test_redis)
    app.dependency_overrides[get_ws_ctx] = lambda: _ctx()
    app.state.agent = object()
    with TestClient(app) as c:
        c.portal.call(lambda: test_redis.delete(SEM_KEY))  # type: ignore[attr-defined]
        yield c
        c.portal.call(test_redis.aclose)  # type: ignore[attr-defined]
    app.dependency_overrides.clear()


def test_missing_token_rejected():
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect("/api/v3/voice/session"):
                pass
    assert ei.value.code == 4401


def test_invalid_token_rejected():
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect("/api/v3/voice/session?token=not-a-jwt"):
                pass
    assert ei.value.code == 4401


def test_wrong_token_type_rejected():
    # 签名合法但 type=refresh 的 token → 4401（wrong_token_type 分支）
    payload = {
        "sub": "101", "tenant_id": 11, "type": "refresh",
        "roles": [], "scopes": [], "jti": "j", "exp": int(time.time()) + 600,
        "iat": int(time.time()),
    }
    token = pyjwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect(f"/api/v3/voice/session?token={token}"):
                pass
    assert ei.value.code == 4401


def test_session_ready_and_clean_stop(client):
    with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
        ready = ws.receive_json()
        # 协议约定：session-ready 必须是首条下行
        assert ready["type"] == "session-ready"
        assert ready["state"] == "listening"
        assert ready["voice"] == settings.voice_tts_voice
        state = ws.receive_json()
        assert state["type"] == "state" and state["state"] == "listening"
        ws.send_text(json.dumps({"type": "session-control", "action": "stop"}))
        # 服务端 break → close：receive 触发 disconnect
        with pytest.raises(WebSocketDisconnect) as ei:
            ws.receive_json()
        assert ei.value.code == 1000


def test_session_busy_rejected(client):
    async def _occupy():
        await voice_api.str_redis_client.set(
            SEM_KEY, "someone-else", ex=60, nx=True
        )

    client.portal.call(_occupy)  # type: ignore[attr-defined]
    try:
        with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["code"] == "session_busy" and err["fatal"]
            with pytest.raises(WebSocketDisconnect) as ei:
                ws.receive_json()
            assert ei.value.code == 4409
    finally:
        client.portal.call(lambda: voice_api.str_redis_client.delete(SEM_KEY))  # type: ignore[attr-defined]


def test_quota_exceeded(client, monkeypatch):
    monkeypatch.setattr(voice_api, "VOICE_SESSION_SEMAPHORE", asyncio.Semaphore(0))
    with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
        err = ws.receive_json()
        assert err["code"] == "quota_exceeded" and err["fatal"]
        with pytest.raises(WebSocketDisconnect) as ei:
            ws.receive_json()
        assert ei.value.code == 4429


def test_redis_down_falls_back_to_inprocess(client, monkeypatch):
    """Redis set 抛异常 → 降级进程内互斥，连接仍成功。"""

    class BrokenRedis:
        async def set(self, *a, **kw):
            raise ConnectionError("redis down")

        async def eval(self, *a, **kw):
            raise ConnectionError("redis down")

    monkeypatch.setattr(voice_api, "str_redis_client", BrokenRedis())
    with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session-ready"
        ws.receive_json()  # state(listening)
        ws.send_text(json.dumps({"type": "session-control", "action": "stop"}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    # 进程内互斥已释放（value 比对删除），可再连
    with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
        assert ws.receive_json()["type"] == "session-ready"


def test_audio_chunk_dispatched_to_session(client, monkeypatch):
    """audio-chunk → session.handle_audio（经 FakeAsrStream.send 落地）。"""

    received: list[bytes] = []

    class RecordingAsr(FakeAsrStream):
        async def send(self, pcm):
            received.append(pcm)

    monkeypatch.setattr(session_mod, "AsrStream", RecordingAsr)

    with client.websocket_connect("/api/v3/voice/session?token=x") as ws:
        ws.receive_json()  # session-ready
        ws.receive_json()  # state(listening)
        ws.send_text(json.dumps({
            "type": "audio-chunk",
            "data": base64.b64encode(b"\x00" * 4).decode(),
        }))
        ws.send_text(json.dumps({"type": "ping"}))
        ws.send_text(json.dumps({"type": "unknown-type"}))
        ws.send_text("not-json{")
        ws.send_text(json.dumps({"type": "session-control", "action": "stop"}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    # 接收循环串行处理，stop 前的 audio-chunk 必已入 send
    assert received == [b"\x00" * 4]
