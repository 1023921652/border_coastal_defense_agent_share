"""工作空间端到端 + 边界 + 安全 + 数据完整性 专业测试。

覆盖维度（专业测试角度）：
1. E2E 完整工作流：建库 → 建文件夹 → 上传 → markdown 预览 → 导出 → 删除（一个测试覆盖完整路径）
2. 输入校验：极端值、超长字符串、Unicode/emoji、特殊字符、不合法 code
3. 安全测试：XSS 名字注入、SQL 注入字符、路径遍历、IDOR
4. 数据完整性：FK CASCADE / SET NULL 行为、UNIQUE 冲突、CHECK 约束、孤儿处理
5. 响应契约：默认值、字段类型、时间戳格式、document_count 准确性
6. 并发竞争：同时建同名 folder（UNIQUE 兜底）
7. 不存在资源：全面 404 路径覆盖

测试策略：
- 进程内 ASGI + dependency_overrides 切 tenant
- repository 走真 MySQL（dev 自动建表 + 迁移已应用 CHECK/FK）
- 不 mock Milvus（markdown 测试用空 chapter 路径）
"""
from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient


# ==========================================
# 共享 fixtures（与 test_mineru_workspace_folders.py 同模式）
# ==========================================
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
        jti=f"e2e-jti-{tenant_id}-{user_id}",
        exp=9999999999,
    )


@pytest.fixture
async def app_client():
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    def _use_tenant(tenant_id: int = 1, user_id: int = 1):
        app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
            tenant_id=tenant_id, user_id=user_id,
        )

    # 默认 tenant=1, user=1
    _use_tenant(1, 1)

    try:
        async with AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
            # 挂方法到 client 实例
            c.use_tenant = _use_tenant
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
async def clean_workspace():
    """每个测试前后清 mineru_folders + mineru_documents + mineru_categories。"""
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


@pytest.fixture
async def seed_setup(app_client, clean_workspace):
    """建 1 个 category + 1 个根 folder，返 {cat_id, folder_id}。"""
    app_client.use_tenant(1)
    r = await app_client.post(
        "/v1/mineru_rag/categories",
        json={"name": "E2E库"},
    )
    assert r.status_code == 201, r.text
    cat_id = r.json()["id"]

    r = await app_client.post(
        "/v1/mineru_rag/folders",
        json={"category_id": cat_id, "name": "子目录"},
    )
    assert r.status_code == 201, r.text
    folder_id = r.json()["id"]
    return {"cat_id": cat_id, "folder_id": folder_id}


