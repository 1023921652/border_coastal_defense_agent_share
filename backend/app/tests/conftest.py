"""RBAC 端到端测试 fixtures。

策略：
- 复用 rbac 库（dev 模式 lifespan 会自动 create_all）
- 每测试前用 pymysql（同步驱动，不走 event loop）清表，避开 aiomysql 跨 loop 连接复用问题
- httpx.AsyncClient + ASGITransport(app=app) 进程内调用，避免端口冲突
"""
from __future__ import annotations

import contextlib

import pymysql
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.db.mysql.base import Base
from app.db.mysql.session import engine
from app.core.config import settings


def _truncate_all() -> None:
    """同步 TRUNCATE 所有 RBAC 表。

    用 pymysql 同步执行：避免 async engine 连接跨 event loop 复用导致的 NoneType send 错误。
    """
    conn = pymysql.connect(
        host="localhost", user="root", password="root", database="rbac", charset="utf8mb4"
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS=0")
            for table in Base.metadata.sorted_tables:
                cur.execute(f"TRUNCATE TABLE `{table.name}`")
            cur.execute("SET FOREIGN_KEY_CHECKS=1")
        conn.commit()
    finally:
        conn.close()


import pytest
import pytest_asyncio


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _create_tables():
    """session 开始前确保表结构最新（drop+create 避免新列缺失）。

    必须是 async fixture，与测试共用 session-scoped event loop，
    否则 engine 创建的连接会跨 loop 失效。

    MySQL 不可达时静默跳过：非 RBAC 测试不依赖 MySQL，
    RBAC 测试自己会在真正需要时失败（合理行为）。
    """
    try:
        from app.db.mysql.base import Base
        from app.db.mysql.session import engine
        from app.auth import models  # noqa: F401 注册元数据
        from app.chat import models as _c  # noqa: F401
        from app.chat.history import models as _ch  # noqa: F401 注册 chat_messages 等
        from app.agent.rag.mineru_rag import models as _mr  # noqa: F401 v2 分类管理

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception:
        pass
    yield


@pytest_asyncio.fixture(autouse=True)
async def _reset_db(request):
    """每个测试前同步清表 + 重置限流计数器 + 清 Redis auth 锁。

    MySQL / Redis 不可达时静默跳过：非 RBAC 测试不受影响。
    带 `no_db_reset` 标记的纯内存单测跳过清表（TRUNCATE 全表约 17s/次）。
    """
    if request.node.get_closest_marker("no_db_reset"):
        yield
        return
    try:
        _truncate_all()
    except Exception:
        pass
    from app.core.rate_limit import limiter
    try:
        limiter.reset()
    except Exception:
        pass
    # 清掉 user 级强制登出锁（auth:user_revoke:*），避免跨用例污染
    from app.auth.user_blocklist import _KEY_PREFIX, _blocklist
    try:
        keys = await _blocklist.keys(f"{_KEY_PREFIX}*")
        if keys:
            await _blocklist.delete(*keys)
    except Exception:
        pass
    yield


@pytest_asyncio.fixture
async def async_client():
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver", timeout=10) as client:
        yield client


@pytest.fixture(autouse=True)
def _isolate_c2(monkeypatch: pytest.MonkeyPatch):
    """隔离指控平台 c2 客户端（零真网）。

    - push 打桩 AsyncMock(返 True)：生产者（assembly/coa service）经模块
      属性访问调用，打桩即全链路生效；测试可断言 call_args_list 捕获帧；
    - aget_target_history 打桩返 None（report_agent 走航迹史缺席降级）；
    - scenario GET 缓存预填本地真相源：aget_scenario 缓存命中直接返回，
      绝不发 HTTP（aget_knowledge 无缓存，仍走打桩的 get_c2_client，
      失败回退本地兜底——由各用例自行决定是否覆盖 get_c2_client）。
    """
    from unittest.mock import AsyncMock

    from app.c2 import client as c2
    from app.c2 import knowledge

    monkeypatch.setattr(c2, "push_situation", AsyncMock(return_value=True))
    monkeypatch.setattr(c2, "push_coa_result", AsyncMock(return_value=True))
    monkeypatch.setattr(c2, "push_report_result", AsyncMock(return_value=True))
    monkeypatch.setattr(c2, "aget_target_history", AsyncMock(return_value=None))
    monkeypatch.setattr(c2, "_scenario_cache", knowledge.get_scenario())
    yield


@contextlib.asynccontextmanager
async def _bootstrap_enterprise(creator_user_id: int, name: str, slug: str):
    """service 层直建企业，绕过 API 链路。"""
    from app.auth import service as svc
    from app.db.mysql.session import async_session_factory

    async with async_session_factory() as s:
        async with s.begin():
            ent = await svc.create_enterprise(
                s, creator_user_id=creator_user_id, name=name, slug=slug
            )
        yield ent.id


@pytest_asyncio.fixture
async def owner_client(async_client: AsyncClient):
    """注册 owner 用户 + 建企业 + 企业登录，返回 (client, headers, enterprise_id, user_id)。"""
    r = await async_client.post(
        "/v1/auth/register",
        json={"username": "owner", "email": "owner@x.com", "password": "Owner1234"},
    )
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]

    async with _bootstrap_enterprise(uid, "Acme Inc", "acme") as eid:
        r = await async_client.post(
            "/v1/auth/login/enterprise",
            json={
                "enterprise_id": eid,
                "identifier": "owner",
                "password": "Owner1234",
            },
        )
        assert r.status_code == 200, r.text
        token = r.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        yield async_client, headers, eid, uid
