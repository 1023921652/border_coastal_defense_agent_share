# 算子调用埋点（_acall → trace recorder）与智能体透视聚合端点测试。
# no_db_reset：纯内存单测（recorder buffer + simulation_state 进程单例），
# overview/L1 三端点的 DB 读路径一律 monkeypatch trace_repository，不触 MySQL。
import httpx
import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock

from app.agent.tool._shared import operators as ops
from app.agent.tool._shared.exceptions import (
    OperatorHTTPError,
    OperatorTimeoutError,
)
from app.auth.deps import AuthContext, get_current_user
from app.core.config import settings
from app.main import app
from app.simulation.state import simulation_state
from app.trace import recorder

pytestmark = pytest.mark.no_db_reset


# ---------- fakes ----------

class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text or (str(json_data) if json_data is not None else "")

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class _FakeClient:
    """handler(endpoint, payload) -> _FakeResponse 或直接 raise httpx 异常。"""

    def __init__(self, handler):
        self.calls: list[tuple[str, dict | None]] = []
        self._handler = handler

    async def post(self, endpoint: str, json: dict | None = None):
        self.calls.append((endpoint, json))
        result = self._handler(endpoint, json)
        if isinstance(result, Exception):
            raise result
        return result

    async def get(self, endpoint: str):
        result = self._handler(endpoint, None)
        if isinstance(result, Exception):
            raise result
        return result


def _install_fake_client(monkeypatch, handler) -> _FakeClient:
    """打桩 operator httpx 客户端 + 静默运维通知（防真 IO）。"""
    client = _FakeClient(handler)

    async def _get():
        return client

    monkeypatch.setattr(ops, "get_operator_client", _get)
    monkeypatch.setattr(ops, "areport_service_error", AsyncMock())
    monkeypatch.setattr(settings, "operator_max_retries", 1)
    monkeypatch.setattr(settings, "operator_backoff_initial_sec", 0.0)
    return client


_TARGET = {"id": "T01", "name": "X", "type": "patrol_boat", "iff": "unknown",
           "rcs": 1.0, "track": [{"t": 0, "x": 1, "y": 1, "alt": 0, "speed": 0.005},
                                 {"t": 1, "x": 2, "y": 1, "alt": 0, "speed": 0.005}]}
_SCENARIO = {"name": "s", "center": [0, 0], "enemy_side": "north",
             "border_label": "L", "border": [], "assets": []}


@pytest.fixture(autouse=True)
def _reset_state():
    """trace buffer 与仿真状态整态归零，防跨用例串味。"""
    recorder.reset_for_test()
    simulation_state.reset_for_test()
    yield
    recorder.reset_for_test()
    simulation_state.reset_for_test()


def _spans() -> list[dict]:
    return list(recorder._BUFFER)


def _mock_auth_ctx() -> AuthContext:
    return AuthContext(
        user_id=1, tenant_id=1, roles=["owner"],
        scopes=["enterprise:read"], jti="test-jti", exp=9999999999,
    )


# ---------- _acall 埋点（buffer 级断言；落库读路径见 L1 端点组） ----------

async def test_span_recorded_on_success(monkeypatch):
    """成功调用：1 条 ok span，request/response 完整入 payload 键。"""
    resp_body = {"tid": "T01", "name": "X", "intent": {"betp": {}}, "features_summary": {}}
    _install_fake_client(
        monkeypatch, lambda ep, pl: _FakeResponse(200, resp_body)
    )
    out = await ops.af_assess_intent(_TARGET, _SCENARIO)
    assert out is resp_body

    spans = _spans()
    assert len(spans) == 1
    span = spans[0]
    assert span["interface"] == "assess_intent"
    assert span["agent"] == "operator"
    assert span["stage_no"] == 3
    assert span["target_id"] == "T01"
    assert span["ok"] is True
    assert span["error_text"] is None
    assert span["duration_ms"] >= 0
    assert span["request"]["target"]["id"] == "T01"
    assert span["response"] == resp_body


