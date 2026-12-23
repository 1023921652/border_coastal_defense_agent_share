# 算子调用埋点（_acall → trace recorder）与智能体透视聚合端点测试。
# no_db_reset：纯内存单测（recorder buffer + simulation_state 进程单例），
# overview/L1 三端点的 DB 读路径一律 monkeypatch trace_repository，不触 MySQL。
import httpx
import pytest
from datetime import datetime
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


_TARGET = {"uuid": "T01", "type": "boat", "iff": "unknown",
           "rcs": 1.0, "track": [{"t": 0, "longitude": 121.6, "latitude": 31.2, "altitude": 0.0, "speed": 5.0},
                                 {"t": 1, "longitude": 121.601, "latitude": 31.2, "altitude": 0.0, "speed": 5.0}]}
_SCENARIO = {"name": "s", "enemySide": "north", "borderLabel": "L",
             "border": [[121.0, 31.0], [122.0, 31.0]], "assets": [], "zones": []}


@pytest.fixture(autouse=True)
def _reset_state():
    """trace buffer / 仿真状态 / overview TTL 缓存整态归零，防跨用例串味。"""
    recorder.reset_for_test()
    simulation_state.reset_for_test()
    insight_api._pipeline_cache = None
    insight_api._history_cache = None
    yield
    recorder.reset_for_test()
    simulation_state.reset_for_test()
    insight_api._pipeline_cache = None
    insight_api._history_cache = None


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
    resp_body = {"uuid": "T01", "intent": {"betp": {}}, "featuresSummary": {}}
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
    assert span["stage_no"] == 2
    assert span["target_id"] == "T01"
    assert span["ok"] is True
    assert span["error_text"] is None
    assert span["duration_ms"] >= 0
    assert span["request"]["target"]["uuid"] == "T01"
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
    assert span["request"]["target"]["uuid"] == "T01"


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
        lambda ep, pl: _FakeResponse(200, {"targetSummaries": []}),
    )
    await ops.af_assess_situation([_TARGET, {**_TARGET, "uuid": "T02"}], _SCENARIO)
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
            assert body["code"] == 200
            data = body["data"]
            assert set(data) >= {"ts", "running", "tick", "tracks", "card",
                                 "operator_log", "window_targets",
                                 "target_history"}
            assert data["card"] is None and data["tracks"] == []
            assert data["operator_log"] == {"items": []}
            assert data["window_targets"] == []
            assert data["target_history"] == {}
            # pipeline/supervisor 节已退役（直连链 + W1 改态势卡 AI 研判）
            assert "pipeline" not in data and "supervisor" not in data
    finally:
        app.dependency_overrides.clear()


def test_endpoint_aggregates_state_and_items(monkeypatch):
    """聚合：card 来自 simulation_state，items 来自 a_interface_items；
    tracks 已切航迹窗口（仿真 state 的 T01 不再进响应——track_registry
    真实例窗口为空，专测见 test_endpoint_tracks_from_window）。"""
    from app.agent.tracks.schemas import UpstreamTargetIncrement

    items = [{"seq": 7, "ts": "2026-11-11T10:00:00", "operator": "assess_intent",
              "tid": "T01", "duration_ms": 12, "ok": True, "error": None}]
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=items)
    )
    _mock_round_reads(monkeypatch)
    simulation_state.apply_tracks([UpstreamTargetIncrement(
        uuid="T01", type="boat", iff="unknown",
        rcs=1.0, longitude=121.6, latitude=31.2, altitude=0.0, speed=5.0,
        domain="surface", t=1,
    )])
    simulation_state.latest_card = {"situationId": "1",
                                    "headline": "h", "targets": [], "synthesis": {}}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["card"]["situationId"] == "1"
            # 仿真 state 的 tracks 残留不再外发（tracks 数据源已切航迹窗口）
            assert all(t["uuid"] != "T01" for t in data["tracks"])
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
    simulation_state.latest_card = {"situationId": "2",
                                    "headline": "x", "targets": []}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["card"]["situationId"] == "2"
            assert data["operator_log"] == {"items": []}
    finally:
        app.dependency_overrides.clear()


# ---------- overview 新节：窗口目标 / 目标研判历史 ----------


def _mock_round_reads(monkeypatch, *, history=None):
    """打桩目标研判历史读函数（默认空态），防 no_db_reset 用例触真 DB。

    曾同桩 alatest_round_outputs / arecent_summaries——直连研判链下
    supervisor 锚点 span 消失 + W1 改为态势卡 AI 研判，两查询已随
    pipeline/supervisor 节退役删除（2026-12-24）。"""
    monkeypatch.setattr(
        "app.situation.repository.arecent_target_history",
        AsyncMock(side_effect=lambda l: (history or {})),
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
                {"type": "boat", "iff": "hostile", "rcs": 0.8,
                 "domain": "surface", "t": 100,
                 "longitude": 121.6, "latitude": 31.2, "altitude": 0.0, "speed": 5.0},
                {"type": "boat", "iff": "hostile", "rcs": 0.9,
                 "domain": "surface", "t": 101,
                 "longitude": 121.61, "latitude": 31.21, "altitude": 0.0, "speed": 18.0},
            ],
            "T-21": [
                {"type": "uav", "iff": "unknown", "rcs": 0.3,
                 "domain": "air", "t": 200,
                 "longitude": 121.69, "latitude": 31.29, "altitude": 80.0, "speed": 3.0},
            ],
        }),
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            wt = r.json()["data"]["window_targets"]
            assert [t["uuid"] for t in wt] == ["T-17", "T-21"]
            # 每目标取最新点（t=101），旧点不外发；name/heading 已随 V1.0 契约删除
            assert wt[0]["t"] == 101 and wt[0]["rcs"] == 0.9
            assert wt[0]["longitude"] == 121.61
            assert wt[1]["domain"] == "air"
    finally:
        app.dependency_overrides.clear()