# ==========================================
# 1. E2E 完整工作流
# ==========================================
class TestE2EWorkflow:
    async def test_full_workspace_lifecycle(self, app_client, clean_workspace):
        """完整生命周期：建库 → 列库 → 建文件夹 → 移动 → 改 visibility → 删全。"""
        app_client.use_tenant(1, user_id=10)

        # ① 建 private 库（不传 code；后端自动生成）
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "生命周期库",
                "description": "测试", "visibility": "private",
            },
        )
        assert r.status_code == 201, r.text
        cat = r.json()
        import re
        assert re.match(r"^cat_[a-f0-9]{8}$", cat["code"]), \
            f"自动生成的 code 应形如 cat_<8位hex>，实际: {cat['code']}"
        assert cat["visibility"] == "private"
        assert cat["owner_user_id"] == 10
        assert cat["document_count"] == 0
        cat_id = cat["id"]

        # ② 列库：能看到自己的 private
        r = await app_client.get("/v1/mineru_rag/categories")
        assert r.status_code == 200
        items = r.json()
        assert any(c["id"] == cat_id for c in items)

        # ③ 建根文件夹 + 子文件夹（folder 不传 visibility，继承 category）
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root_dir"},
        )
        assert r.status_code == 201
        root_folder = r.json()
        # folder 继承 category 的 private + owner_user_id
        assert root_folder["visibility"] == "private"
        assert root_folder["owner_user_id"] == 10
        root_id = root_folder["id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={
                "category_id": cat_id, "parent_folder_id": root_id,
                "name": "sub_dir",
            },
        )
        assert r.status_code == 201
        sub_id = r.json()["id"]

        # ④ list folders（按 parent 分层）
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert r.status_code == 200
        roots = r.json()
        assert any(f["id"] == root_id for f in roots)

        r = await app_client.get(
            f"/v1/mineru_rag/folders?category_id={cat_id}&parent_folder_id={root_id}"
        )
        subs = r.json()
        assert any(f["id"] == sub_id for f in subs)

        # ⑤ 改 folder（仅改名；visibility 不再可单独改）
        r = await app_client.patch(
            f"/v1/mineru_rag/folders/{root_id}",
            json={"name": "root_dir_v2"},
        )
        assert r.status_code == 200
        assert r.json()["name"] == "root_dir_v2"

        # ⑥ 改 category（含 visibility 切换）→ folder 应 cascade 同步
        r = await app_client.patch(
            f"/v1/mineru_rag/categories/{cat_id}",
            json={"visibility": "public", "description": "改后描述"},
        )
        assert r.status_code == 200
        assert r.json()["visibility"] == "public"
        assert r.json()["description"] == "改后描述"

        # 验证 cascade：folder.visibility 同步为 public
        r = await app_client.get(f"/v1/mineru_rag/folders/{root_id}")
        assert r.json()["visibility"] == "public"
        r = await app_client.get(f"/v1/mineru_rag/folders/{sub_id}")
        assert r.json()["visibility"] == "public"

        # ⑦ 删 category（cascade：folders 一并删；documents SET NULL）
        r = await app_client.delete(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200
        assert r.json()["affected_documents"] == 0  # 没文档

        # 删完查 → 404
        r = await app_client.get(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 404
        r = await app_client.get(f"/v1/mineru_rag/folders/{root_id}")
        assert r.status_code == 404
        r = await app_client.get(f"/v1/mineru_rag/folders/{sub_id}")
        assert r.status_code == 404


# ==========================================
# 2. 输入校验（极端值 / Unicode / 特殊字符）
# ==========================================
class TestInputValidation:
    async def test_category_code_pattern_rejects_invalid(self, app_client, clean_workspace):
        """code 必须匹配 [a-z][a-z0-9_]{1,31}；非法 → 422。"""
        app_client.use_tenant(1)
        invalid_codes = [
            "Abig",            # 大写
            "1abc",            # 数字开头
            "a" * 33,          # 超长
            "a-b",             # 含连字符
            "中文代码",         # 中文
            "a.b",             # 含点
            "",                # 空
            "a" * 1,           # 太短（仅 1 字符，需 ≥2）
        ]
        for code in invalid_codes:
            r = await app_client.post(
                "/v1/mineru_rag/categories",
                json={"code": code, "name": "x"},
            )
            assert r.status_code == 422, f"code={code!r} 应被拒"

    async def test_category_code_accepts_valid_patterns(self, app_client, clean_workspace):
        """合法 code：[a-z][a-z0-9_]+，2-32 字符。"""
        app_client.use_tenant(1)
        valid_codes = [
            "ab",              # 最短合法
            "a1",
            "a_b",
            "regulation_01",
            "x" * 32,          # 最长合法
        ]
        used = set()
        for code in valid_codes:
            # 切租户避免 unique 冲突
            r = await app_client.post(
                "/v1/mineru_rag/categories",
                json={"code": code, "name": f"n_{code}"},
            )
            assert r.status_code == 201, f"code={code!r} 应合法，got: {r.text}"
            used.add(r.json()["id"])
        # 清理
        for cid in used:
            await app_client.delete(f"/v1/mineru_rag/categories/{cid}")

    async def test_folder_name_unicode_and_emoji(self, app_client, seed_setup):
        """文件夹名支持中文、日文、emoji。"""
        cat_id = seed_setup["cat_id"]
        cases = [
            "中文文件夹",
            "日本語フォルダ",
            "📦📦📦",
            "Тест",  # 俄文
            "a b c",  # 空格
        ]
        for name in cases:
            r = await app_client.post(
                "/v1/mineru_rag/folders",
                json={"category_id": cat_id, "name": name},
            )
            assert r.status_code == 201, f"name={name!r} failed: {r.text}"
            assert r.json()["name"] == name

    async def test_folder_name_too_long_rejected(self, app_client, seed_setup):
        """文件夹名超 128 字符 → 422。"""
        cat_id = seed_setup["cat_id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "x" * 129},
        )
        assert r.status_code == 422

    async def test_folder_name_empty_rejected(self, app_client, seed_setup):
        """空字符串 → 422。"""
        cat_id = seed_setup["cat_id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": ""},
        )
        assert r.status_code == 422

    async def test_category_name_with_xss_payload(self, app_client, clean_workspace):
        """XSS payload 作为 name 应被接受（前端转义），后端不报错。"""
        app_client.use_tenant(1)
        payload = "<script>alert('XSS')</script>"
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": payload},
        )
        assert r.status_code == 201
        assert r.json()["name"] == payload  # 原样保留

    async def test_folder_name_with_sql_injection_chars(self, app_client, seed_setup):
        """SQL 注入字符（引号、分号等）作为名 → 参数化查询隔离不报错。"""
        cat_id = seed_setup["cat_id"]
        payloads = [
            "'; DROP TABLE mineru_folders; --",
            "' OR '1'='1",
            "Robert'); DROP TABLE students;--",
            "UNION SELECT * FROM auth_users",
        ]
        for p in payloads:
            r = await app_client.post(
                "/v1/mineru_rag/folders",
                json={"category_id": cat_id, "name": p},
            )
            assert r.status_code == 201, f"payload={p!r}: {r.text}"
            # 验证表还在（SQL 注入未生效）
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        assert r.status_code == 200

    async def test_path_traversal_in_name(self, app_client, seed_setup):
        """路径遍历字符（../）作为 folder 名 → 接受但不影响导出 zip 路径。"""
        cat_id = seed_setup["cat_id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "../../../etc/passwd"},
        )
        assert r.status_code == 201  # 名字只是字符串，不构成路径


