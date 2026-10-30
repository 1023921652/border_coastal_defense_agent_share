"""删除用户/软删企业后 /v1/auth/me 返 401（而非 404）——鉴权语义回归。

背景：admin 前端（Vben 裁剪版）401 拦截器链（refresh → re-auth → logout）
只认 401；me 曾返 404 导致守卫内异常无 catch、白屏卡死进不了登录页
（前端已在 router/guard.ts 补兜底；本组锁定后端 401 语义不回退）。
"""
from __future__ import annotations

import pymysql


def _exec(*statements: tuple[str, tuple]) -> None:
    """同步直连执行 DML（照抄 conftest._truncate_all 的连接方式，避开
    async engine 连接跨 event loop 复用问题）。多语句须同一连接——
    SET FOREIGN_KEY_CHECKS 是连接级设置，跨连接即失效。"""
    conn = pymysql.connect(
        host="localhost", user="root", password="root",
        database="rbac", charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            for sql, params in statements:
                cur.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


async def test_me_returns_401_after_user_deleted(owner_client):
    client, headers, _eid, uid = owner_client
    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 200  # 基线：删除前正常

    # 直删用户行（FK 引用多，关检查同连接删；conftest 每测试 TRUNCATE 重建无残留）
    _exec(
        ("SET FOREIGN_KEY_CHECKS=0", ()),
        ("DELETE FROM auth_users WHERE id=%s", (uid,)),
        ("SET FOREIGN_KEY_CHECKS=1", ()),
    )

    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "user_not_found"


async def test_me_returns_401_after_enterprise_soft_deleted(owner_client):
    client, headers, eid, _uid = owner_client
    _exec(("UPDATE auth_enterprises SET deleted_at=NOW() WHERE id=%s", (eid,)))

    r = await client.get("/v1/auth/me", headers=headers)
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "enterprise_not_found"