def test_endpoint_tracks_from_window(monkeypatch):
    """海图尾迹数据源 = 航迹窗口（含友方）：每目标最近 60 点升序展平，
    超限截断；仿真 state tracks 不再消费。"""
    def _pts(iff: str, n: int, t0: int):
        return [
            {"type": "boat", "iff": iff, "rcs": 0.8, "domain": "surface",
             "t": t0 + i, "longitude": 121.6 + i * 1e-4,
             "latitude": 31.2, "altitude": 0.0, "speed": 5.0}
            for i in range(n)
        ]

    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    _mock_round_reads(monkeypatch)
    monkeypatch.setattr(
        "app.api.v1.insight.track_registry",
        _FakeRegistry({
            "T-17": _pts("hostile", 65, 100),
            "T-01": _pts("friendly", 2, 300),
        }),
    )
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            tracks = data["tracks"]
            # 每目标点数上限 60（65 点截最近 60：t 从 105 起），含友方目标
            t17 = [p for p in tracks if p["uuid"] == "T-17"]
            assert len(t17) == 60 and t17[0]["t"] == 105 and t17[-1]["t"] == 164
            t01 = [p for p in tracks if p["uuid"] == "T-01"]
            assert len(t01) == 2 and all(p["iff"] == "friendly" for p in t01)
            # window_targets 同源含友方最新点
            assert {t["uuid"] for t in data["window_targets"]} == {"T-17", "T-01"}
    finally:
        app.dependency_overrides.clear()


def test_endpoint_target_history_pass_through(monkeypatch):
    """历史节：target_history（意图+威胁键）透传 + TTL 缓存命中；查询故障降级空 dict 不 5xx。"""
    history = {
        "T-17": [
            {"ts": "2026-11-23T10:01:00", "intentLabel": "观察侦察",
             "intentConfidence": 0.71, "threatIndex": 0.62,
             "threatLevel": "high", "threatLevelLabel": "重要",
             "intentBetp": [{"intent": "recon", "label": "观察侦察", "p": 0.71}],
             "threatCriteria": {"目标能力": 0.5, "意图威胁": 0.6,
                                "时空紧迫": 0.7, "要地价值": 0.8}},
            {"ts": "2026-11-23T10:00:30", "intentLabel": "接近进入",
             "intentConfidence": 0.64, "threatIndex": 0.35,
             "threatLevel": "moderate", "threatLevelLabel": "一般"},
        ],
    }
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    _mock_round_reads(monkeypatch, history=history)
    mock_hist = AsyncMock(return_value=history)
    monkeypatch.setattr("app.situation.repository.arecent_target_history", mock_hist)

    _auth_override()
    try:
        with TestClient(app) as client:
            r1 = client.get("/api/v1/agent/insight/overview")
            r2 = client.get("/api/v1/agent/insight/overview")
            assert r1.status_code == 200 and r2.status_code == 200
            data = r2.json()["data"]
            # 原样透传（最新在前由 repository 保证）；威胁三键随意图键同行
            assert data["target_history"] == history
            assert data["target_history"]["T-17"][0]["intentLabel"] == "观察侦察"
            assert data["target_history"]["T-17"][0]["threatLevelLabel"] == "重要"
            # TTL 10s 内第二次请求命中缓存——历史只查一次
            assert mock_hist.await_count == 1

            # 查询故障：降级空 dict，端点仍 200（其余节不受影响）
            monkeypatch.setattr(
                "app.situation.repository.arecent_target_history",
                AsyncMock(side_effect=RuntimeError("db boom")),
            )
            insight_api._history_cache = None
            r3 = client.get("/api/v1/agent/insight/overview")
            assert r3.status_code == 200
            assert r3.json()["data"]["target_history"] == {}
    finally:
        app.dependency_overrides.clear()


def test_endpoint_pipeline_and_supervisor_removed(monkeypatch):
    """防回归：pipeline/supervisor 节已退役——overview 响应不再含两键
    （直连链无 supervisor 锚点 span，W1 已改为态势卡 AI 研判面板）。"""
    monkeypatch.setattr(
        "app.trace.repository.a_interface_items", AsyncMock(return_value=[])
    )
    _mock_round_reads(monkeypatch)
    simulation_state.latest_card = {"situationId": "3",
                                    "headline": "y", "targets": []}

    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/overview")
            assert r.status_code == 200
            data = r.json()["data"]
            assert "pipeline" not in data
            assert "supervisor" not in data
            assert data["card"]["situationId"] == "3"
    finally:
        app.dependency_overrides.clear()