async def test_span_recorded_on_4xx(monkeypatch):
    """4xx 立即失败：ok=False 含 error 文本，request 仍入档（契约诊断）。"""
    _install_fake_client(
        monkeypatch,
        lambda ep, pl: _FakeResponse(422, {"error": {"code": "E_V", "message": "bad"}}),
    )
    with pytest.raises(OperatorHTTPError):
        await ops.af_assess_intent(_TARGET, _SCENARIO)

    span = _spans()[0]
    assert span["ok"] is False
    assert "422" in (span["error_text"] or "")
    assert span["request"]["target"]["id"] == "T01"


async def test_span_retry_exhausted_single_entry(monkeypatch):
    """网络错重试耗尽：仍 1 条（attempt 级不逐条记），ok=False。"""
    def handler(ep, pl):
        return httpx.ConnectError("conn refused")

    _install_fake_client(monkeypatch, handler)
    with pytest.raises(OperatorTimeoutError):
        await ops.af_assess_intent(_TARGET, _SCENARIO)

    spans = _spans()
    assert len(spans) == 1
    assert spans[0]["ok"] is False
    assert spans[0]["error_text"]


async def test_span_get_branch_not_recorded(monkeypatch):
    """GET 分发路径（payload=None）不埋点。"""
    _install_fake_client(monkeypatch, lambda ep, pl: _FakeResponse(200, {"data": 1}))
    await ops._acall("/api/v1/operators/scenario", None)
    assert _spans() == []


async def test_span_multi_target_tid_none(monkeypatch):
    """assess_situation 多目标算子 target_id=None（链路级 span 语义）。"""
    _install_fake_client(
        monkeypatch,
        lambda ep, pl: _FakeResponse(200, {"target_summaries": []}),
    )
    await ops.af_assess_situation([_TARGET, {**_TARGET, "id": "T02"}], _SCENARIO)
    span = _spans()[0]
    assert span["interface"] == "assess_situation"
    assert span["target_id"] is None


# ---------- GET /api/v1/agent/insight/* 端点（DB 读路径 monkeypatch） ----------

def _auth_override():
    app.dependency_overrides[get_current_user] = _mock_auth_ctx


def test_endpoint_requires_auth():
    """无 token 401（CurrentUser 强制鉴权）。"""
    with TestClient(app) as client:
        r = client.get("/api/v1/agent/insight/overview")
        assert r.status_code == 401


def test_endpoint_envelope_and_empty_shape(monkeypatch):
    """信封 {code:0,data} + 空态结构完整（字段缺席即空态的数据驱动契约）。"""
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            body = r.json()
            assert body["code"] == 0
            data = body["data"]
            assert set(data) >= {"ts", "running", "tick", "tracks", "card", "operator_log"}
            assert data["card"] is None and data["tracks"] == []
            assert data["operator_log"] == {"items": []}
    finally:
        app.dependency_overrides.clear()


def test_endpoint_aggregates_state_and_items(monkeypatch):
    """聚合：tracks/card 来自 simulation_state，items 来自 a_interface_items。"""
    from app.agent.tracks.schemas import UpstreamTargetIncrement

    items = [{"seq": 7, "ts": "2026-11-11T10:00:00", "operator": "assess_intent",
              "tid": "T01", "duration_ms": 12, "ok": True, "error": None}]
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=items)
    )
    simulation_state.apply_tracks([UpstreamTargetIncrement(
        target_id="T01", name="X", type="patrol_boat", iff="unknown",
        rcs=1.0, position={"x": 1, "y": 2, "lon": 121.6, "lat": 31.2, "alt": 0},
        motion={"speed": 5.0, "heading": 90}, domain="vessel", timestamp=1,
    )])
    simulation_state.latest_card = {"situation_id": "1", "priority": "P1",
                                    "headline": "h", "targets": [], "synthesis": {}}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["card"]["situation_id"] == "1"
            assert data["tracks"][0]["target_id"] == "T01"
            assert data["operator_log"]["items"][0]["operator"] == "assess_intent"
            assert data["operator_log"]["items"][0]["tid"] == "T01"
    finally:
        app.dependency_overrides.clear()


