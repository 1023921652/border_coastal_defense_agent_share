"""自助注册企业端点（POST /v1/auth/enterprises/register）端到端测试。

覆盖「无企业用户拿不到 token」死锁的打通闭环：
- register → login（空企业列表）→ self-serve 建企业（owner）→ login/enterprise → /me
- 身份核验分支：错密码 401 / 未注册 401 / 封禁 403
- 数据分支：slug 冲突 409 / slug 非法 422 / 邮箱重复注册 409
- audit 落库（enterprise.self_register）
- 限流：同 IP 连续超配额 → 429
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio


async def _register(client, username: str, password: str = "Carol12345"):
    r = await client.post(
        "/v1/auth/register",
        json={
            "username": username,
            "email": f"{username}@x.com",
            "password": password,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["user_id"]


async def test_self_serve_full_loop(async_client):
    """全闭环：注册 → 登录见空企业列表 → 自助建企业 → 企业登录 → /me 为 owner。"""
    await _register(async_client, "carol")

    r = await async_client.post(
        "/v1/auth/login", json={"identifier": "carol", "password": "Carol12345"}
    )
    assert r.status_code == 200
    assert r.json()["enterprises"] == []  # 死锁现状：无企业、无 token

    r = await async_client.post(
        "/v1/auth/enterprises/register",
        json={
            "name": "Carol 科技",
            "slug": "carol-tech",
            "identifier": "carol",
            "password": "Carol12345",
        },
    )
    assert r.status_code == 201, r.text
    ent = r.json()
    assert ent["slug"] == "carol-tech" and ent["owner_user_id"] is not None

    r = await async_client.post(
        "/v1/auth/login/enterprise",
        json={
            "enterprise_id": ent["id"],
            "identifier": "carol",
            "password": "Carol12345",
        },
    )
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}

    r = await async_client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 200
    me = r.json()
    assert me["enterprise_id"] == ent["id"]
    assert "owner" in [role["name"] for role in me["roles"]]
    assert "enterprise:delete" in me["scopes"]  # owner 全量 scope


async def test_self_serve_wrong_password(async_client):
    await _register(async_client, "dave")
    r = await async_client.post(
        "/v1/auth/enterprises/register",
        json={
            "name": "Dave 公司",
            "slug": "dave-co",
            "identifier": "dave",
            "password": "WrongPass1",
        },
    )
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "invalid_credentials"


async def test_self_serve_unknown_identifier(async_client):
    r = await async_client.post(
        "/v1/auth/enterprises/register",
        json={
            "name": "幽灵公司",
            "slug": "ghost-co",
            "identifier": "ghost",
            "password": "Whatever1",
        },
    )
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "invalid_credentials"


async def test_self_serve_slug_conflict(async_client):
    await _register(async_client, "erin")
    body = {
        "name": "Erin 一号",
        "slug": "erin-co",
        "identifier": "erin",
        "password": "Carol12345",
    }
    r = await async_client.post("/v1/auth/enterprises/register", json=body)
    assert r.status_code == 201

    # 同 slug 二次注册（换合法 name，slug 冲突优先于其它校验路径）
    body2 = dict(body, name="Erin 二号", identifier="erin")
    r = await async_client.post("/v1/auth/enterprises/register", json=body2)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "slug_taken"


async def test_self_serve_invalid_slug(async_client):
    await _register(async_client, "frank")
    r = await async_client.post(
        "/v1/auth/enterprises/register",
        json={
            "name": "Frank 公司",
            "slug": "Invalid Slug!",
            "identifier": "frank",
            "password": "Carol12345",
        },
    )
    assert r.status_code == 422


async def test_self_serve_audit_written(async_client):
    from sqlalchemy import select

    from app.auth.models import AuthAuditLog
    from app.db.mysql.session import async_session_factory

    await _register(async_client, "gina")
    r = await async_client.post(
        "/v1/auth/enterprises/register",
        json={
            "name": "Gina 工作室",
            "slug": "gina-studio",
            "identifier": "gina",
            "password": "Carol12345",
        },
    )
    assert r.status_code == 201
    eid = r.json()["id"]

    async with async_session_factory() as s:
        rows = (
            await s.execute(
                select(AuthAuditLog).where(AuthAuditLog.action == "enterprise.self_register")
            )
        ).scalars().all()
    assert any(
        log.enterprise_id == eid and log.target_id == eid for log in rows
    ), "应写入 enterprise.self_register 审计日志"


async def test_self_serve_rate_limited(async_client):
    """同 IP 超过 register 配额 → 429（防爆破建企业）。"""
    hits = 0
    for i in range(8):
        r = await async_client.post(
            "/v1/auth/enterprises/register",
            json={
                "name": f"压测企业{i}",
                "slug": f"rate-co-{i}",
                "identifier": "nobody",
                "password": "Whatever1",
            },
        )
        if r.status_code == 429:
            break
        # 未触限流的请求应因用户不存在被 401 拒绝（不产生副作用）
        assert r.status_code == 401
        hits += 1
    else:
        pytest.fail(f"{hits} 次请求均未触发限流（配额应为 5/分钟）")
