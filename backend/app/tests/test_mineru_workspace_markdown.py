"""工作空间 markdown 预览测试（从 Milvus chapter 拼接）。

覆盖：
- 文档无 chapter → markdown="" + chapter_count=0
- 跨租户访问 → 404
- Milvus 不可达 → 503（依赖环境，可能跳过）
- 文档不存在 → 404

注意：完整的 markdown 拼接需要 Milvus 真实数据；本测试覆盖错误路径 +
schema 校验，正常路径留待 e2e 手动验证。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


def _make_auth_ctx(tenant_id: int = 1, user_id: int = 1):
    from app.auth.deps import AuthContext
    return AuthContext(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["owner"],
        scopes=[
            "enterprise:read", "user:read", "role:read", "member:read",
            "defense:read", "defense:assess", "zone:read", "target:read",
            "device:read", "assessment:read",
        ],
        jti=f"test-jti-{tenant_id}-{user_id}",
        exp=9999999999,
    )


@pytest.fixture
async def app_client():
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    class _W:
        def __init__(self, c: AsyncClient):
            self._c = c

        def __getattr__(self, n):
            return getattr(self._c, n)

        def use_tenant(self, tenant_id: int, user_id: int = 1):
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=10) as c:
            yield _W(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def clean_workspace():
    from sqlalchemy import delete
    from app.agent.rag.mineru_rag.models import (
        MineruCategory, MineruDocument, MineruFolder,
    )
    from app.db.mysql.session import async_session_factory

    async def _purge():
        async with async_session_factory() as s:
            async with s.begin():
                await s.execute(delete(MineruDocument))
                await s.execute(delete(MineruFolder))
                await s.execute(delete(MineruCategory))

    await _purge()
    yield
    await _purge()


async def _seed_doc_direct(*, enterprise_id: int, document_id: int, title: str):
    from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
    await repo_mysql.aupsert_document(
        enterprise_id=enterprise_id,
        document_id=document_id,
        document_title=title,
        chapter_count=0,
    )


class TestMarkdownPreview:
    async def test_unknown_document_returns_404(
        self, app_client, clean_workspace,
    ):
        """MySQL 元信息里没有这个 doc → 404。"""
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/documents/9999999/markdown")
        assert r.status_code == 404

    async def test_cross_tenant_document_returns_404(
        self, app_client, clean_workspace,
    ):
        """eid=1 的文档，eid=2 访问 → 404。"""
        app_client.use_tenant(1)
        await _seed_doc_direct(
            enterprise_id=1, document_id=8888, title="隔离文档",
        )

        app_client.use_tenant(2)
        r = await app_client.get("/v1/mineru_rag/documents/8888/markdown")
        assert r.status_code == 404

    async def test_no_chapter_returns_empty_markdown(
        self, app_client, clean_workspace,
    ):
        """文档存在但 Milvus 中无 chapter → 200 + markdown="" + chapter_count=0。

        Milvus 不可达时返 503（环境依赖）；这里只在 Milvus 可达时验证。
        """
        app_client.use_tenant(1)
        await _seed_doc_direct(
            enterprise_id=1, document_id=7777, title="空文档",
        )
        r = await app_client.get("/v1/mineru_rag/documents/7777/markdown")
        # 200：Milvus 可达 + 无 chapter
        # 503：Milvus 不可达
        # 404 不应出现（doc 已 seed）
        assert r.status_code in (200, 503), r.text
        if r.status_code == 200:
            body = r.json()
            assert body["document_id"] == 7777
            assert body["document_title"] == "空文档"
            assert body["chapter_count"] == 0
            assert body["markdown"] == ""
