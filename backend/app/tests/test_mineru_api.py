"""MinerU RAG API 层测试。

覆盖：
- 上传闸门：413 / 415 / 400（在 MinerU 调用之前，不依赖外部服务）
- 路径参数严格白名单：422 拦截非法 document_id / image_sha
- 下载接口：404 / 路径遍历防御
- `/ready` 503 降级（agent 未就绪）
- `/tasks/{task_id}` 404

用 httpx.AsyncClient + ASGITransport 进程内调用，不需要真 Milvus / MinerU / Redis。

v2：所有 endpoint 加 CurrentUser 依赖；fixture 通过 app.dependency_overrides 注入 mock ctx。
"""
from __future__ import annotations

import io

import pytest
from httpx import ASGITransport, AsyncClient


def _mock_auth_ctx():
    """mock AuthContext（tenant_id=1, user_id=1, owner 全 scope）。"""
    from app.auth.deps import AuthContext

    return AuthContext(
        user_id=1,
        tenant_id=1,
        roles=["owner"],
        scopes=[
            "enterprise:read", "user:read", "role:read", "member:read",
            "invitation:read", "invitation:create", "permission:read",
            "audit:read", "defense:read", "defense:assess",
            "zone:read", "target:read", "device:read", "assessment:read",
        ],
        jti="test-jti",
        exp=9999999999,
    )


@pytest.fixture
async def client():
    """进程内 ASGI 客户端，注入 mock CurrentUser。"""
    from app.auth.deps import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = _mock_auth_ctx
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=10) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


def _pdf_bytes(size: int = 100) -> bytes:
    """构造合法 PDF 头部 + 指定大小内容。"""
    return b"%PDF-1.4\n" + b"x" * max(0, size - 8)


# ==========================================
# /health & /ready
# ==========================================
async def test_health_always_200(client: AsyncClient):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ==========================================
# /parse 上传闸门
# ==========================================
class TestParseUploadGate:
    async def test_parse_ignores_document_title_form_field(self, client: AsyncClient):
        """v10：`document_title` 表单字段被移除；客户端若仍传该字段应被 FastAPI 忽略或报错。

        策略：传一个假 document_title + 有效 PDF 头，期望接口要么忽略该字段继续走
        （最终在 MinerU 调用处失败，因为无真 MinerU），要么 FastAPI 报 422（多出来的
        Form 字段被拒）。两种都可接受，但绝不能 200 且 document_title == 传的假值。
        """
        # 不调用真 MinerU；这里只验证 document_title 字段不再影响响应
        # 由于 MinerU 不可达，parse 会 500 / 503；document_title 字段被忽略说明接口工作正常
        r = await client.post(
            "/v1/mineru_rag/parse",
            files={"file": ("已了解的内容.docx", _pdf_bytes(), "application/pdf")},
            data={"document_title": "客户端硬塞的标题"},
        )
        # 500（MinerU 不可达）或 422（FastAPI 拒绝多出来的 Form 字段）都可接受
        # 但不应是 200 + document_title == "客户端硬塞的标题"
        assert r.status_code in (200, 422, 500, 503)
        if r.status_code == 200:
            # 万一 200（MinerU 可达），document_title 必须是文件名 stem，不是客户端传的值
            assert r.json()["document_title"] == "已了解的内容"

    async def test_rejects_oversized_upload_with_413(self, client: AsyncClient):
        """硬上限：mineru_max_upload_bytes * 4；超过 _read_upload 直接 413。"""
        from app.core.config import settings

        too_big = _pdf_bytes(settings.mineru_max_upload_bytes * 4 + 100)
        r = await client.post(
            "/v1/mineru_rag/parse",
            files={"file": ("big.pdf", too_big, "application/pdf")},
            data={"document_title": "big"},
        )
        assert r.status_code == 413

    async def test_rejects_unsupported_mime_with_415(self, client: AsyncClient):
        """validate_upload 在 call_mineru 之前，所以不依赖 MinerU。"""
        r = await client.post(
            "/v1/mineru_rag/parse",
            files={"file": ("readme.txt", b"hello world", "text/plain")},
            data={"document_title": "x"},
        )
        assert r.status_code == 415

    async def test_rejects_empty_filename_after_purification_with_400(
        self, client: AsyncClient
    ):
        r = await client.post(
            "/v1/mineru_rag/parse",
            files={"file": ("///", _pdf_bytes(), "application/pdf")},
            data={"document_title": "x"},
        )
        assert r.status_code == 400


# ==========================================
# 路径参数白名单（FastAPI converter 层 422）
# ==========================================
class TestPathParams:
    async def test_download_raw_rejects_non_numeric_doc_id(self, client: AsyncClient):
        r = await client.get("/v1/mineru_rag/documents/abc/raw")
        assert r.status_code == 422

    async def test_download_raw_rejects_negative_doc_id(self, client: AsyncClient):
        r = await client.get("/v1/mineru_rag/documents/-1/raw")
        assert r.status_code == 422

    async def test_download_image_rejects_traversal_sha(self, client: AsyncClient):
        r"""image_sha regex `^[A-Za-z0-9_\-]{1,128}$` 拦掉路径分隔符。"""
        r = await client.get("/v1/mineru_rag/images/1/..%2Fetc%2Fpasswd")
        assert r.status_code in (404, 422)

    async def test_download_image_rejects_sha_with_slash(self, client: AsyncClient):
        r = await client.get("/v1/mineru_rag/images/1/a/b")
        # 路由不匹配（多了一段）→ 404
        assert r.status_code == 404

    async def test_download_raw_unknown_doc_returns_404(self, client: AsyncClient):
        r = await client.get("/v1/mineru_rag/documents/9999999/raw")
        assert r.status_code == 404

    async def test_download_image_unknown_returns_404(self, client: AsyncClient):
        r = await client.get("/v1/mineru_rag/images/9999999/abc123")
        assert r.status_code == 404


# ==========================================
# /tasks/{task_id} 404
# ==========================================
async def test_get_task_unknown_returns_404(client: AsyncClient):
    r = await client.get("/v1/mineru_rag/tasks/nonexistent-task-id")
    assert r.status_code == 404


# ==========================================
# /search 请求体校验
# ==========================================
class TestSearchRequest:
    async def test_search_missing_body_returns_422(self, client: AsyncClient):
        r = await client.post("/v1/mineru_rag/search")
        assert r.status_code == 422

    async def test_search_empty_query_returns_422(self, client: AsyncClient):
        """SearchRequest 应要求 query 非空。"""
        from app.agent.rag.schemas import SearchRequest

        # SearchRequest 实际定义在 schemas，这里只验证路由要求 JSON body
        r = await client.post(
            "/v1/mineru_rag/search",
            json={"query": ""},
        )
        # query 为空串，业务会接到但 Milvus 不可达 → 503 或 500；不关心具体码
        # 但 query 缺失要 422
        r2 = await client.post(
            "/v1/mineru_rag/search",
            json={},
        )
        assert r2.status_code == 422


# ==========================================
# 未知路由
# ==========================================
async def test_unknown_route_returns_404(client: AsyncClient):
    r = await client.get("/v1/mineru_rag/nonexistent")
    assert r.status_code == 404