# ---------- L1 Trace 三端点 ----------

def test_traces_endpoint(monkeypatch):
    """/traces 返回链路聚合列表；查询故障降级空列表不 5xx。"""
    traces = [{"trace_id": "maritime-graph-1", "span_count": 5, "fail_count": 0,
               "stages": [1, 2], "root_name": "主控研判轮次"}]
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
              "payload": {"request": {"target": {"uuid": "T-17"}},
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
            assert data["payload"]["request"]["target"]["uuid"] == "T-17"

            amock.return_value = None
            assert client.get("/api/v1/agent/insight/spans/999").status_code == 404

            amock.side_effect = RuntimeError("boom")
            assert client.get("/api/v1/agent/insight/spans/3").status_code == 500
    finally:
        app.dependency_overrides.clear()


# ---------- /spans/search（W2/W3 历史条目定位后端路径） ----------

_SEARCH_ITEMS = [
    {"id": 42, "ts": "2026-11-11T10:00:05", "interface": "assess_situation",
     "name": "算子 assess_situation", "target_id": None, "ok": True,
     "duration_ms": 25, "trace_id": "maritime-direct-1"},
]


def test_span_search_endpoint_pass_through(monkeypatch):
    """/spans/search 透传检索结果；interfaces 逗号拆分、naive ts 原样解析。"""
    amock = AsyncMock(return_value=_SEARCH_ITEMS)
    monkeypatch.setattr("app.trace.repository.asearch_spans", amock)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get(
                "/api/v1/agent/insight/spans/search",
                params={
                    "interfaces": "assess_intent, assess_situation",
                    "target_id": "T-17",
                    "ts": "2026-11-11T10:00:00",
                    "limit": 3,
                },
            )
            assert r.status_code == 200
            assert r.json()["data"] == {"items": _SEARCH_ITEMS}
            args, kwargs = amock.call_args
            assert args[0] == ["assess_intent", "assess_situation"]  # 拆分+strip
            assert args[1] == "T-17"
            assert args[2] == datetime(2026, 11, 11, 10, 0, 0)  # naive 直解析
            assert kwargs == {"limit": 3}
    finally:
        app.dependency_overrides.clear()


def test_span_search_ts_aware_converted_to_naive_bj(monkeypatch):
    """带时区 ts 自动转北京 naive（DB 列口径）；非法 ts 容错按缺失（None）。"""
    # 返回非空防触发「窗口空回退」二次调用（回退调用 ts=None 会盖掉 call_args）
    amock = AsyncMock(return_value=_SEARCH_ITEMS)
    monkeypatch.setattr("app.trace.repository.asearch_spans", amock)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get(
                "/api/v1/agent/insight/spans/search",
                params={"interfaces": "assess_situation", "ts": "2026-11-11T02:00:00+00:00"},
            )
            assert r.status_code == 200
            assert amock.call_args.args[2] == datetime(2026, 11, 11, 10, 0, 0)

            amock.reset_mock()
            amock.return_value = _SEARCH_ITEMS
            r2 = client.get(
                "/api/v1/agent/insight/spans/search",
                params={"interfaces": "assess_situation", "ts": "not-a-time"},
            )
            assert r2.status_code == 200
            assert amock.call_args.args[2] is None
    finally:
        app.dependency_overrides.clear()


def test_span_search_empty_window_falls_back_to_latest(monkeypatch):
    """ts 窗口全落空 → 回退无条件最新（ts=None 二次调用），免前端二次往返。"""
    amock = AsyncMock(side_effect=[[], _SEARCH_ITEMS])
    monkeypatch.setattr("app.trace.repository.asearch_spans", amock)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get(
                "/api/v1/agent/insight/spans/search",
                params={"interfaces": "assess_situation", "ts": "2026-11-11T10:00:00"},
            )
            assert r.status_code == 200
            assert r.json()["data"] == {"items": _SEARCH_ITEMS}
            assert amock.await_count == 2
            assert amock.call_args.args[2] is None  # 回退调用 ts=None
    finally:
        app.dependency_overrides.clear()


def test_span_search_guards(monkeypatch):
    """interfaces 空 → 空 items 零查询；查询故障 → 200 空 items（降级不 5xx）。"""
    amock = AsyncMock(return_value=_SEARCH_ITEMS)
    monkeypatch.setattr("app.trace.repository.asearch_spans", amock)
    _auth_override()
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/agent/insight/spans/search")
            assert r.status_code == 200
            assert r.json()["data"] == {"items": []}
            assert amock.await_count == 0

            amock.side_effect = RuntimeError("boom")
            r2 = client.get(
                "/api/v1/agent/insight/spans/search",
                params={"interfaces": "assess_situation"},
            )
            assert r2.status_code == 200
            assert r2.json()["data"] == {"items": []}
    finally:
        app.dependency_overrides.clear()