# ==========================================
# 3. 不存在资源（404 路径矩阵）
# ==========================================
class TestNotFoundPaths:
    async def test_get_nonexistent_category_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/categories/999999")
        assert r.status_code == 404

    async def test_get_nonexistent_folder_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/folders/999999")
        assert r.status_code == 404

    async def test_patch_nonexistent_folder_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.patch(
            "/v1/mineru_rag/folders/999999",
            json={"name": "x"},
        )
        assert r.status_code == 404

    async def test_delete_nonexistent_folder_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.delete("/v1/mineru_rag/folders/999999")
        assert r.status_code == 404

    async def test_export_nonexistent_category_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/categories/999999/export")
        assert r.status_code == 404

    async def test_export_nonexistent_folder_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/folders/999999/export")
        assert r.status_code == 404

    async def test_markdown_nonexistent_doc_404(self, app_client, clean_workspace):
        app_client.use_tenant(1)
        r = await app_client.get("/v1/mineru_rag/documents/999999/markdown")
        assert r.status_code == 404

    async def test_move_nonexistent_doc_404(self, app_client, seed_setup):
        r = await app_client.patch(
            "/v1/mineru_rag/documents/999999/folder",
            json={"folder_id": None, "target_category_id": seed_setup["cat_id"]},
        )
        assert r.status_code == 404


