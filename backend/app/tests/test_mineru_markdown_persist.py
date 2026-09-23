"""raw_files.save_markdown / read_markdown + service._rewrite_image_urls 单元测试。

覆盖：
- save_markdown + read_markdown 往返一致性
- read_markdown 文件不存在返 None
- save_markdown 原子写（无 .tmp 残留）
- save_markdown 5 MiB 截断（truncated WARN）
- _rewrite_image_urls：基本 / 多扩展 / alt 保留 / 已绝对路径不动 / 嵌入 markdown 文本

注意：save_original / save_markdown 都在 `settings.mineru_raw_files_dir` 下；
本测试用真实文件系统，但限定到专用 doc_id 区段（900000-900099）防污染。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest


# 测试专用 doc_id 区段（与业务 CRC32 doc_id 不冲突）
_TEST_DOC_ID = 900001


@pytest.fixture
def clean_test_doc():
    """每个测试前后清 raw_files/{_TEST_DOC_ID}/ 整目录。"""
    from app.agent.rag.mineru_rag import raw_files

    raw_files.cleanup_document(_TEST_DOC_ID)
    yield _TEST_DOC_ID
    raw_files.cleanup_document(_TEST_DOC_ID)


# ==========================================
# save_markdown / read_markdown 往返
# ==========================================
class TestSaveReadMarkdown:
    def test_round_trip(self, clean_test_doc: int):
        from app.agent.rag.mineru_rag import raw_files

        md = "# 标题\n\n这是一段测试 markdown，含表格：\n\n| A | B |\n|---|---|\n| 1 | 2 |\n"
        raw_files.save_markdown(document_id=clean_test_doc, markdown=md)

        out = raw_files.read_markdown(clean_test_doc)
        assert out is not None
        assert out == md

    def test_read_returns_none_when_missing(self, clean_test_doc: int):
        from app.agent.rag.mineru_rag import raw_files

        # 未调 save_markdown → 文件不存在
        assert raw_files.read_markdown(clean_test_doc) is None

    def test_save_creates_document_md_file(self, clean_test_doc: int):
        from app.agent.rag.mineru_rag import raw_files

        raw_files.save_markdown(document_id=clean_test_doc, markdown="x")
        # 文件名固定为 document.md
        from app.agent.rag.parser._paths import safe_resolve
        target = safe_resolve(raw_files._base_dir(), clean_test_doc, "document.md")
        assert target.is_file()

    def test_atomic_write_no_tmp_residue(self, clean_test_doc: int):
        """原子写后不应残留 .tmp 文件。"""
        from app.agent.rag.mineru_rag import raw_files

        raw_files.save_markdown(document_id=clean_test_doc, markdown="hello")
        doc_dir = raw_files._doc_dir(clean_test_doc)
        tmp_files = list(doc_dir.glob("*.tmp"))
        assert tmp_files == [], f"残留 .tmp 文件: {tmp_files}"

    def test_empty_markdown_raises(self, clean_test_doc: int):
        """空字符串不写盘（防落盘空文件误导 fallback 判定）。"""
        from app.agent.rag.mineru_rag import raw_files

        with pytest.raises(ValueError):
            raw_files.save_markdown(document_id=clean_test_doc, markdown="")

    def test_overwrite_existing(self, clean_test_doc: int):
        """重复调 save_markdown 覆盖旧内容（更新文档场景）。"""
        from app.agent.rag.mineru_rag import raw_files

        raw_files.save_markdown(document_id=clean_test_doc, markdown="v1")
        raw_files.save_markdown(document_id=clean_test_doc, markdown="v2 更新")
        assert raw_files.read_markdown(clean_test_doc) == "v2 更新"

    def test_truncate_over_5mib(self, clean_test_doc: int):
        """超 5 MiB 截断不抛。"""
        from app.agent.rag.mineru_rag import raw_files

        # 构造 6 MiB 字符串（ASCII，1 byte/char）
        big = "x" * (6 * 1024 * 1024)
        raw_files.save_markdown(document_id=clean_test_doc, markdown=big)
        out = raw_files.read_markdown(clean_test_doc)
        assert out is not None
        # 截断到 5 MiB
        assert len(out.encode("utf-8")) == 5 * 1024 * 1024


# ==========================================
# _rewrite_image_urls
# ==========================================
class TestInlineImageRefs:
    """_inline_image_refs_as_data_urls：把相对图片引用替换为 base64 data URL。

    Mock raw_files.read_image 防止依赖真实磁盘文件（独立于 TestMarkdownEndpointReadsDisk）。
    """

    @pytest.fixture
    def fake_image_path(self, tmp_path, monkeypatch):
        """mock raw_files.read_image 返回 tmp_path/{sha}.jpg，含 1x1 JPEG bytes。"""
        from app.agent.rag.mineru_rag import raw_files

        # 最小合法 JPEG（SOI + EOI）
        JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\xff\xd9"

        def _fake_read_image(document_id, image_sha):
            # 与 raw_files.read_image 签名一致；sha 非法时仍返路径（测试简化）
            p = tmp_path / f"{image_sha}.jpg"
            p.write_bytes(JPEG_BYTES)
            return p

        monkeypatch.setattr(raw_files, "read_image", _fake_read_image)
        return tmp_path

    def test_inlines_jpg_as_data_url(self, fake_image_path):
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        out = _inline_image_refs_as_data_urls(
            markdown="![](images/abc123.jpg)", document_id=42,
        )
        assert out.startswith("![](data:image/jpeg;base64,")
        assert "images/abc123.jpg" not in out

    def test_inlines_html_img_tag_syntax(self, fake_image_path):
        """HTML <img src="images/..."> 也被替换（MinerU 表格常用 HTML）。"""
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        md = '<img src="images/abc.jpg" alt="图"/>'
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert 'src="data:image/jpeg;base64,' in out
        assert "images/abc.jpg" not in out

    def test_missing_image_keeps_original_ref(self, monkeypatch):
        """盘上无图 → 保留原引用（不抛错；浏览器显示 broken icon）。"""
        from app.agent.rag.mineru_rag import raw_files
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        monkeypatch.setattr(raw_files, "read_image", lambda *a, **kw: None)

        md = "![](images/missing_sha.jpg)"
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out == md  # 原样保留

    def test_multiple_extensions(self, fake_image_path):
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        exts = ["jpg", "jpeg", "png", "gif", "webp", "bmp"]
        # 大小写混合也支持（regex IGNORECASE）
        for ext in exts + [e.upper() for e in exts]:
            md = f"![](images/sha.{ext})"
            out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
            assert "data:image/jpeg;base64," in out, f"扩展名 {ext} 未替换: {out}"

    def test_ignores_absolute_http_url(self, fake_image_path):
        """http(s):// 绝对 URL 不动（regex 只匹配 images/ 相对路径片段）。"""
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        md = "![](https://example.com/images/abc.jpg)"
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out == md

    def test_ignores_data_url(self, fake_image_path):
        """data: 内联 base64 不动（防双重替换）。"""
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        md = '![](data:image/png;base64,iVBORw0KGgo=)'
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out == md

    def test_preserves_alt_text(self, fake_image_path):
        """markdown `![alt](url)` 的 alt 文本保留。"""
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        md = "![图表 1](images/xyz.png)"
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out.startswith("![图表 1](data:image/jpeg;base64,")

    def test_multiple_images_in_markdown(self, fake_image_path):
        """多图全部替换，不同 sha 各自映射；其他文本保留。"""
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        md = """# 标题

正文。

![](images/aaa.jpg)

中间。

![图B](images/bbb.png)
"""
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out.count("data:image/jpeg;base64,") == 2
        assert "images/aaa.jpg" not in out
        assert "images/bbb.png" not in out
        assert "正文。" in out
        assert "中间。" in out

    def test_empty_markdown_returns_empty(self, fake_image_path):
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        assert _inline_image_refs_as_data_urls(markdown="", document_id=1) == ""

    def test_read_bytes_io_error_keeps_original(self, tmp_path, monkeypatch):
        """read_bytes 抛 OSError → 保留原引用（异常隔离）。"""
        from app.agent.rag.mineru_rag import raw_files
        from app.agent.rag.mineru_rag.service import _inline_image_refs_as_data_urls

        # fake path：read_bytes 故意抛
        bad_path = tmp_path / "abc.jpg"
        bad_path.write_bytes(b"fake")

        class _BadPath:
            def read_bytes(self):
                raise OSError("simulated disk failure")

        monkeypatch.setattr(
            raw_files, "read_image", lambda *a, **kw: _BadPath(),
        )
        md = "![](images/abc.jpg)"
        out = _inline_image_refs_as_data_urls(markdown=md, document_id=1)
        assert out == md  # 异常隔离：保留原引用


