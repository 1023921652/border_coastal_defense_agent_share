"""graph_rag 战术知识图谱集成测试（连真实 NebulaGraph，不可达整组 skip）。

覆盖：
- health 探活
- 金标端到端：profile("2317789") → 3 跳控制人 p_chen（置信度连乘 0.6075）、
  套牌时间线 3 条升序（含反向前身身份）、团伙 o_ring01 五成员、地缘 4 点降序
- 租户隔离：租户 2 查租户 1 金标 → 404（不泄露存在性）
- ensure-schema 幂等（二次 200）
- 注入防护：identifier 含引号/分号 → 422；路径 vid 白名单外 → 422
- 写入：顶点 201 / 同 vid 409 / 边端点不存在 404 / 正常边 201
- 浏览：列表分页 + target_type 过滤；单点详情 + 邻居
- 单元级（不依赖 Nebula）：escape_ngql_str 转义、validate_identifier、_to_http 矩阵

策略：进程内 ASGI + dependency_overrides 切换 tenant_id 模拟多租户；
session 级 fixture 完成 ensure_schema + seed 企业 1/2（幂等）。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

# ==========================================
# mock auth 工具（仿 test_mineru_categories）
# ==========================================


def _make_auth_ctx(tenant_id: int = 1, user_id: int = 1):
    from app.auth.deps import AuthContext

    return AuthContext(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["owner"],
        scopes=["defense:read", "target:read", "enterprise:read"],
        jti=f"test-jti-{tenant_id}-{user_id}",
        exp=9999999999,
    )


@pytest.fixture
async def app_client():
    """单 ASGI 客户端；测试内调 use_tenant(1) / use_tenant(2) 切换 tenant。"""
    from app.auth.deps import get_current_user
    from app.main import app

    transport = ASGITransport(app=app)

    class _ClientWrapper:
        def __init__(self, c: AsyncClient):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def use_tenant(self, tenant_id: int, user_id: int = 1):
            app.dependency_overrides[get_current_user] = lambda: _make_auth_ctx(
                tenant_id=tenant_id, user_id=user_id,
            )

    try:
        async with AsyncClient(
            transport=transport, base_url="http://test", timeout=30
        ) as c:
            yield _ClientWrapper(c)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture(scope="session")
async def graph_ready():
    """Nebula 可达性探测 + ensure_schema + seed 企业 1/2（幂等）。"""
    from app.agent.rag.graph_rag import service as graph_service

    try:
        await graph_service.ahealth()
    except Exception as e:  # noqa: BLE001 - 任何连接失败都整组 skip
        pytest.skip(f"NebulaGraph unreachable: {e}")
    await graph_service.aensure_schema_wrapped()
    await graph_service.aseed_enterprise(enterprise_id=1)
    await graph_service.aseed_enterprise(enterprise_id=2)


# ==========================================
# 集成：健康 / 金标 / 隔离
# ==========================================

class TestGraphProfile:
    async def test_health(self, app_client, graph_ready):
        app_client.use_tenant(1)
        resp = await app_client.get("/v1/graph/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["space"] == "bcd_graph_rag"
        assert data["latency_ms"] >= 0

    async def test_golden_profile_ship(self, app_client, graph_ready):
        """金标链路：3 跳控制人 / 团伙 / 套牌史 / 地缘一次性断言。"""
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/profile", json={"identifier": "2317789"}
        )
        assert resp.status_code == 200
        data = resp.json()

        assert data["surface_identity"]["vid"] == "t_MMSI2317789"
        assert data["surface_identity"]["target_type"] == "ship"

        # 控制人穿透：1..3 跳全前缀路径，终点 p_chen 端到端置信度 0.9*0.75*0.9
        controllers = data["controllers"]
        assert {c["controller"]["vid"] for c in controllers} == {
            "p_lin", "p_zheng", "p_chen",
        }
        chen = next(c for c in controllers if c["controller"]["vid"] == "p_chen")
        assert chen["hops"] == 3
        assert [s["vid"] for s in chen["steps"]] == [
            "t_MMSI2317789", "p_lin", "p_zheng", "p_chen",
        ]
        assert abs(chen["aggregated_confidence"] - 0.6075) < 1e-4

        # 团伙网络：o_ring01 五成员，via 含控制链三人
        ring = next(o for o in data["organizations"] if o["vid"] == "o_ring01")
        assert len(ring["members"]) == 5
        assert set(ring["via_persons"]) == {"p_lin", "p_zheng", "p_chen"}

        # 套牌时间线：含反向前身身份（2024-11），升序
        swaps = [s["swapped_at"] for s in data["sleeve_timeline"]]
        assert swaps == ["2024-11", "2025-06", "2025-08"]

        # 地缘规律：frequency 降序
        freqs = [g["total_frequency"] for g in data["geo_pattern"]]
        assert freqs == sorted(freqs, reverse=True)
        assert freqs[0] == 45
        assert len(freqs) >= 4

    async def test_profile_vehicle_chinese_plate(self, app_client, graph_ready):
        """中文车牌标识（validate_identifier 支持多字节合法字符）。"""
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/profile", json={"identifier": "闽A12345"}
        )
        assert resp.status_code == 200
        assert resp.json()["surface_identity"]["vid"] == "t_PLATE_MINA12345"

    async def test_profile_not_found(self, app_client, graph_ready):
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/profile", json={"identifier": "0000000"}
        )
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "graph_target_not_found"

    async def test_tenant_isolation(self, app_client, graph_ready):
        """租户 2 查租户 1 金标 → 404（等同不存在，不泄露存在性）。"""
        app_client.use_tenant(2)
        resp = await app_client.post(
            "/v1/graph/profile", json={"identifier": "2317789"}
        )
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "graph_target_not_found"

        # 租户 2 自有数据正常可见
        resp = await app_client.post(
            "/v1/graph/profile", json={"identifier": "9990001"}
        )
        assert resp.status_code == 200
        assert resp.json()["surface_identity"]["vid"] == "t_MMSI9990001"

    async def test_target_type_filter_mismatch(self, app_client, graph_ready):
        """identifier 存在但 target_type 不匹配 → 404。"""
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/profile",
            json={"identifier": "2317789", "target_type": "vehicle"},
        )
        assert resp.status_code == 404


# ==========================================
# 集成：浏览 / 写入 / 运维 / 注入
# ==========================================

class TestGraphBrowseAndWrite:
    async def test_list_targets_with_type_filter(self, app_client, graph_ready):
        app_client.use_tenant(1)
        resp = await app_client.get("/v1/graph/targets")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] >= 6
        assert any(i["vid"] == "t_MMSI2317789" for i in data["items"])

        resp = await app_client.get(
            "/v1/graph/targets", params={"target_type": "ship"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] >= 4
        assert all(i["target_type"] == "ship" for i in data["items"])

    async def test_vertex_detail_with_neighbors(self, app_client, graph_ready):
        app_client.use_tenant(1)
        resp = await app_client.get("/v1/graph/targets/p_chen")
        assert resp.status_code == 200
        data = resp.json()
        assert data["vertex"]["vid"] == "p_chen"
        assert data["vertex"]["tag"] == "person"
        # 出边 2 组织 + 入边 1 控制 → 至少 3 个邻居
        assert len(data["neighbors"]) >= 3
        assert all(
            n["direction"] in ("in", "out") for n in data["neighbors"]
        )

    async def test_vertex_detail_cross_tenant_404(self, app_client, graph_ready):
        app_client.use_tenant(2)
        resp = await app_client.get("/v1/graph/targets/p_chen")
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "graph_target_not_found"

    async def test_create_vertex_then_conflict(self, app_client, graph_ready):
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/targets",
            json={
                "vid": "t_probe_tmp1",
                "tag": "target",
                "props": {
                    "target_type": "vehicle", "name": "测试目标",
                    "disguise_id": "PROBE_TMP1",
                },
            },
        )
        assert resp.status_code == 201
        assert resp.json() == {"vid": "t_probe_tmp1", "tag": "target"}

        # 同 vid 重复写 → 409
        resp = await app_client.post(
            "/v1/graph/targets",
            json={"vid": "t_probe_tmp1", "tag": "target", "props": {}},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "graph_vertex_exists"

    async def test_create_vertex_rejects_unknown_column(self, app_client, graph_ready):
        """列白名单外的属性 → 422（防任意列写入）。"""
        app_client.use_tenant(1)
        resp = await app_client.post(
            "/v1/graph/targets",
            json={
                "vid": "t_probe_tmp2",
                "tag": "target",
                "props": {"evil_column": "x"},
            },
        )
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "graph_invalid_input"

    async def test_create_edge_endpoints_check(self, app_client, graph_ready):
        app_client.use_tenant(1)
        # 端点不存在 → 404（不泄露存在性）
        resp = await app_client.post(
            "/v1/graph/edges",
            json={
                "src_vid": "t_probe_tmp1",
                "dst_vid": "t_not_exist",
                "edge_type": "involved_in",
                "props": {},
            },
        )
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "graph_target_not_found"

        # 跨租户端点（企业 2 的探针船）→ 404
        resp = await app_client.post(
            "/v1/graph/edges",
            json={
                "src_vid": "t_probe_tmp1",
                "dst_vid": "t_MMSI9990001",
                "edge_type": "involved_in",
                "props": {},
            },
        )
        assert resp.status_code == 404

        # 正常写边 → 201
        resp = await app_client.post(
            "/v1/graph/edges",
            json={
                "src_vid": "t_probe_tmp1",
                "dst_vid": "l_port_ghost",
                "edge_type": "frequents",
                "props": {"frequency": 3, "time_window": "00:00-06:00"},
            },
        )
        assert resp.status_code == 201

    async def test_injection_identifier_rejected(self, app_client, graph_ready):
        """identifier 注入载荷 → 422（validate_identifier 拒绝引号/分号）。"""
        app_client.use_tenant(1)
        for payload in ["' OR 1=1", 'a"; DROP SPACE x', "a\tb"]:
            resp = await app_client.post(
                "/v1/graph/profile", json={"identifier": payload}
            )
            assert resp.status_code == 422, payload
            assert resp.json()["detail"]["code"] == "graph_invalid_input"

    async def test_injection_vid_path_rejected(self, app_client, graph_ready):
        """路径 vid 白名单外（引号/中文）→ FastAPI converter 层 422。"""
        app_client.use_tenant(1)
        for vid in ["a'b", "a b", "中文vid"]:
            resp = await app_client.get(f"/v1/graph/targets/{vid}")
            assert resp.status_code == 422, vid

    async def test_ensure_schema_idempotent(self, app_client, graph_ready):
        app_client.use_tenant(1)
        codes = []
        for _ in range(2):
            resp = await app_client.post("/v1/graph/admin/ensure-schema")
            assert resp.status_code == 200
            data = resp.json()
            codes.append((len(data["tags"]), len(data["edges"]), len(data["indexes"])))
        assert codes[0] == codes[1]
        assert codes[0] == (5, 5, 6)


# ==========================================
# 单元级（不依赖 NebulaGraph）
# ==========================================

class TestUnits:
    def test_escape_ngql_str(self):
        from app.agent.rag.graph_rag.nebula_client import escape_ngql_str

        assert escape_ngql_str("plain") == "plain"
        assert escape_ngql_str('a"b') == 'a\\"b'
        assert escape_ngql_str("a\\b") == "a\\\\b"
        assert escape_ngql_str("a'b") == "a\\'b"

    def test_validate_identifier(self):
        from app.agent.rag.graph_rag.repository import validate_identifier

        # 合法：ASCII / 中文车牌 / 下划线连字符
        assert validate_identifier("2317789") == "2317789"
        assert validate_identifier("闽A12345") == "闽A12345"
        assert validate_identifier("t_probe-1_2") == "t_probe-1_2"
        # 非法：空 / 超长 / 首尾空白 / 注入字符
        for bad in ["", "x" * 65, " abc", "a;b", 'a"b', "a'b", "a\\b", "a\tb", "a`b"]:
            with pytest.raises(ValueError):
                validate_identifier(bad)

    async def test_to_http_matrix(self, monkeypatch):
        """领域异常 → HTTPException 全矩阵映射（503 分支 mock 运维通知防脏写）。"""
        from app.agent.rag.graph_rag import exceptions as gexc
        from app.api.v1 import graph_rag as route

        async def _noop(*args, **kwargs):
            return None

        monkeypatch.setattr(route, "areport_service_error", _noop)
        ctx = _make_auth_ctx()

        matrix = [
            (gexc.GraphUnavailableError("down"), 503, "graph_unavailable"),
            (gexc.GraphTargetNotFoundError("nope"), 404, "graph_target_not_found"),
            (gexc.GraphVertexExistsError("dup"), 409, "graph_vertex_exists"),
            (gexc.GraphSchemaNotReadyError("no space"), 409, "graph_schema_not_ready"),
            (gexc.GraphQueryError("bad ngql"), 500, "graph_query_failed"),
            (gexc.GraphRagError("base"), 500, "graph_rag_error"),
            (ValueError("bad identifier"), 422, "graph_invalid_input"),
            (RuntimeError("boom"), 500, "graph_internal_error"),
        ]
        for exc, code, err_code in matrix:
            http_exc = await route._to_http(exc, ctx)
            assert http_exc.status_code == code, (exc, code)
            assert http_exc.detail["code"] == err_code, (exc, err_code)
