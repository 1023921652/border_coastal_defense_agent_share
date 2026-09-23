"""侧边栏折叠菜单配置（sidebar_config）schema 与端点测试。

覆盖：
- Pydantic 拒绝矩阵（纯内存，不依赖 DB）：组超上限 / 项超上限 / icon 超长 /
  extra 字段 / 空 label / 空 id / prompt 超长
- 端点 e2e（owner_client，真 MySQL）：未配置 GET null / PUT→GET 回读 /
  DB 塞脏数据 GET null / 无 token 401 / PUT 后审计日志落库
"""
from __future__ import annotations

import pytest
from sqlalchemy import update

from app.auth.schemas import SidebarConfig


def _valid_group(idx: int = 0, items: int = 1) -> dict:
    return {
        "id": f"g_{idx}",
        "label": f"分组{idx}",
        "icon": "📊",
        "items": [
            {"id": f"i_{idx}_{j}", "label": f"选项{j}", "prompt": f"提示词{j}"}
            for j in range(items)
        ],
    }


# ============ schema 拒绝矩阵（不依赖 DB） ============
class TestSidebarSchema:
    def test_valid_config_passes(self):
        cfg = SidebarConfig.model_validate(
            {"groups": [_valid_group(0, items=3)]}
        )
        assert len(cfg.groups) == 1
        assert cfg.groups[0].items[2].prompt == "提示词2"

    def test_reject_groups_over_12(self):
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [_valid_group(i) for i in range(13)]})

    def test_accept_exactly_12_groups(self):
        cfg = SidebarConfig.model_validate(
            {"groups": [_valid_group(i) for i in range(12)]}
        )
        assert len(cfg.groups) == 12

    def test_reject_items_over_20(self):
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [_valid_group(0, items=21)]})

    def test_reject_icon_too_long(self):
        g = _valid_group()
        g["icon"] = "📊" * 17  # constr 按字符数计，17 emoji > 16 上限
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_extra_field(self):
        g = _valid_group()
        g["extra"] = "x"
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_item_extra_field(self):
        g = _valid_group()
        g["items"][0]["foo"] = 1
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_empty_label(self):
        g = _valid_group()
        g["label"] = ""
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_empty_item_label(self):
        g = _valid_group()
        g["items"][0]["label"] = ""
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_empty_id(self):
        g = _valid_group()
        g["id"] = ""
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_prompt_over_500(self):
        g = _valid_group()
        g["items"][0]["prompt"] = "x" * 501
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_reject_id_over_64(self):
        g = _valid_group()
        g["id"] = "x" * 65
        with pytest.raises(Exception):
            SidebarConfig.model_validate({"groups": [g]})

    def test_empty_groups_allowed(self):
        """空分组列表 = 用户删光侧边栏（合法态，前端渲染空侧边栏）。"""
        cfg = SidebarConfig.model_validate({"groups": []})
        assert cfg.groups == []


# ============ 端点 e2e（owner_client，真 MySQL） ============
async def test_get_sidebar_unconfigured_returns_null(owner_client):
    client, headers, _, _ = owner_client
    r = await client.get("/v1/auth/me/sidebar", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"sidebar": None}


async def test_put_then_get_roundtrip(owner_client):
    client, headers, _, uid = owner_client
    payload = {
        "groups": [
            {
                "id": "situation",
                "label": "态势速览",
                "icon": "📊",
                "items": [
                    {"id": "s1", "label": "当前态势", "prompt": "请汇总当前边海防态势"},
                ],
            },
            {"id": "custom1", "label": "我的分组", "icon": "🛰️", "items": []},
        ]
    }
    r = await client.put("/v1/auth/me/sidebar", headers=headers, json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["sidebar"]["groups"][0]["icon"] == "📊"

    r2 = await client.get("/v1/auth/me/sidebar", headers=headers)
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"sidebar": payload}


async def test_put_overwrite_second_wins(owner_client):
    """PUT 全量覆写：第二次 PUT 覆盖第一次（后写赢）。"""
    client, headers, _, _ = owner_client
    r1 = await client.put(
        "/v1/auth/me/sidebar", headers=headers, json={"groups": [_valid_group(0)]}
    )
    assert r1.status_code == 200, r1.text
    r2 = await client.put(
        "/v1/auth/me/sidebar", headers=headers, json={"groups": [_valid_group(1)]}
    )
    assert r2.status_code == 200, r2.text

    r3 = await client.get("/v1/auth/me/sidebar", headers=headers)
    groups = r3.json()["sidebar"]["groups"]
    assert len(groups) == 1
    assert groups[0]["id"] == "g_1"


async def test_dirty_db_data_returns_null(owner_client):
    """DB 手塞脏 JSON（非法结构）→ GET 返 null（前端用预设）。"""
    client, headers, _, uid = owner_client
    from app.db.mysql.session import async_session_factory
    from app.auth.models import AuthUser

    async with async_session_factory() as s:
        async with s.begin():
            await s.execute(
                update(AuthUser)
                .where(AuthUser.id == uid)
                .values(sidebar_config={"groups": "not-a-list"})
            )

    r = await client.get("/v1/auth/me/sidebar", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"sidebar": None}


async def test_put_invalid_body_returns_422(owner_client):
    client, headers, _, _ = owner_client
    bad = {"groups": [{"id": "g", "label": "L", "icon": "x" * 99, "items": []}]}
    r = await client.put("/v1/auth/me/sidebar", headers=headers, json=bad)
    assert r.status_code == 422, r.text


async def test_endpoints_require_auth(async_client):
    r = await async_client.get("/v1/auth/me/sidebar")
    assert r.status_code == 401

    r2 = await async_client.put("/v1/auth/me/sidebar", json={"groups": []})
    assert r2.status_code == 401


async def test_put_writes_audit_log(owner_client):
    client, headers, eid, uid = owner_client
    r = await client.put(
        "/v1/auth/me/sidebar", headers=headers, json={"groups": [_valid_group(0)]}
    )
    assert r.status_code == 200, r.text

    from sqlalchemy import select
    from app.auth.models import AuthAuditLog
    from app.db.mysql.session import async_session_factory

    async with async_session_factory() as s:
        rows = (
            await s.execute(
                select(AuthAuditLog).where(AuthAuditLog.action == "user.sidebar_update")
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].user_id == uid
    assert rows[0].enterprise_id == eid
