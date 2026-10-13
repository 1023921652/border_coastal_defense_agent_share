"""WS 端点 /api/v3/situation/stream 测试（TestClient 同步 WS，真实 Redis）。

覆盖：无 token / 垃圾 token 4401；并发上限 4429；hello 首条下行；
publish 卡片转发 {"type":"card"}；坏 JSON 丢弃不炸循环；客户端断开释放
Semaphore（防僵尸连接占满并发闸）。

Redis 说明与 test_voice_endpoint.py 同款：monkeypatch 独立 client 绑定
TestClient portal loop，publish / 清理一律经 client.portal.call。
"""
from __future__ import annotations

import asyncio
import json

import pytest
import redis.asyncio as redis
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.v1 import situation as situation_api
from app.api.v1.voice import get_ws_ctx
from app.auth.deps import AuthContext
from app.core.config import settings
from app.main import app

pytestmark = pytest.mark.no_db_reset

_CARD = {
    "priority": "P0",
    "reason": "威胁等级 low→critical（score 5→90）",
    "headline": "T-17 逃逸对抗 威胁 90 危急",
    "generated_at": "2026-10-08T15:30:22+08:00",
    "targets": [{"target_id": "T-17", "flag": "black", "threat_level": "critical"}],
    "synthesis": {"global_index": 76, "text": "…", "focus_order": ["T-17"]},
}


def _ctx() -> AuthContext:
    import time
    return AuthContext(
        user_id=101, tenant_id=11, roles=["owner"], scopes=["*"],
        jti="test-jti", exp=int(time.time()) + 3600,
    )


@pytest.fixture()
def client(monkeypatch):
    test_redis = redis.Redis(
        host=settings.redis_host, port=settings.redis_port,
        db=settings.redis_db, decode_responses=True,
    )
    monkeypatch.setattr(situation_api, "str_redis_client", test_redis)
    app.dependency_overrides[get_ws_ctx] = lambda: _ctx()
    with TestClient(app) as c:
        yield c
        c.portal.call(test_redis.aclose)  # type: ignore[attr-defined]
    app.dependency_overrides.clear()


def test_missing_token_rejected():
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect("/api/v3/situation/stream"):
                pass
    assert ei.value.code == 4401


def test_invalid_token_rejected():
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect("/api/v3/situation/stream?token=not-a-jwt"):
                pass
    assert ei.value.code == 4401


def test_hello_then_card_forwarded(client):
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        hello = ws.receive_json()
        assert hello == {"type": "hello"}

        async def _publish():
            await situation_api.str_redis_client.publish(
                settings.situation_channel, json.dumps(_CARD, ensure_ascii=False)
            )

        client.portal.call(_publish)  # type: ignore[attr-defined]
        frame = ws.receive_json()
        assert frame["type"] == "card"
        assert frame["data"]["priority"] == "P0"
        assert frame["data"]["headline"] == _CARD["headline"]
        assert frame["data"]["targets"][0]["target_id"] == "T-17"


def test_bad_payload_dropped_then_good_card_forwarded(client):
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}

        async def _publish():
            r = situation_api.str_redis_client
            await r.publish(settings.situation_channel, "{not-json")
            await r.publish(
                settings.situation_channel, json.dumps(_CARD, ensure_ascii=False)
            )

        client.portal.call(_publish)  # type: ignore[attr-defined]
        frame = ws.receive_json()
        # 坏包丢弃后好卡仍可达（循环未炸）
        assert frame["type"] == "card"
        assert frame["data"]["priority"] == "P0"


def test_semaphore_release_after_disconnect(client, monkeypatch):
    """客户端断开后 Semaphore 名额必须归还（防僵尸连接占满并发闸）。"""
    sem = asyncio.Semaphore(1)
    monkeypatch.setattr(situation_api, "SITUATION_WS_SEMAPHORE", sem)
    assert sem._value == 1
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}
        client.portal.call(asyncio.sleep, 0.2)  # type: ignore[attr-defined]
        assert sem._value == 0  # 占用中
    client.portal.call(asyncio.sleep, 0.3)  # type: ignore[attr-defined]
    assert sem._value == 1  # 已归还

    # 名额归还后可再次连接
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}


def test_quota_exceeded_rejected(client, monkeypatch):
    """并发占满 → 4429（WebSocketException 在 accept 前拒绝握手）。"""
    monkeypatch.setattr(situation_api, "SITUATION_WS_SEMAPHORE", asyncio.Semaphore(1))
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}
        with pytest.raises(WebSocketDisconnect) as ei:
            with client.websocket_connect("/api/v3/situation/stream?token=x"):
                pass
        assert ei.value.code == 4429


def test_coa_request_gets_ack_and_dispatches(client, monkeypatch):
    """上行 coa_request → ack 帧 + service 核心被调度（fire-and-forget）。"""
    from app.agent.subagent.coa_agent import service as coa_svc

    calls = []
    ready = asyncio.Event()

    async def fake_dispatch(sid, eid):
        calls.append((sid, eid))
        ready.set()
        return "## 处置方案\n- x"

    monkeypatch.setattr(coa_svc, "generate_and_dispatch", fake_dispatch)
    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}
        ws.send_json({"type": "coa_request", "situation_id": "A3F5B7C9D0E1F2A3"})
        ack = ws.receive_json()
        assert ack == {"type": "coa_ack", "situation_id": "A3F5B7C9D0E1F2A3"}
        # 任务已被调度并带对租户（ctx.tenant_id=11）
        client.portal.call(asyncio.wait_for, ready.wait(), 5)  # type: ignore[attr-defined]
        assert calls == [("A3F5B7C9D0E1F2A3", 11)]


def test_coa_result_envelope_passthrough(client):
    """pubsub 注入 coa_result envelope → 客户端原样收到（不再包 card 壳）。"""
    envelope = {
        "type": "coa_result",
        "situation_id": "A3F5B7C9D0E1F2A3",
        "md": "## 处置方案\n- x",
        "card": {"priority": "P0", "headline": "T-17 越核心禁区", "reason": "",
                 "generated_at": "2026-10-13T15:00:00+08:00",
                 "targets": [{"target_id": "T-17", "flag": "black", "intent": "x",
                              "threat_score": 82, "threat_level": "high"}]},
    }

    async def _publish():
        await situation_api.str_redis_client.publish(
            settings.situation_channel, json.dumps(envelope, ensure_ascii=False)
        )

    with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
        assert ws.receive_json() == {"type": "hello"}
        client.portal.call(_publish)  # type: ignore[attr-defined]
        frame = ws.receive_json()
        assert frame == envelope  # 原样透传


def test_coa_request_ignored_without_sid(client):
    """缺 situation_id 的 coa_request 静默丢弃（探测职责不受影响）。"""
    from app.agent.subagent.coa_agent import service as coa_svc

    calls = []

    async def fake_dispatch(sid, eid):
        calls.append((sid, eid))
        return "md"

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(coa_svc, "generate_and_dispatch", fake_dispatch)
    try:
        with client.websocket_connect("/api/v3/situation/stream?token=x") as ws:
            assert ws.receive_json() == {"type": "hello"}
            ws.send_json({"type": "coa_request", "situation_id": ""})
            ws.send_text("garbage-not-json")
            client.portal.call(asyncio.sleep, 0.3)  # type: ignore[attr-defined]
            assert calls == []
    finally:
        monkeypatch.undo()