# ==========================================
# Markdown 端点优先读盘（集成测试）
# ==========================================
class TestMarkdownEndpointReadsDisk:
    """验证 GET /documents/{id}/markdown 优先读盘 + base64 inline。

    Mock `_rebuild_markdown_from_milvus` 防止真实 Milvus 依赖。
    """

    async def _seed_doc(self, *, eid: int, doc_id: int, title: str) -> None:
        from app.agent.rag.mineru_rag import repository_mysql as repo_mysql
        await repo_mysql.aupsert_document(
            enterprise_id=eid, document_id=doc_id, document_title=title,
            chapter_count=3,
        )

    async def test_endpoint_returns_base64_data_url(
        self, app_client_markdown, clean_workspace_markdown,
    ):
        """盘上有 document.md + 真图 → 端点返 base64 内联（绕过 <img> 鉴权限制）。"""
        from app.agent.rag.mineru_rag import raw_files

        DOC_ID = 900012
        app_client_markdown.use_tenant(1)
        await self._seed_doc(eid=1, doc_id=DOC_ID, title="带图文档")

        # 落盘 .md + 真图（直接 save_images 走标准路径）
        md = "# 测试\n\n![](images/abc123.jpg)\n"
        raw_files.save_markdown(document_id=DOC_ID, markdown=md)
        # 最小 JPEG bytes
        JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\xff\xd9"
        raw_files.save_images({"abc123": JPEG}, document_id=DOC_ID)

        try:
            r = await app_client_markdown.get(f"/v1/mineru_rag/documents/{DOC_ID}/markdown")
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["document_id"] == DOC_ID
            assert body["document_title"] == "带图文档"
            # markdown 中含 base64 data URL
            assert "data:image/jpeg;base64," in body["markdown"]
            # 原相对路径被替换
            assert "images/abc123.jpg" not in body["markdown"]
        finally:
            raw_files.cleanup_document(DOC_ID)

    async def test_endpoint_missing_image_keeps_ref(
        self, app_client_markdown, clean_workspace_markdown,
    ):
        """盘上 .md 引用图但盘上无图文件 → 端点返原引用（异常隔离，200 不抛）。"""
        from app.agent.rag.mineru_rag import raw_files

        DOC_ID = 900013
        app_client_markdown.use_tenant(1)
        await self._seed_doc(eid=1, doc_id=DOC_ID, title="缺图文档")

        md = "![](images/missing_sha.jpg)"
        raw_files.save_markdown(document_id=DOC_ID, markdown=md)

        try:
            r = await app_client_markdown.get(f"/v1/mineru_rag/documents/{DOC_ID}/markdown")
            assert r.status_code == 200, r.text
            body = r.json()
            # 原引用保留（无 base64）
            assert "images/missing_sha.jpg" in body["markdown"]
            assert "data:image" not in body["markdown"]
        finally:
            raw_files.cleanup_document(DOC_ID)

    async def test_endpoint_fallbacks_to_milvus_when_disk_missing(
        self, app_client_markdown, clean_workspace_markdown, monkeypatch,
    ):
        """盘上无 document.md → fallback Milvus 重建（mock 防真实 Milvus）。"""
        from app.agent.rag.mineru_rag import service

        DOC_ID = 900011
        app_client_markdown.use_tenant(1)
        await self._seed_doc(eid=1, doc_id=DOC_ID, title="旧文档")

        async def _fake_rebuild(*, eid, document_id):
            return "## 重建章节\nMilvus 重建内容", 5

        monkeypatch.setattr(service, "_rebuild_markdown_from_milvus", _fake_rebuild)

        r = await app_client_markdown.get(f"/v1/mineru_rag/documents/{DOC_ID}/markdown")
        assert r.status_code == 200, r.text
        body = r.json()
        assert "Milvus 重建内容" in body["markdown"]
        assert body["chapter_count"] == 5


# ==========================================
# 共享 fixtures（与 test_mineru_workspace_markdown 同模式）
# ==========================================
def _make_auth_ctx(tenant_id: int = 1, user_id: int = 1):
    from app.auth.deps import AuthContext
    return AuthContext(
        user_id=user_id, tenant_id=tenant_id, roles=["owner"],
        scopes=[
            "enterprise:read", "user:read", "role:read", "member:read",
            "defense:read", "defense:assess", "zone:read", "target:read",
            "device:read", "assessment:read",
        ],
        jti=f"test-jti-{tenant_id}-{user_id}", exp=9999999999,
    )


@pytest.fixture
async def app_client_markdown():
    from app.auth.deps import get_current_user
    from app.main import app
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)

    class _W:
        def __init__(self, c):
            self._c = c

        def __getattr__(self, n):
            return getattr(self._c, n)

        def use_tenant(self, tenant_id, user_id=1):
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=10) as c:
            yield _W(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def clean_workspace_markdown():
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
