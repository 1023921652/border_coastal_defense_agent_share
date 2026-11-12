"""统一响应信封契约测试（/api/v1/c2/* 与 /api/v1/agent/*）。

锁定（见 app/api/envelope.py 与 backend/docs/api-envelope.md）：
- 成功：{"code": 0, "message": "success", "data": <原业务体>}
- 失败：真实 4xx/5xx 状态码 + {"code": <5位业务码>, "message", "data": null（或明细）}
- 分流不串：/v1/chat 仍为 OpenAI {"error"} 体；voice WS 仍走 /api/v3 且 close code 不变
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.no_db_reset

_CARD = {
    "situation_id": "87",
    "priority": "P2",
    "headline": "信封契约测试卡片",
    "generated_at": "2026-11-05T12:00:00+08:00",
    "targets": [],
}


def _ctx():
    from app.auth.deps import AuthContext

    return AuthContext(
        user_id=101, tenant_id=11, roles=["owner"], scopes=["*"],
        jti="test-jti", exp=2_000_000_000,
    )


@pytest.fixture()
async def auth_client(async_client):
    from app.auth.deps import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = lambda: _ctx()
    yield async_client
    app.dependency_overrides.pop(get_current_user, None)


async def test_success_envelope_card_push(async_client):
    """成功信封：POST /api/v1/c2/card → data 内为原 {ok, seq} 业务体。"""
    r = await async_client.post("/api/v1/c2/card", json=_CARD)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 0
    assert body["message"] == "success"
    assert body["data"]["ok"] is True
    assert isinstance(body["data"]["seq"], int)


async def test_validation_error_envelope(async_client):
    """校验失败信封：缺必填字段 → 422 + 40001 + data.errors 明细列表。"""
    r = await async_client.post("/api/v1/c2/card", json={"situation_id": "87"})
    assert r.status_code == 422
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 40001
    assert body["message"].startswith("参数校验失败")
    assert isinstance(body["data"]["errors"], list) and body["data"]["errors"]


async def test_404_envelope(auth_client):
    """404 信封：未知态势 → 404 + 40401 + data=null。"""
    r = await auth_client.get(
        "/api/v1/agent/situation/task-complete", params={"situation_id": "99999"}
    )
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == 40401
    assert body["data"] is None
    assert "不存在" in body["message"]


async def test_401_envelope(async_client):
    """401 信封：无 token → 401 + 40101 + data=null（message 为 auth deps 文案）。"""
    r = await async_client.get("/api/v1/c2/state")
    assert r.status_code == 401
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 40101
    assert body["data"] is None
    assert body["message"]


async def test_401_invalid_token_envelope(async_client):
    """401 信封（带无效 token）：JWT 解码失败 → 401 + 40102 + data=null。

    回归守护：曾因 auth deps 抛 detail.code 为字符串枚举，信封 handler
    int() 崩成 500（2026-11-12 事故，前端 refresh 链失活）。
    """
    r = await async_client.get(
        "/api/v1/c2/state", headers={"Authorization": "Bearer not.a.jwt"}
    )
    assert r.status_code == 401
    body = r.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 40102
    assert body["data"] is None
    assert body["message"]


def test_envelope_code_fallback_on_non_numeric_code():
    """兜底：detail.code 非数字时回退状态码中央映射不抛（handler 永不 500）。"""
    from app.core.errors import _envelope_code_and_message

    # 字符串枚举 → 回退 40101（曾直接 int() 抛 ValueError）
    code, message = _envelope_code_and_message(
        401, {"code": "invalid_token", "message": "x"}
    )
    assert code == 40101
    assert message == "x"
    # 数字字符串宽松兼容；int 直通
    assert _envelope_code_and_message(404, {"code": "40402"})[0] == 40402
    assert _envelope_code_and_message(403, {"code": 40303})[0] == 40303


async def test_v1_openai_error_format_unchanged(async_client):
    """分流守护：/v1/chat 坏请求仍为 OpenAI {"error"} 体，不被信封串染。"""
    r = await async_client.post("/v1/chat/completions", json={})
    assert r.status_code == 401  # 未鉴权先拦（仍走 OpenAI 分支）
    body = r.json()
    assert set(body) == {"error"}
    assert "message" in body["error"]


def test_voice_ws_path_and_close_code_unchanged():
    """voice 守护：WS 仍挂 /api/v3/voice/session 且无 token close code=4401。"""
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.main import app

    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect("/api/v3/voice/session"):
                pass
    assert ei.value.code == 4401
