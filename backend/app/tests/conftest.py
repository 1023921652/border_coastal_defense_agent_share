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


@pytest.fixture(autouse=True)
def _local_scenario_source(monkeypatch):
    """全测试隔离：想定/知识库拉取层打本地桩，杜绝单测真打 operator。

    maritime/coa/tracks 单测虽 mock 算子函数（af_assess_* 等），但
    afetch_scenario()/afetch_knowledge() 作为调用参数仍会求值并发起真 HTTP
    （operator 不可达时吃 connect timeout）。这里把 operators.afetch_* 替换为
    本地 deepcopy 并重置模块级缓存单例——生产代码路径零 HTTP、确定性。

    test_scenario_fetch.py 直测缓存类与装配链，其测试内 monkeypatch 晚于
    本 fixture 生效（同实例按序覆盖），不受影响。
    """
    import copy as _copy

    from app.agent.tool._shared import operators as _ops
    from app.agent.tracks import scenario as _scn

    async def _fake_scenario() -> dict:
        return _copy.deepcopy(_scn.DEFAULT_SCENARIO)

    async def _fake_knowledge() -> dict:
        return _copy.deepcopy(_scn.DEFAULT_DEFENSE_KNOWLEDGE)

    monkeypatch.setattr(_ops, "afetch_scenario", _fake_scenario)
    monkeypatch.setattr(_ops, "afetch_knowledge", _fake_knowledge)
    monkeypatch.setattr(
        _scn, "_scenario_cache",
        _scn._ScenarioCache("想定", _scn.DEFAULT_SCENARIO),
    )
    monkeypatch.setattr(
        _scn, "_knowledge_cache",
        _scn._ScenarioCache("知识库", _scn.DEFAULT_DEFENSE_KNOWLEDGE),
    )


@pytest_asyncio.fixture
async def async_client():
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver", timeout=10) as client:
        yield client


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