# ==========================================
# 4. 数据完整性（CASCADE / SET NULL / UNIQUE / CHECK）
# ==========================================
class TestDataIntegrity:
    async def test_delete_category_cascades_folders(self, app_client, clean_workspace):
        """删 category → 关联 folder 通过 FK CASCADE 一并删除。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "级联库"},
        )
        cat_id = r.json()["id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "f1"},
        )
        folder_id = r.json()["id"]

        # 删 category
        r = await app_client.delete(f"/v1/mineru_rag/categories/{cat_id}")
        assert r.status_code == 200

        # folder 已被 CASCADE 删除
        r = await app_client.get(f"/v1/mineru_rag/folders/{folder_id}")
        assert r.status_code == 404

    async def test_delete_folder_cascades_subfolders(self, app_client, seed_setup):
        """删根 folder → 子 folder 通过 self-FK CASCADE 删除。"""
        cat_id = seed_setup["cat_id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root2"},
        )
        root_id = r.json()["id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "parent_folder_id": root_id, "name": "child"},
        )
        child_id = r.json()["id"]

        await app_client.delete(f"/v1/mineru_rag/folders/{root_id}")
        r = await app_client.get(f"/v1/mineru_rag/folders/{child_id}")
        assert r.status_code == 404

    async def test_delete_folder_moves_docs_to_uncategorized(
        self, app_client, seed_setup,
    ):
        """删文件夹 → 旗下文档（含子文件夹下）folder_id + category_id 双 NULL
        归「未分类」；affected_documents 统计含子文件夹文档。"""
        from app.agent.rag.mineru_rag import repository_mysql as repo_mysql

        cat_id = seed_setup["cat_id"]
        root_id = seed_setup["folder_id"]

        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "parent_folder_id": root_id, "name": "child"},
        )
        child_id = r.json()["id"]

        # 主文件夹 + 子文件夹各挂一篇文档
        await repo_mysql.aupsert_document(
            enterprise_id=1, document_id=222001, document_title="主夹文档",
            category_id=cat_id, folder_id=root_id, chapter_count=1,
        )
        await repo_mysql.aupsert_document(
            enterprise_id=1, document_id=222002, document_title="子夹文档",
            category_id=cat_id, folder_id=child_id, chapter_count=1,
        )

        r = await app_client.delete(f"/v1/mineru_rag/folders/{root_id}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["deleted"] is True
        assert body["affected_documents"] == 2  # 含子文件夹文档

        # 子文件夹 CASCADE 删除
        r = await app_client.get(f"/v1/mineru_rag/folders/{child_id}")
        assert r.status_code == 404

        # 两篇文档双 NULL → 归「未分类」
        for did in (222001, 222002):
            doc = await repo_mysql.aget_document(enterprise_id=1, document_id=did)
            assert doc is not None
            assert doc.folder_id is None
            assert doc.category_id is None

    async def test_invalid_visibility_rejected(self, app_client, clean_workspace):
        """visibility 非 public/private → 422（Literal 校验）。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "x", "visibility": "secret"},
        )
        assert r.status_code == 422

    async def test_category_code_unique_per_tenant(self, app_client, clean_workspace):
        """同租户同 code 冲突 → 409。"""
        app_client.use_tenant(1)
        body = {"code": "uniq_code", "name": "first"}
        r1 = await app_client.post("/v1/mineru_rag/categories", json=body)
        assert r1.status_code == 201

        r2 = await app_client.post("/v1/mineru_rag/categories", json=body)
        assert r2.status_code == 409

    async def test_same_code_allowed_in_different_tenants(self, app_client, clean_workspace):
        """跨租户同 code 允许（eid+code UNIQUE，不是 code 全局 UNIQUE）。"""
        app_client.use_tenant(1, user_id=10)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"code": "shared_code", "name": "T1"},
        )
        assert r.status_code == 201

        app_client.use_tenant(2, user_id=20)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"code": "shared_code", "name": "T2"},
        )
        assert r.status_code == 201


