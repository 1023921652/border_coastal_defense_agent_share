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
from app.api.v1 import insight as insight_api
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
    """trace buffer / 仿真状态 / overview 研判轮 TTL 缓存整态归零，防跨用例串味。"""
    recorder.reset_for_test()
    simulation_state.reset_for_test()
    insight_api._pipeline_cache = None
    yield
    recorder.reset_for_test()
    simulation_state.reset_for_test()
    insight_api._pipeline_cache = None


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
    _mock_round_reads(monkeypatch)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            body = r.json()
            assert body["code"] == 0
            data = body["data"]
            assert set(data) >= {"ts", "running", "tick", "tracks", "card",
                                 "operator_log", "window_targets", "pipeline", "supervisor"}
            assert data["card"] is None and data["tracks"] == []
            assert data["operator_log"] == {"items": []}
            assert data["window_targets"] == [] and data["pipeline"] is None
            assert data["supervisor"] == {"broadcasts": [], "demand_tasks": []}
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
    _mock_round_reads(monkeypatch)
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
    _mock_round_reads(monkeypatch)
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


# ---------- overview 新三节：窗口目标 / 研判轮全景 / W1 调度摘要 ----------


def _mock_round_reads(monkeypatch, *, pipeline=None, broadcasts=None, demand=None):
    """打桩研判轮两读函数（默认空态），防 no_db_reset 用例触真 DB。"""
    monkeypatch.setattr(
        "app.trace.repository.alatest_round_outputs",
        AsyncMock(return_value=pipeline),
    )
    monkeypatch.setattr(
        "app.trace.repository.arecent_summaries",
        AsyncMock(side_effect=lambda a, i, l: (
            (broadcasts or []) if "maritime_agent" in i else (demand or [])
        )),
    )


class _FakeRegistry:
    """track_registry 替身：snapshot 返回 {tid: [点 dict 时间升序]}。"""

    def __init__(self, snap):
        self._snap = snap

    async def snapshot(self):
        return self._snap


def test_endpoint_window_targets_latest_point(monkeypatch):
    """窗口节：每 tid 取最新点映射 WindowTarget 字段（多目标旧点不外发）。"""
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    _mock_round_reads(monkeypatch)
    monkeypatch.setattr(
        "app.api.v1.insight.track_registry",
        _FakeRegistry({
            "T-17": [
                {"name": "旧", "type": "missile_boat", "iff": "hostile",
                 "domain": "vessel", "position": {"x": 1}, "motion": {"speed": 1},
                 "timestamp": 100},
                {"name": "不明导弹快艇", "type": "missile_boat", "iff": "hostile",
                 "domain": "vessel", "position": {"x": 2, "y": 3},
                 "motion": {"speed": 18.0, "heading": 270}, "timestamp": 101},
            ],
            "T-21": [
                {"name": "侦察船", "type": "recon_ship", "iff": "unknown",
                 "domain": "vessel", "position": {"x": 9}, "motion": {"speed": 3},
                 "timestamp": 200},
            ],
        }),
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            wt = r.json()["data"]["window_targets"]
            assert [t["tid"] for t in wt] == ["T-17", "T-21"]
            assert wt[0]["name"] == "不明导弹快艇" and wt[0]["timestamp"] == 101
            assert wt[0]["position"] == {"x": 2, "y": 3}
    finally:
        app.dependency_overrides.clear()


def test_endpoint_pipeline_and_supervisor_pass_through(monkeypatch):
    """研判节/W1 摘要节：pipeline 与 supervisor 透传 + TTL 缓存命中（mock 只查一次）。"""
    pipeline = {
        "trace_id": "maritime-graph-t1", "round_ts": "2026-11-13T10:00:00",
        "intents": {"T-17": {"tid": "T-17", "intent": {}}},
        "threats": {"T-17": {"tid": "T-17", "threat": {}}},
        "agent_card": {"headline": "h", "synthesis_text": "s"},
        "spans": [{"interface": "maritime_round", "ok": True}],
    }
    broadcasts = [{"interface": "maritime_agent", "ts": "t", "ok": True,
                   "duration_ms": 2, "output_summary": "headline"}]
    demand = [{"interface": "coa_agent", "ts": "t", "ok": True,
               "duration_ms": 9, "output_summary": "方案已下发"}]
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    latest = AsyncMock(return_value=pipeline)
    monkeypatch.setattr("app.trace.repository.alatest_round_outputs", latest)
    monkeypatch.setattr(
        "app.trace.repository.arecent_summaries",
        AsyncMock(side_effect=lambda a, i, l: (
            broadcasts if "maritime_agent" in i else demand
        )),
    )

    _auth_override()
    try:
        with TestClient(app) as client:
            r1 = client.get("/api/v1/agent/insight/overview")
            r2 = client.get("/api/v1/agent/insight/overview")
            assert r1.status_code == 200 and r2.status_code == 200
            data = r2.json()["data"]
            assert data["pipeline"]["trace_id"] == "maritime-graph-t1"
            assert data["pipeline"]["spans"][0]["interface"] == "maritime_round"
            assert data["supervisor"]["broadcasts"][0]["output_summary"] == "headline"
            assert data["supervisor"]["demand_tasks"][0]["interface"] == "coa_agent"
            # TTL 5s 内第二次请求命中缓存——三查各只执行一次
            assert latest.await_count == 1
    finally:
        app.dependency_overrides.clear()


def test_endpoint_pipeline_failure_degrades(monkeypatch):
    """研判节故障不拖垮其余节：pipeline=None + supervisor 空态，端点仍 200。"""
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        "app.trace.repository.alatest_round_outputs",
        AsyncMock(side_effect=RuntimeError("db boom")),
    )
    simulation_state.latest_card = {"situation_id": "3", "priority": "P1",
                                    "headline": "y", "targets": []}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["pipeline"] is None
            assert data["supervisor"] == {"broadcasts": [], "demand_tasks": []}
            assert data["card"]["situation_id"] == "3"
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
