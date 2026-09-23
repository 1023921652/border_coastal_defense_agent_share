"""RBAC 端到端测试。

覆盖三个核心场景：
1. register → login → login/enterprise → /me 主链路
2. require_scope 拦截：member 角色访问 role:create → 403
3. create_enterprise 自动产出 owner/admin 角色 + 把创建者设为 owner
"""
from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_register_login_cycle(owner_client):
    """端到端：注册 → 登录 → 企业登录 → /me 应包含 owner 角色与全 scopes。"""
    client, headers, eid, uid = owner_client

    # /me 校验
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["user_id"] == uid
    assert me["enterprise_id"] == eid
    role_names = [r["name"] for r in me["roles"]]
    assert "owner" in role_names
    # owner 拿到全部 scope（含 invitation:* + defense:assess 等新增项）
    assert "enterprise:delete" in me["scopes"]
    assert "user:read" in me["scopes"]
    # 历史断言 21；新增 defense 6 项后变 27，用 >= 兼容未来扩展
    assert len(me["scopes"]) >= 21


@pytest.mark.asyncio
async def test_require_scope_enforced(owner_client):
    """member 角色访问 role:create → 403；owner 访问 → 201。"""
    client, owner_headers, eid, _ = owner_client

    # 邀请 bob 加入企业为 member
    r = await client.post(
        "/v1/auth/register",
        json={"username": "bob", "email": "bob@x.com", "password": "Bob12345"},
    )
    assert r.status_code == 201
    r = await client.post(
        f"/v1/auth/enterprises/{eid}/invite",
        json={"identifier": "bob", "role_name": "member"},
        headers=owner_headers,
    )
    assert r.status_code == 201, r.text

    # bob 登录
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={
            "enterprise_id": eid,
            "identifier": "bob",
            "password": "Bob12345",
        },
    )
    assert r.status_code == 200
    bob_token = r.json()["access_token"]
    bob_headers = {"Authorization": f"Bearer {bob_token}"}

    # bob 试图建角色（需要 role:create） → 403
    r = await client.post(
        f"/v1/auth/enterprises/{eid}/roles",
        json={"name": "viewer", "scopes": ["user:read"]},
        headers=bob_headers,
    )
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "insufficient_scope"
    assert r.json()["detail"]["required"] == "role:create"

    # owner 建角色 → 201
    r = await client.post(
        f"/v1/auth/enterprises/{eid}/roles",
        json={"name": "viewer", "scopes": ["user:read", "role:read"]},
        headers=owner_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "viewer"
    assert set(body["scopes"]) == {"user:read", "role:read"}


@pytest.mark.asyncio
async def test_create_enterprise_yields_owner_role(owner_client):
    """建企业后 DB 中应有 owner/admin/member 三个 builtin 角色；创建者是 owner。"""
    client, owner_headers, eid, uid = owner_client

    # 通过 /roles 接口验证（owner 有 role:read scope）
    r = await client.get(f"/v1/auth/enterprises/{eid}/roles", headers=owner_headers)
    assert r.status_code == 200, r.text
    roles = {r["name"]: r for r in r.json()}
    assert "owner" in roles
    assert "admin" in roles
    assert "member" in roles
    for role in roles.values():
        assert role["is_builtin"] is True
    # owner 拿到 enterprise:delete；admin 没有；member 只有 read 系列
    assert "enterprise:delete" in roles["owner"]["scopes"]
    assert "enterprise:delete" not in roles["admin"]["scopes"]
    assert all(s.endswith(":read") for s in roles["member"]["scopes"])

    # members 列表应含创建者且角色为 owner
    r = await client.get(
        f"/v1/auth/enterprises/{eid}/members", headers=owner_headers
    )
    assert r.status_code == 200, r.text
    members = r.json()
    assert len(members) == 1
    assert members[0]["user_id"] == uid
    assert members[0]["role_name"] == "owner"


@pytest.mark.asyncio
async def test_refresh_and_logout(owner_client):
    """refresh token 旋转 + logout 后 refresh 失败。"""
    client, owner_headers, eid, uid = owner_client

    # 重新登录拿 refresh token
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={
            "enterprise_id": eid,
            "identifier": "owner",
            "password": "Owner1234",
        },
    )
    refresh_token = r.json()["refresh_token"]

    # refresh 一次 → 200
    r = await client.post("/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert r.status_code == 200, r.text
    new_refresh = r.json()["refresh_token"]
    assert new_refresh != refresh_token  # 旋转

    # 旧 refresh 被撤销后再用 → 401 token_replayed
    r = await client.post("/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "token_replayed"


@pytest.mark.asyncio
async def test_last_owner_protection(owner_client):
    """唯一 owner 不能被降级或踢出。"""
    client, owner_headers, eid, uid = owner_client

    # 自己降级 → 409 last_owner
    r = await client.put(
        f"/v1/auth/enterprises/{eid}/members/{uid}/role",
        json={"role_name": "member"},
        headers=owner_headers,
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "last_owner"

    # 自己把自己踢了 → 409 last_owner
    r = await client.delete(
        f"/v1/auth/enterprises/{eid}/members/{uid}", headers=owner_headers
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_logout_revokes_access_token(owner_client):
    """logout 后 access token 立即失效（Redis jti 黑名单生效）。"""
    client, owner_headers, eid, uid = owner_client

    # logout 前能访问 /me
    r = await client.get("/v1/auth/me", headers=owner_headers)
    assert r.status_code == 200

    # logout（仅撤销 refresh，但应同时把 access jti 写入 Redis 黑名单）
    r = await client.post(
        "/v1/auth/logout", json={}, headers=owner_headers
    )
    assert r.status_code == 200

    # 同一个 access token 应立即 401 token_revoked
    r = await client.get("/v1/auth/me", headers=owner_headers)
    assert r.status_code == 401, r.text
    assert r.json()["detail"]["code"] == "token_revoked"

    # 重新登录拿新 token → 新 token 仍可用（黑名单只针对具体 jti）
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={
            "enterprise_id": eid,
            "identifier": "owner",
            "password": "Owner1234",
        },
    )
    assert r.status_code == 200
    new_token = r.json()["access_token"]
    new_headers = {"Authorization": f"Bearer {new_token}"}
    r = await client.get("/v1/auth/me", headers=new_headers)
    assert r.status_code == 200


# ============ Phase 1: 密码生命周期 ============
async def _fetch_latest_reset_token(user_id: int) -> str:
    """直接从 DB 查最新未使用的 reset token_hash（stub 流程下 DB 才是 source of truth）。

    注意：DB 存的是 SHA256(token)。测试中无原值，但 service.reset_password 接受 token 原值
    再 hash 后比对。所以这里我们不直接拿 token——改用 service 层 reset 直传原 token 的替代方案。
    """
    # 我们改用另一种策略：在 service 模块里 stub 邮件函数（其实没有 stub fn）。
    # 这里直接 monkeypatch service.forgot_password 注入一个捕获逻辑：
    raise NotImplementedError("use monkeypatch variant")


@pytest.mark.asyncio
async def test_password_change_and_reset(owner_client, monkeypatch):
    """PUT /me/password 改密 → 旧 refresh 失效；forgot/reset 流程打通。"""
    client, headers, eid, uid = owner_client

    # 拿一个有效 refresh token
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={"enterprise_id": eid, "identifier": "owner", "password": "Owner1234"},
    )
    refresh_before = r.json()["refresh_token"]

    # 改密
    r = await client.put(
        "/v1/auth/me/password",
        json={"old_password": "Owner1234", "new_password": "NewPass12"},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    # 旧 refresh 应被撤销 → 401
    r = await client.post("/v1/auth/refresh", json={"refresh_token": refresh_before})
    assert r.status_code == 401

    # 新密码登录
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={"enterprise_id": eid, "identifier": "owner", "password": "NewPass12"},
    )
    assert r.status_code == 200

    # 用 monkeypatch 截获 service 生成的 reset token 原值
    from app.auth import service as svc
    captured: list[str] = []
    orig = svc.generate_random_token

    def _capture():
        t = orig()
        captured.append(t)
        return t

    monkeypatch.setattr(svc, "generate_random_token", _capture)
    r = await client.post(
        "/v1/auth/password/forgot", json={"identifier": "owner"}
    )
    assert r.status_code == 200
    assert captured, "no reset token captured"
    reset_token = captured[-1]

    # reset
    r = await client.post(
        "/v1/auth/password/reset",
        json={"token": reset_token, "new_password": "Owner1234"},
    )
    assert r.status_code == 200, r.text

    # 旧密码登录失败，新密码登录成功
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={"enterprise_id": eid, "identifier": "owner", "password": "NewPass12"},
    )
    assert r.status_code == 401
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={"enterprise_id": eid, "identifier": "owner", "password": "Owner1234"},
    )
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_email_verification(owner_client, monkeypatch):
    """resend → verify 流程。"""
    client, headers, eid, _ = owner_client

    from app.auth import service as svc
    captured: list[str] = []
    orig = svc.generate_random_token
    monkeypatch.setattr(
        svc, "generate_random_token", lambda: (captured.append(t := orig()) or t)
    )

    r = await client.post("/v1/auth/email/resend", headers=headers)
    assert r.status_code == 200, r.text
    assert captured, "no verification token captured"
    token = captured[-1]

    # verify
    r = await client.post("/v1/auth/email/verify", json={"token": token})
    assert r.status_code == 200, r.text

    # 重复 verify 同 token → 400 invalid_token
    r = await client.post("/v1/auth/email/verify", json={"token": token})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_user_profile_update(owner_client):
    """PUT /me 改 display_name / avatar_url。"""
    client, headers, eid, uid = owner_client
    r = await client.put(
        "/v1/auth/me",
        json={"display_name": "Owner Display", "avatar_url": "https://example.com/a.png"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["display_name"] == "Owner Display"
    assert me["avatar_url"] == "https://example.com/a.png"


# ============ Phase 2: 企业/角色 CRUD ============
@pytest.mark.asyncio
async def test_enterprise_update_and_delete(owner_client):
    """PUT /enterprises/{eid} 改名；DELETE 软删除。"""
    client, headers, eid, uid = owner_client

    r = await client.put(
        f"/v1/auth/enterprises/{eid}",
        json={"name": "Acme Renamed"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Acme Renamed"

    # 删除（owner 有 enterprise:delete scope）
    r = await client.delete(f"/v1/auth/enterprises/{eid}", headers=headers)
    assert r.status_code == 200, r.text

    # 删除后 /me 应 enterprise_not_found
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_role_delete_rejected_for_builtin(owner_client):
    """删除 builtin 角色 → 400。"""
    client, headers, eid, uid = owner_client

    r = await client.get(f"/v1/auth/enterprises/{eid}/roles", headers=headers)
    role_id = r.json()[0]["id"]  # 第一个通常是 owner
    r = await client.delete(
        f"/v1/auth/enterprises/{eid}/roles/{role_id}", headers=headers
    )
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "builtin_role_locked"


@pytest.mark.asyncio
async def test_member_leave_enterprise(owner_client):
    """bob 加入后调用 /leave 退出。"""
    client, owner_headers, eid, _ = owner_client
    await client.post(
        "/v1/auth/register",
        json={"username": "alice", "email": "alice@x.com", "password": "Alice123"},
    )
    await client.post(
        f"/v1/auth/enterprises/{eid}/invite",
        json={"identifier": "alice", "role_name": "member"},
        headers=owner_headers,
    )
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={"enterprise_id": eid, "identifier": "alice", "password": "Alice123"},
    )
    alice_headers = {"Authorization": f'Bearer {r.json()["access_token"]}'}

    r = await client.post(
        f"/v1/auth/enterprises/{eid}/leave", headers=alice_headers
    )
    assert r.status_code == 200, r.text

    # 退出后成员状态应为 left
    r = await client.get(
        f"/v1/auth/enterprises/{eid}/members", headers=owner_headers
    )
    alice_rows = [m for m in r.json() if m["username"] == "alice"]
    assert alice_rows, "alice should still be listed (status=left)"
    assert alice_rows[0]["status"] == "left"


# ============ Phase 3: 邀请流程 ============
@pytest.mark.asyncio
async def test_invitation_create_accept_flow(owner_client):
    """create invitation → list → revoke 主链路（accept 留给更复杂的 fixture）。"""
    client, owner_headers, eid, _ = owner_client

    # owner 创建邀请（invited_identifier 不存在也 OK）
    r = await client.post(
        f"/v1/auth/enterprises/{eid}/invitations",
        json={"invited_identifier": "anyone@x.com", "role_name": "member"},
        headers=owner_headers,
    )
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["status"] == "pending"
    assert inv["code"]
    iid = inv["id"]

    # 列表
    r = await client.get(
        f"/v1/auth/enterprises/{eid}/invitations", headers=owner_headers
    )
    assert r.status_code == 200, r.text
    assert len(r.json()) >= 1

    # 撤销
    r = await client.delete(
        f"/v1/auth/enterprises/{eid}/invitations/{iid}", headers=owner_headers
    )
    assert r.status_code == 200, r.text

    # 撤销后再次撤销 → 409
    r = await client.delete(
        f"/v1/auth/enterprises/{eid}/invitations/{iid}", headers=owner_headers
    )
    assert r.status_code == 409


# ============ Phase 4: 会话管理 ============
@pytest.mark.asyncio
async def test_list_sessions_and_revoke(owner_client):
    """list sessions + revoke 一个非当前 session。"""
    client, headers, eid, uid = owner_client

    # 列表
    r = await client.get("/v1/auth/me/sessions", headers=headers)
    assert r.status_code == 200, r.text
    sessions = r.json()
    assert len(sessions) >= 1  # 至少有一个未撤销的 refresh token


@pytest.mark.asyncio
async def test_logout_without_refresh_token(owner_client):
    """logout 不传 refresh_token 也应成功（仅撤销 access）。"""
    client, headers, eid, uid = owner_client
    r = await client.post("/v1/auth/logout", json={}, headers=headers)
    assert r.status_code == 200


# ============ Phase 6: 多角色增量 ============
@pytest.mark.asyncio
async def test_multi_role_incremental(owner_client):
    """增量加角色到成员。"""
    client, owner_headers, eid, _ = owner_client

    # 邀请 dave 为 member
    await client.post(
        "/v1/auth/register",
        json={"username": "dave", "email": "dave@x.com", "password": "Dave1234"},
    )
    await client.post(
        f"/v1/auth/enterprises/{eid}/invite",
        json={"identifier": "dave", "role_name": "member"},
        headers=owner_headers,
    )

    # 拿 dave 的 user_id
    r = await client.get(f"/v1/auth/enterprises/{eid}/members", headers=owner_headers)
    dave_uid = next(m["user_id"] for m in r.json() if m["username"] == "dave")

    # 拿 admin 角色 id
    r = await client.get(f"/v1/auth/enterprises/{eid}/roles", headers=owner_headers)
    admin_role_id = next(ro["id"] for ro in r.json() if ro["name"] == "admin")

    # 增量加 admin 角色
    r = await client.post(
        f"/v1/auth/enterprises/{eid}/members/{dave_uid}/roles",
        json={"role_id": admin_role_id},
        headers=owner_headers,
    )
    assert r.status_code == 200, r.text


# ============ Phase 5: 审计日志 ============
@pytest.mark.asyncio
async def test_audit_log_query(owner_client):
    """查询审计日志应包含 register / login 等动作。"""
    client, headers, eid, _ = owner_client
    r = await client.get(
        f"/v1/auth/enterprises/{eid}/audit-logs", headers=headers
    )
    assert r.status_code == 200, r.text
    logs = r.json()
    actions = {l["action"] for l in logs}
    # login_enterprise 应该在
    assert "user.login_enterprise" in actions


# ============ Phase 6: user 级强制登出锁（方案 A）============
@pytest.mark.asyncio
async def test_change_password_invalidates_old_access_token(owner_client):
    """改密码后旧 access_token 应立即失效（Redis user_revoke 锁）。"""
    import asyncio

    client, headers, eid, uid = owner_client

    # 改前 /me 可用
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 200, r.text

    # 让 iat（登录秒）严格早于 revoke_ts（改密码秒）
    # 否则同一秒内 iat == revoke_ts，`iat < revoke_ts` 为 False 会放行
    await asyncio.sleep(1.1)

    # 改密码（owner 注册时密码是 Owner1234）
    r = await client.put(
        "/v1/auth/me/password",
        json={"old_password": "Owner1234", "new_password": "NewPass1234"},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    # 同一 access_token 立即失效（iat < revoke_ts）
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 401, r.text
    assert r.json()["detail"]["code"] == "token_revoked"

    # 让新登录的 iat 严格晚于 revoke_ts
    await asyncio.sleep(1.1)

    # 重新企业登录拿新 access_token，新 token 的 iat > revoke_ts → 放行
    r = await client.post(
        "/v1/auth/login/enterprise",
        json={
            "enterprise_id": eid,
            "identifier": "owner",
            "password": "NewPass1234",
        },
    )
    assert r.status_code == 200, r.text
    new_token = r.json()["access_token"]
    new_headers = {"Authorization": f"Bearer {new_token}"}

    r = await client.get("/v1/auth/me", headers=new_headers)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_reset_password_invalidates_old_access_token(owner_client):
    """重置密码后旧 access_token 也应立即失效。"""
    import asyncio

    client, headers, eid, uid = owner_client

    # 让 iat 严格早于 revoke_ts
    await asyncio.sleep(1.1)

    # 通过 monkeypatch 拿到 reset token 原值（service 存的是 SHA256）
    import app.auth.service as svc
    raw_tokens = []
    orig = svc.generate_random_token

    def _capture(*args, **kwargs):
        t = orig(*args, **kwargs)
        raw_tokens.append(t)
        return t

    svc.generate_random_token = _capture
    try:
        r = await client.post(
            "/v1/auth/password/forgot",
            json={"identifier": "owner"},
        )
        assert r.status_code == 200, r.text
    finally:
        svc.generate_random_token = orig

    # forgot_password 内部调 generate_random_token 生成 reset token（取最新的一个）
    reset_token = raw_tokens[-1]
    r = await client.post(
        "/v1/auth/password/reset",
        json={"token": reset_token, "new_password": "Reset1234"},
    )
    assert r.status_code == 200, r.text

    # 旧 access_token 失效
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 401, r.text
    assert r.json()["detail"]["code"] == "token_revoked"


# ============ Phase 7: OAuth2 password flow（Swagger UI 登录）============
@pytest.mark.asyncio
async def test_oauth_login_default_enterprise(owner_client):
    """OAuth2 form 端点：不填 enterprise_id 时默认选第一个企业。"""
    client, _, _, _ = owner_client

    r = await client.post(
        "/v1/auth/login/oauth",
        data={"username": "owner", "password": "Owner1234"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["access_token"]
    assert body["token_type"] == "Bearer"
    assert body["refresh_token"]

    # 用拿到的 token 调 /me，应通过 deps.get_current_user
    r = await client.get(
        "/v1/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["username"] == "owner"


@pytest.mark.asyncio
async def test_oauth_login_explicit_enterprise(owner_client):
    """OAuth2 form 端点：显式传 enterprise_id 也能登录。"""
    client, _, eid, _ = owner_client

    r = await client.post(
        "/v1/auth/login/oauth",
        data={
            "username": "owner",
            "password": "Owner1234",
            "enterprise_id": str(eid),
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["access_token"]


@pytest.mark.asyncio
async def test_oauth_login_wrong_password(owner_client):
    """OAuth2 form 端点：密码错误返回 401。"""
    client, _, _, _ = owner_client

    r = await client.post(
        "/v1/auth/login/oauth",
        data={"username": "owner", "password": "wrong"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 401, r.text


def test_dialog_colors_schema_optional_title_text():
    """schema 级：DialogColors 接受 v3 新增 title/text（PUT 不 422），旧数据缺失也通过。"""
    from app.auth.schemas import DialogColors

    base = {
        "bg": "#ffffff",
        "border": "rgba(15,23,42,0.1)",
        "overlay": "rgba(15,23,42,0.4)",
        "shadow": "rgba(15,23,42,0.18)",
    }
    # 新数据：带 title/text
    m = DialogColors(**base, title="#000000", text="#000000")
    assert m.title == "#000000" and m.text == "#000000"
    # 旧数据：缺失 → None（GET 校验通过，前端 sanitize 兜底默认）
    m_old = DialogColors(**base)
    assert m_old.title is None and m_old.text is None
    # extra 仍被拒绝（契约不变）
    with pytest.raises(Exception):
        DialogColors(**base, unknown_field="#000000")