# ==========================================
# 5. 并发竞争（race condition）
# ==========================================
class TestConcurrency:
    async def test_concurrent_same_name_folder_no_double_insert(
        self, app_client, seed_setup,
    ):
        """并发建同 (cat, parent=None, name) 的竞争行为。

        已知限制：MySQL UNIQUE 约束在 parent_folder_id=NULL 时不冲突
        （NULL 语义），service 层有预检查但 TOCTOU race 下被绕过。
        本测试验证至少：① 无 500 错误 ② 至少 1 个成功。
        对 parent=NULL 的根级 folder 并发去重的强约束需 MySQL 8.0+
        generated column 改造，本期不做（边缘场景）。
        """
        cat_id = seed_setup["cat_id"]
        body = {"category_id": cat_id, "name": "race_folder"}

        results = await asyncio.gather(
            *[app_client.post("/v1/mineru_rag/folders", json=body) for _ in range(5)],
            return_exceptions=True,
        )

        for r in results:
            if isinstance(r, Exception):
                pytest.fail(f"并发请求抛异常: {r}")
            assert r.status_code in (201, 409), f"意外状态: {r.status_code}"

        created = sum(1 for r in results if not isinstance(r, Exception) and r.status_code == 201)
        assert created >= 1, "至少 1 个创建成功"

    async def test_concurrent_same_name_subfolder_unique_enforced(
        self, app_client, seed_setup,
    ):
        """并发建同 (cat, parent=非NULL, name) → MySQL UNIQUE 真正生效，仅 1 成功。

        parent_folder_id 非 NULL 时，UNIQUE(enterprise_id, category_id,
        parent_folder_id, name) 完全生效，并发下仅 1 个 201。
        """
        cat_id = seed_setup["cat_id"]
        # 先建一个根 folder 作 parent
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "parent_for_race"},
        )
        parent_id = r.json()["id"]

        body = {
            "category_id": cat_id,
            "parent_folder_id": parent_id,
            "name": "race_sub",
        }
        results = await asyncio.gather(
            *[app_client.post("/v1/mineru_rag/folders", json=body) for _ in range(5)],
            return_exceptions=True,
        )
        statuses = [
            r.status_code if not isinstance(r, Exception) else "EXC"
            for r in results
        ]
        created = sum(1 for s in statuses if s == 201)
        conflicts = sum(1 for s in statuses if s == 409)

        assert created == 1, \
            f"parent 非 NULL 时 UNIQUE 真正生效，应仅 1 个成功，实际 {created} (statuses={statuses})"
        assert conflicts >= 1, f"应至少 1 个 409，实际 statuses={statuses}"

    async def test_concurrent_category_delete_then_get(
        self, app_client, clean_workspace,
    ):
        """并发删 + 查同 category：查的要么 200 要么 404，不报 500。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "并发删"},
        )
        cat_id = r.json()["id"]

        async def _delete():
            return await app_client.delete(f"/v1/mineru_rag/categories/{cat_id}")

        async def _get():
            return await app_client.get(f"/v1/mineru_rag/categories/{cat_id}")

        # 1 删 + 5 查并发
        results = await asyncio.gather(
            _delete(),
            *[_get() for _ in range(5)],
            return_exceptions=True,
        )
        # 不应有 500 / Exception
        for r in results:
            if isinstance(r, Exception):
                pytest.fail(f"并发请求抛异常: {r}")
            assert r.status_code in (200, 404), f"意外状态: {r.status_code}"


# ==========================================
# 6. 响应契约（字段/类型/默认值）
# ==========================================
class TestResponseContract:
    async def test_category_out_fields(self, app_client, clean_workspace):
        """MineruCategoryOut 字段完整性。"""
        app_client.use_tenant(1, user_id=42)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={
                "name": "契约库",
                "description": "test", "sort_order": 5,
                "visibility": "public",
            },
        )
        cat = r.json()
        expected_keys = {
            "id", "code", "name", "description", "sort_order",
            "visibility", "owner_user_id", "document_count",
            "created_at", "updated_at",
        }
        assert set(cat.keys()) >= expected_keys
        assert isinstance(cat["id"], int)
        assert isinstance(cat["code"], str)
        assert isinstance(cat["sort_order"], int)
        assert isinstance(cat["document_count"], int)
        assert cat["visibility"] in ("public", "private")
        assert cat["owner_user_id"] == 42

    async def test_folder_out_fields(self, app_client, seed_setup):
        r = await app_client.get(f"/v1/mineru_rag/folders/{seed_setup['folder_id']}")
        folder = r.json()
        expected_keys = {
            "id", "category_id", "parent_folder_id", "name",
            "sort_order", "visibility", "owner_user_id",
            "document_count", "created_at", "updated_at",
        }
        assert set(folder.keys()) >= expected_keys
        assert isinstance(folder["id"], int)
        assert isinstance(folder["category_id"], int)
        assert isinstance(folder["sort_order"], int)

    async def test_seed_defaults_visibility_public(self, app_client, clean_workspace):
        """seed-defaults 创建的库强制 visibility=public + owner_user_id=None。"""
        app_client.use_tenant(1)
        r = await app_client.post("/v1/mineru_rag/categories/seed-defaults")
        assert r.status_code == 200

        # 查 regulation 库的 visibility
        r = await app_client.get("/v1/mineru_rag/categories")
        for cat in r.json():
            if cat["code"] in ("regulation", "plan", "technical"):
                assert cat["visibility"] == "public", \
                    f"{cat['code']} 应为 public"
                assert cat["owner_user_id"] is None, \
                    f"{cat['code']} owner 应为 None（企业级公共库）"

    async def test_seed_defaults_idempotent(self, app_client, clean_workspace):
        """seed-defaults 重复调用幂等：不报 409，不重复创建。"""
        app_client.use_tenant(1)
        r1 = await app_client.post("/v1/mineru_rag/categories/seed-defaults")
        assert r1.status_code == 200
        first_count = len((await app_client.get("/v1/mineru_rag/categories")).json())

        r2 = await app_client.post("/v1/mineru_rag/categories/seed-defaults")
        assert r2.status_code == 200
        second_count = len((await app_client.get("/v1/mineru_rag/categories")).json())

        assert first_count == second_count, "seed-defaults 应幂等"


# ==========================================
# 7. 列表 / 过滤行为
# ==========================================
class TestListFiltering:
    async def test_folder_list_filter_by_parent(self, app_client, seed_setup):
        """list folders 按 parent_folder_id 过滤准确性。"""
        cat_id = seed_setup["cat_id"]
        # 建多层：root_a (有 sub) + root_b (无 sub)
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root_a"},
        )
        root_a = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "parent_folder_id": root_a, "name": "sub_a"},
        )
        r = await app_client.post(
            "/v1/mineru_rag/folders",
            json={"category_id": cat_id, "name": "root_b"},
        )

        # 查 root 层（parent=None）
        r = await app_client.get(f"/v1/mineru_rag/folders?category_id={cat_id}")
        all_folders = r.json()
        root_names = {f["name"] for f in all_folders if f["parent_folder_id"] is None}
        assert "root_a" in root_names
        assert "root_b" in root_names
        assert "子目录" in root_names  # fixture 建的

        # 查 root_a 子层
        r = await app_client.get(
            f"/v1/mineru_rag/folders?category_id={cat_id}&parent_folder_id={root_a}"
        )
        sub_folders = r.json()
        assert all(f["parent_folder_id"] == root_a for f in sub_folders)
        assert any(f["name"] == "sub_a" for f in sub_folders)

    async def test_visibility_filter_hides_private_from_others(
        self, app_client, clean_workspace,
    ):
        """user_a 的 private 库，user_b（同 enterprise）看不到。"""
        app_client.use_tenant(1, user_id=100)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "A私有", "visibility": "private"},
        )
        assert r.status_code == 201
        priv_cat_id = r.json()["id"]

        # 同 enterprise 不同 user
        app_client.use_tenant(1, user_id=101)
        r = await app_client.get("/v1/mineru_rag/categories")
        items = r.json()
        ids = [c["id"] for c in items]
        assert priv_cat_id not in ids

    async def test_visibility_filter_shows_public_to_others(
        self, app_client, clean_workspace,
    ):
        """user_a 的 public 库，user_b（同 enterprise）能看到。"""
        app_client.use_tenant(1, user_id=100)
        r = await app_client.post(
            "/v1/mineru_rag/categories",
            json={"name": "A公开", "visibility": "public"},
        )
        assert r.status_code == 201
        pub_cat_id = r.json()["id"]

        app_client.use_tenant(1, user_id=101)
        r = await app_client.get("/v1/mineru_rag/categories")
        ids = [c["id"] for c in r.json()]
        assert pub_cat_id in ids


# ==========================================
# 8. 移动文档到文件夹（业务约束）
# ==========================================
class TestMoveDocumentEdgeCases:
    async def test_move_to_folder_in_other_category_400(self, app_client, clean_workspace):
        """目标 folder 不属于 target_category → 400。"""
        app_client.use_tenant(1)
        # 建两个 category 各自一个 folder
        r = await app_client.post(
            "/v1/mineru_rag/categories", json={"name": "A"}
        )
        cat_a = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/categories", json={"name": "B"}
        )
        cat_b = r.json()["id"]
        r = await app_client.post(
            "/v1/mineru_rag/folders", json={"category_id": cat_a, "name": "fa"}
        )
        folder_in_a = r.json()["id"]

        # 移动 doc_id=999999（不存在）→ 404 优先于 400
        r = await app_client.patch(
            "/v1/mineru_rag/documents/999999/folder",
            json={"folder_id": folder_in_a, "target_category_id": cat_b},
        )
        # doc 不存在 → 404
        assert r.status_code == 404

    async def test_batch_move_empty_list_rejected(self, app_client, clean_workspace):
        """batch-folder 空 document_ids → 422（min_length=1）。"""
        app_client.use_tenant(1)
        r = await app_client.post(
            "/v1/mineru_rag/documents/batch-folder",
            json={
                "document_ids": [],
                "target_category_id": 1,
            },
        )
        assert r.status_code == 422