def test_endpoint_items_failure_degrades(monkeypatch):
    """流水节故障不拖垮态势节：operator_log 回落空 items，端点仍 200。"""
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items",
        AsyncMock(side_effect=RuntimeError("db boom")),
    )
    simulation_state.latest_card = {"situation_id": "2", "priority": "P2",
                                    "headline": "x", "targets": []}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["card"]["situation_id"] == "2"
            assert data["operator_log"] == {"items": []}
    finally:
        app.dependency_overrides.clear()


# ---------- L1 Trace 三端点 ----------

def test_traces_endpoint(monkeypatch):
    """/traces 返回链路聚合列表；查询故障降级空列表不 5xx。"""
    traces = [{"trace_id": "maritime-graph-1", "span_count": 5, "fail_count": 0,
               "stages": [1, 2], "root_name": "研判轮次"}]
    monkeypatch.setattr(
        "app.trace.repository.atraces", AsyncMock(return_value=traces)
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/traces")
            assert r.status_code == 200
            assert r.json()["data"]["items"][0]["trace_id"] == "maritime-graph-1"

            monkeypatch.setattr(
                "app.trace.repository.atraces",
                AsyncMock(side_effect=RuntimeError("boom")),
            )
            r2 = client.get("/api/v1/agent/insight/traces")
            assert r2.status_code == 200
            assert r2.json()["data"] == {"items": []}
    finally:
        app.dependency_overrides.clear()


def test_trace_spans_endpoint(monkeypatch):
    """/traces/{id}/spans 返回该链路 span 列表；故障降级空列表。"""
    spans = [{"id": 1, "stage_no": 1, "agent": "research",
              "interface": "tracks_window", "name": "航迹窗口快照",
              "target_id": None, "task_id": None, "ok": True, "duration_ms": 3,
              "input_summary": "T-17:6点", "output_summary": "组装 1 个",
              "error": None, "ts": "2026-11-11T10:00:00"}]
    monkeypatch.setattr(
        "app.trace.repository.aspans_by_trace", AsyncMock(return_value=spans)
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/traces/maritime-graph-1/spans")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["trace_id"] == "maritime-graph-1"
            assert data["items"][0]["interface"] == "tracks_window"

            monkeypatch.setattr(
                "app.trace.repository.aspans_by_trace",
                AsyncMock(side_effect=RuntimeError("boom")),
            )
            r2 = client.get("/api/v1/agent/insight/traces/maritime-graph-1/spans")
            assert r2.status_code == 200
            assert r2.json()["data"]["items"] == []
    finally:
        app.dependency_overrides.clear()


def test_span_detail_endpoint(monkeypatch):
    """/spans/{id} 单 span 详情含 payload；不存在 404；查询故障 500。"""
    detail = {"id": 3, "trace_id": "coa-1", "stage_no": 3, "agent": "operator",
              "interface": "assess_intent", "name": "算子 assess_intent",
              "target_id": "T-17", "task_id": None, "ok": True, "duration_ms": 8,
              "input_summary": "target=T-17", "output_summary": None, "error": None,
              "payload": {"request": {"target": {"id": "T-17"}},
                          "response": {"intent": {}}},
              "ts": "2026-11-11T10:00:00"}
    amock = AsyncMock(return_value=detail)
    monkeypatch.setattr("app.trace.repository.aspan_detail", amock)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/spans/3")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["payload"]["request"]["target"]["id"] == "T-17"

            amock.return_value = None
            assert client.get("/api/v1/agent/insight/spans/999").status_code == 404

            amock.side_effect = RuntimeError("boom")
            assert client.get("/api/v1/agent/insight/spans/3").status_code == 500
    finally:
        app.dependency_overrides.clear()
