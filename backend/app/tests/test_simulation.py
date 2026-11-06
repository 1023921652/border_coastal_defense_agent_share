"""指控平台仿真（app/simulation + HTTP 端点）测试——纯内存，不起 Redis/MySQL。

覆盖：
- script.py 剧本数学（海警跨域协同五目标）：tick=0 起点、T-02 t=60 发现降高
  转向、T-03 t=120 前出占位、T-17 t=180 警告生效减速、T-21 背景恒速、
  全程 payload 可过 UpstreamEventStream 校验（extra=forbid 等边界）
- state.py：seq 单调、环形淘汰 truncated、since=-1 尾部窗口、coa_by_sid 只保 50
- card/coa-result 推送端点（免鉴权）：入 state 分流、extra 透传、structured|error
  二选一 422、缺必填 422；report-result 同语义 + report_by_sid 保 50
- task-log 端点（任务终结闭环）：latest_card 命中富字段确定性、MySQL 回源、
  未知 sid data=null
- router：未认证 401、/state 响应形状、start 幂等、stop 置停
- coa-request：派发参数、超长截断 500/300、免鉴权直连（认证预留）
- publisher：publish channel/payload 合法、单拍失败跳过、结束自动置停
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.agent.tracks.schemas import UpstreamEventStream
from app.core.config import settings
from app.simulation import publisher as publisher_mod
from app.simulation import state as state_mod
from app.simulation.script import (
    KN_MS,
    SCRIPT_MAX_TICKS,
    build_tick_payload,
)
from app.simulation.state import simulation_state

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
def _reset_singleton():
    simulation_state.reset_for_test()
    yield
    simulation_state.reset_for_test()


# ============ script.py 剧本数学 ============


def _target(payload: UpstreamEventStream, tid: str):
    return next(t for t in payload.targets if t.target_id == tid)


def test_script_tick0_is_start_position():
    p = build_tick_payload(0, int(time.time()))
    t01 = _target(p, "T-01")
    assert t01.position.x == -2.0
    assert t01.position.y == 2.0
    assert t01.iff == "friendly"
    assert t01.rcs == 5.5
    t17 = _target(p, "T-17")
    assert t17.position.x == 4.0
    assert t17.position.y == -7.0
    assert t17.iff == "unknown"
    assert t17.motion.speed == round(32 * KN_MS, 2)
    assert t17.motion.heading == 315.0
    assert t17.rcs == 0.3
    t21 = _target(p, "T-21")
    assert t21.iff == "unknown"
    assert t21.rcs == 8.0


def test_script_t02_detect_switches_at_tick60():
    """UAV 红外发现断点：t<60 盘旋搜索 alt250；t≥60 转向 270°、降高 150m。"""
    p59 = build_tick_payload(59, int(time.time()))
    t59 = _target(p59, "T-02")
    assert t59.domain == "air"
    assert t59.position.alt == 250.0
    assert t59.motion.speed == round(40 * KN_MS, 2)

    p60 = build_tick_payload(60, int(time.time()))
    t60 = _target(p60, "T-02")
    assert t60.domain == "air"
    assert t60.position.alt == 150.0
    assert t60.motion.heading == 270.0
    assert t60.motion.speed == round(30 * KN_MS, 2)


def test_script_t03_intercept_switches_at_tick120():
    """USV 占位断点：t<120 环形警戒 12kn；t≥120 加速 25kn 朝 230° 前出。"""
    p119 = build_tick_payload(119, int(time.time()))
    t119 = _target(p119, "T-03")
    assert t119.motion.speed == round(12 * KN_MS, 2)
    assert t119.iff == "friendly"

    p120 = build_tick_payload(120, int(time.time()))
    t120 = _target(p120, "T-03")
    assert t120.motion.speed == round(25 * KN_MS, 2)
    assert t120.motion.heading == 230.0


def test_script_t17_decelerates_at_tick180():
    """声光警告生效断点：t<180 32kn 直线突防；t≥180 减速 8kn（iff 恒 unknown）。"""
    p179 = build_tick_payload(179, int(time.time()))
    t179 = _target(p179, "T-17")
    assert t179.iff == "unknown"
    assert t179.motion.speed == round(32 * KN_MS, 2)
    assert t179.motion.heading == 315.0

    p180 = build_tick_payload(180, int(time.time()))
    t180 = _target(p180, "T-17")
    assert t180.iff == "unknown"
    assert t180.motion.speed == round(8 * KN_MS, 2)
    # 315°（西北）：x 递减、y 递增（朝锚地/领海线内侧）
    assert t180.position.x < t179.position.x
    assert t180.position.y > t179.position.y


def test_script_t21_background_constant():
    """背景商船恒 60° 12kn 直航。"""
    for tick in (0, 100, 200, SCRIPT_MAX_TICKS - 1):
        p = build_tick_payload(tick, int(time.time()))
        t21 = _target(p, "T-21")
        assert t21.motion.heading == 60.0
        assert t21.motion.speed == round(12 * KN_MS, 2)


def test_script_payload_validates_all_ticks():
    # 全程抽查（含三个阶段断点与安全阀末拍）：round trip 过 pydantic 契约
    for tick in (0, 1, 59, 60, 119, 120, 179, 180, 299, SCRIPT_MAX_TICKS - 1):
        payload = build_tick_payload(tick, 1790000000)
        stream = UpstreamEventStream.model_validate_json(payload.model_dump_json())
        assert len(stream.targets) == 5
        for t in stream.targets:
            assert 0.0 <= t.motion.heading <= 360.0
            assert t.motion.speed > 0.0
            assert t.rcs > 0.0
            if t.target_id == "T-02":
                assert t.domain == "air"
                assert t.position.alt > 0.0
            else:
                assert t.domain == "vessel"
                assert t.position.alt == 0.0
            assert 121.4 < t.position.lon < 121.9
            assert 31.0 < t.position.lat < 31.4


# ============ state.py ============


async def test_state_seq_monotonic_and_card_slot():
    st = state_mod.SimulationState()
    await st.append_frame({"type": "card", "data": {"situation_id": "1"}})
    await st.append_frame({"type": "coa_result", "situation_id": "1",
                           "structured": {"targets": []}})
    await st.append_frame({"type": "card", "data": {"situation_id": "2"}})
    assert [e["seq"] for e in st.events] == [1, 2, 3]
    assert st.latest_card == {"situation_id": "2"}
    assert "1" in st.coa_by_sid


async def test_state_snapshot_window_and_truncated():
    st = state_mod.SimulationState()
    for i in range(10):
        await st.append_frame({"type": "card", "data": {"i": i}})

    snap = st.snapshot(since=0, limit=100)
    assert len(snap["events"]) == 10
    assert snap["next_cursor"] == 10
    assert snap["truncated"] is False

    # 增量窗口：只回 seq > since
    snap = st.snapshot(since=7, limit=100)
    assert [e["seq"] for e in snap["events"]] == [8, 9, 10]

    # since=-1 取最近 limit 条
    snap = st.snapshot(since=-1, limit=3)
    assert [e["seq"] for e in snap["events"]] == [8, 9, 10]
    assert snap["next_cursor"] == 10

    # 环形淘汰：缓冲 500，压入 503 帧 → 头部 3 帧被淘汰
    for _ in range(493):
        await st.append_frame({"type": "card", "data": {}})
    assert len(st.events) == state_mod.EVENT_BUFFER_MAX
    assert st.events[0]["seq"] == 4

    snap = st.snapshot(since=1, limit=10)
    assert snap["truncated"] is True
    # 恰好连续（since == 环头 seq - 1）不算撕裂
    snap = st.snapshot(since=3, limit=10)
    assert snap["truncated"] is False


async def test_state_coa_keeps_recent_50():
    st = state_mod.SimulationState()
    for i in range(51):
        await st.append_frame(
            {"type": "coa_result", "situation_id": str(i),
             "structured": {"targets": []}}
        )
    assert len(st.coa_by_sid) == state_mod.COA_KEEP
    assert "0" not in st.coa_by_sid          # 最旧淘汰
    assert "50" in st.coa_by_sid             # 最新保留
    # 同 sid 重写更新内容不扩容
    await st.append_frame(
        {"type": "coa_result", "situation_id": "50",
         "structured": {"targets": [{"tid": "T-17"}]}}
    )
    assert st.coa_by_sid["50"]["structured"]["targets"][0]["tid"] == "T-17"
    assert len(st.coa_by_sid) == state_mod.COA_KEEP


def test_state_apply_tracks_flattens():
    st = state_mod.SimulationState()
    payload = build_tick_payload(5, 1790000000)
    st.apply_tracks(payload.targets)
    assert set(st.tracks) == {"T-01", "T-02", "T-03", "T-17", "T-21"}
    t17 = st.tracks["T-17"]
    assert t17["x"] == _target(payload, "T-17").position.x
    assert t17["speed"] == _target(payload, "T-17").motion.speed
    assert t17["timestamp"] == 1790000000


# ============ card / coa-result 推送端点（指控平台系统接口，免鉴权）============


async def test_push_card_no_auth_and_extras(async_client):
    r = await async_client.post(
        "/api/v1/c2/card",
        json={
            "situation_id": "9",
            "priority": "P0",
            "headline": "测试态势",
            "targets": [{"tid": "T-17"}],  # extra 字段透传
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "seq": 1}

    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "card"
    assert frame["data"]["situation_id"] == "9"
    assert frame["data"]["targets"] == [{"tid": "T-17"}]
    assert simulation_state.latest_card["situation_id"] == "9"


async def test_push_coa_result_success_frame(async_client):
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={
            "type": "coa_result",
            "situation_id": "7",
            "structured": {"situation_id": "7", "targets": [
                {"tid": "T-17", "tactic_ids": ["T04"]}
            ]},
            "card": {"priority": "P0", "headline": "x"},
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "seq": 1}
    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "coa_result"
    assert frame["structured"]["targets"][0]["tid"] == "T-17"
    assert simulation_state.coa_by_sid["7"] == frame


async def test_push_coa_result_error_frame(async_client):
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={"type": "coa_result", "situation_id": "8", "error": "生成失败"},
    )
    assert r.status_code == 200
    assert simulation_state.coa_by_sid["8"]["error"] == "生成失败"


async def test_push_endpoints_validation_422(async_client):
    # card 缺必填（priority/headline）
    r = await async_client.post(
        "/api/v1/c2/card", json={"situation_id": "1"}
    )
    assert r.status_code == 422
    # coa-result structured 与 error 必须恰给其一：都缺 / 都给
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situation_id": "1"}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={"situation_id": "1", "structured": {"targets": []}, "error": "y"},
    )
    assert r.status_code == 422
    # md 已废除：md-only 帧不再被接受（422）
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situation_id": "1", "md": "x"}
    )
    assert r.status_code == 422
    # report-result md 与 error 必须恰给其一：都缺 / 都给
    r = await async_client.post(
        "/api/v1/c2/report-result", json={"situation_id": "1"}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/report-result",
        json={"situation_id": "1", "md": "x", "error": "y"},
    )
    assert r.status_code == 422


async def test_push_report_result_success_and_error_frames(async_client):
    r = await async_client.post(
        "/api/v1/c2/report-result",
        json={
            "situation_id": "7",
            "md": "任务简报正文",
            "card": {"priority": "P1", "headline": "x"},
        },
    )
    assert r.status_code == 200
    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "report_result"
    assert frame["md"] == "任务简报正文"
    assert simulation_state.report_by_sid["7"] == frame

    r = await async_client.post(
        "/api/v1/c2/report-result",
        json={"situation_id": "8", "error": "生成失败"},
    )
    assert r.status_code == 200
    assert simulation_state.report_by_sid["8"]["error"] == "生成失败"


async def test_state_report_keeps_recent_50():
    st = state_mod.SimulationState()
    for i in range(51):
        await st.append_frame(
            {"type": "report_result", "situation_id": str(i), "md": f"m{i}"}
        )
    assert len(st.report_by_sid) == state_mod.REPORT_KEEP
    assert "0" not in st.report_by_sid          # 最旧淘汰
    assert "50" in st.report_by_sid             # 最新保留


# ============ task-log / report-result 端点（任务终结闭环，免鉴权）============


_CARD_FOR_LOG = {
    "situation_id": "37",
    "priority": "P1",
    "headline": "T-17 无AIS走私快艇逼近禁航区",
    "generated_at": "2026-11-05T15:00:00+08:00",
    "targets": [
        {
            "tid": "T-17", "name": "无AIS走私快艇", "iff": "hostile",
            "intent_label": "走私突防", "threat_index": 0.66,
            "threat_level_label": "高",
        },
        {
            "tid": "T-21", "name": "过路商船", "iff": "unknown",
            "intent_label": "过境", "threat_index": 0.30,
            "threat_level_label": "低",
        },
    ],
}


async def test_task_log_from_latest_card_rich_and_deterministic(async_client):
    """latest_card 命中路径：富字段（11 顶层键）+ 同 sid 确定性。"""
    await async_client.post(
        "/api/v1/c2/card",
        json={
            "situation_id": "37",
            "priority": "P1",
            "headline": "T-17 无AIS走私快艇逼近禁航区",
            "generated_at": "2026-11-05T15:00:00+08:00",
            "targets": _CARD_FOR_LOG["targets"],
        },
    )
    r1 = await async_client.get(
        "/api/v1/c2/task-log", params={"situation_id": "37"}
    )
    assert r1.status_code == 200
    data1 = r1.json()["data"]["data"]
    # 富字段契约：11 个顶层键全到位（执行记录全维度模拟）
    assert set(data1) == {
        "task", "outcome", "execution_timeline", "target_behavior",
        "comms_log", "sensor_events", "resource_consumption", "alerts",
        "kpis", "deviations", "weather",
    }
    assert data1["task"]["situation_id"] == "37"
    assert data1["task"]["priority"] == "P1"
    # 主要处置对象 = 威胁指数最高的目标（T-17 拦截处置、T-21 监视通过）
    tr = {t["tid"]: t for t in data1["outcome"]["target_results"]}
    assert "拦截" in tr["T-17"]["disposition"]
    assert "监视" in tr["T-21"]["disposition"]
    assert len(data1["execution_timeline"]) >= 8  # 发现→…→终结全阶段
    # 确定性：同 sid 同卡两次拉取恒一致（可重放）
    r2 = await async_client.get(
        "/api/v1/c2/task-log", params={"situation_id": "37"}
    )
    assert r2.json()["data"]["data"] == data1


async def test_task_log_unknown_sid_returns_null(async_client, monkeypatch):
    """未知 sid：回源 MySQL 亦无卡片 → data=null 返 200（GET 语义不抛）。"""
    from app.situation import repository as repo_mod

    async def fake_get(sid):
        return None

    monkeypatch.setattr(repo_mod, "get_card_by_uuid", fake_get)
    r = await async_client.get(
        "/api/v1/c2/task-log", params={"situation_id": "999"}
    )
    assert r.status_code == 200
    assert r.json()["data"]["data"] is None


async def test_task_log_falls_back_to_mysql(async_client, monkeypatch):
    """latest_card 未命中（重启/长周期）→ 回源 MySQL 取卡片生成日志。"""
    from app.situation import repository as repo_mod

    async def fake_get(sid):
        assert sid == "41"
        return _CARD_FOR_LOG | {"situation_id": "41"}

    monkeypatch.setattr(repo_mod, "get_card_by_uuid", fake_get)
    r = await async_client.get(
        "/api/v1/c2/task-log", params={"situation_id": "41"}
    )
    assert r.status_code == 200
    assert r.json()["data"]["data"]["task"]["situation_id"] == "41"


# ============ router（HTTP 端点）============


def _ctx():
    from app.auth.deps import AuthContext

    return AuthContext(
        user_id=101, tenant_id=11, roles=["owner"], scopes=["*"],
        jti="test-jti", exp=int(time.time()) + 3600,
    )


@pytest.fixture()
async def auth_client(async_client):
    from app.auth.deps import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = _ctx
    yield async_client
    app.dependency_overrides.pop(get_current_user, None)


async def test_router_requires_auth(async_client):
    for path in ("/api/v1/c2/state",):
        r = await async_client.get(path)
        assert r.status_code == 401
    r = await async_client.post("/api/v1/c2/script/start")
    assert r.status_code == 401
    r = await async_client.post("/api/v1/c2/script/stop")
    assert r.status_code == 401


async def test_router_state_shape(auth_client):
    simulation_state.apply_tracks(build_tick_payload(3, 1790000000).targets)
    await simulation_state.append_frame(
        {"type": "card", "data": {"situation_id": "1", "priority": "P2"}}
    )
    r = await auth_client.get("/api/v1/c2/state")
    assert r.status_code == 200
    # 信封契约：code=0 + data 内为快照体；report_by_sid 为任务终结闭环后落地的键
    body = r.json()["data"]
    assert r.json()["code"] == 0
    assert set(body) == {
        "running", "tick", "started_at", "tracks", "latest_card",
        "coa_by_sid", "report_by_sid", "events", "next_cursor", "truncated",
    }
    assert len(body["tracks"]) == 5
    assert body["latest_card"]["situation_id"] == "1"
    assert body["next_cursor"] == 1
    assert body["truncated"] is False

    # 增量：since=1（已消费 seq1）无新帧，next_cursor 保持
    r = await auth_client.get("/api/v1/c2/state?since=1")
    assert r.json()["data"]["events"] == []
    assert r.json()["data"]["next_cursor"] == 1


async def test_router_start_idempotent_and_stop(auth_client, monkeypatch):
    started = []

    def _fake_start_publisher():
        started.append(1)
        simulation_state.start_script()

    monkeypatch.setattr(
        publisher_mod, "start_publisher", _fake_start_publisher
    )

    r = await auth_client.post("/api/v1/c2/script/start")
    assert r.status_code == 200
    assert r.json()["data"] == {
        "already_running": False, "running": True, "tick": 0,
        "started_at": simulation_state.started_at,
    }

    # 已运行 → 幂等，不重复拉起
    r = await auth_client.post("/api/v1/c2/script/start")
    assert r.json()["data"]["already_running"] is True
    assert len(started) == 1

    r = await auth_client.post("/api/v1/c2/script/stop")
    assert r.status_code == 200
    assert r.json()["data"]["running"] is False
    assert simulation_state.running is False


# ============ coa-request HTTP 端点 ============


async def test_coa_request_dispatches_and_truncates(async_client, monkeypatch):
    from app.agent.subagent.coa_agent import service as coa_service
    from app.auth.deps import get_current_user
    from app.main import app

    calls: list[tuple[str, str, str]] = []

    async def _fake_gen(sid: str, suggestion: str, constraints: str) -> str:
        calls.append((sid, suggestion, constraints))
        return "md"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", _fake_gen)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.post(
            "/api/v1/agent/situation/coa-request",
            json={
                "situation_id": " 42 ",
                "suggestion": "指" * 600,
                "constraints": "约" * 400,
            },
        )
        assert r.status_code == 200
        assert r.json()["data"] == {"dispatched": True, "situation_id": "42"}

        # fire-and-forget 任务落地
        for _ in range(20):
            if calls:
                break
            await asyncio.sleep(0.01)
        assert calls == [(
            "42", "指" * 500, "约" * 300,
        )]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_request_rejects_blank_sid(async_client, monkeypatch):
    from app.auth.deps import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.post(
            "/api/v1/agent/situation/coa-request", json={"situation_id": "   "}
        )
        assert r.status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_request_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连派发成功（mock 防真 LLM 任务派发）。"""
    from app.agent.subagent.coa_agent import service as coa_service

    async def fake_dispatch(sid, suggestion="", constraints=""):
        return "ok"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", fake_dispatch)
    r = await async_client.post(
        "/api/v1/agent/situation/coa-request", json={"situation_id": "1"}
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"dispatched": True, "situation_id": "1"}


# ============ PUT /api/v1/agent/situation/{sid}/coa（指挥员修改后方案回写） ============


def _override_body(sid: str = "42") -> dict:
    return {
        "situation_id": sid,
        "targets": [
            {
                "tid": "T-17",
                "tactic_ids": ["T02", "T06"],
                "tactics": "抵近成像查证+航线封堵拦截",
                "soft_kills": [
                    {"unit_name": "舰载侦察无人机", "capability": "抵近成像侦察",
                     "distance_km": 0.5, "launch_t_s": 20, "pk_effective": 0.8},
                ],
                "intercept_layers": [
                    {"layer": 2, "layer_name": "第2层·中程", "unit_name": "无人拦截艇",
                     "capability": "航线封堵拦截", "launch_t_s": 30, "intercept_t_s": 90},
                ],
                "actions": [],
            }
        ],
    }


async def test_coa_override_requires_auth(async_client):
    r = await async_client.put(
        "/api/v1/agent/situation/42/coa", json=_override_body()
    )
    assert r.status_code == 401


async def test_coa_override_mismatch_sid_422(async_client):
    from app.auth.deps import get_current_user
    from app.main import app

    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.put(
            "/api/v1/agent/situation/41/coa", json=_override_body("42")
        )
        assert r.status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_override_not_found_404(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.put(
            "/api/v1/agent/situation/42/coa", json=_override_body()
        )
        assert r.status_code == 404
        assert "不存在" in r.json()["message"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_override_no_structured_400(async_client, monkeypatch):
    """尚无生成方案（无 structured）→ 400：override 前提是已有方案，
    且无 structured 的刷新帧会被 CoaResultPush structured|error 校验拒收。"""
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _record(sid):
        return {"situation_id": "42", "coa_structured_json": None,
                "coa_override_json": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.put(
            "/api/v1/agent/situation/42/coa", json=_override_body()
        )
        assert r.status_code == 400
        assert "尚无处置方案" in r.json()["message"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_override_success_writes_and_pushes(async_client, monkeypatch):
    """成功路径：写库 + 推帧刷新大屏（targets-only override 透传）。"""
    from app.agent.subagent.coa_agent import service as coa_service
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    record = {
        "situation_id": "42",
        "coa_structured_json": {"situation_id": "42", "targets": []},
        "coa_override_json": None, "coa_override_at": None,
        "card_json": {"headline": "h", "targets": [], "priority": "P0"},
    }
    written: list[tuple[str, dict]] = []

    async def _get(sid):
        return record

    async def _update(sid, override):
        written.append((sid, override))
        return True

    pushed: list[dict] = []

    async def _refresh(sid):
        pushed.append(sid)
        return True

    monkeypatch.setattr(situation_api, "get_coa_record", _get)
    monkeypatch.setattr(situation_api, "update_coa_override", _update)
    monkeypatch.setattr(coa_service, "refresh_override_and_publish", _refresh)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.put(
            "/api/v1/agent/situation/42/coa", json=_override_body()
        )
        assert r.status_code == 200
        assert r.json()["data"] == {"dispatched": True, "situation_id": "42"}
        # 写库收到完整 override（targets-only 透传）
        assert len(written) == 1 and written[0][0] == "42"
        assert written[0][1]["targets"][0]["tid"] == "T-17"
        assert written[0][1]["targets"][0]["tactic_ids"] == ["T02", "T06"]
        assert written[0][1]["targets"][0]["soft_kills"][0]["unit_name"] == "舰载侦察无人机"
        assert written[0][1]["targets"][0]["intercept_layers"][0]["layer"] == 2
        assert pushed == ["42"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


# ============ 任务终结闭环（GET task-complete / POST report-review） ============


async def test_task_complete_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连可达业务校验层（mock 查询 → 404）。"""
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.get(
        "/api/v1/agent/situation/task-complete", params={"situation_id": "42"}
    )
    assert r.status_code == 404
    assert "不存在" in r.json()["message"]


async def test_task_complete_not_found_404_and_no_coa_400(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _none(sid):
        return None

    async def _record(sid):
        return {"situation_id": "42", "coa_structured_json": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.get(
            "/api/v1/agent/situation/task-complete", params={"situation_id": "42"}
        )
        assert r.status_code == 404
        assert "不存在" in r.json()["message"]

        monkeypatch.setattr(situation_api, "get_coa_record", _record)
        r = await async_client.get(
            "/api/v1/agent/situation/task-complete", params={"situation_id": "42"}
        )
        assert r.status_code == 400
        assert "处置方案" in r.json()["message"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_task_complete_dispatches_report_agent(async_client, monkeypatch):
    """成功路径：预校验过 → fire-and-forget 激活简报生成 service。"""
    from app.agent.subagent.report_agent import service as report_service
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _record(sid):
        return {"situation_id": "42",
                "coa_structured_json": {"situation_id": "42", "targets": []},
                "card_json": {}}

    calls: list[str] = []

    async def _fake_gen(sid: str) -> None:
        calls.append(sid)

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    monkeypatch.setattr(report_service, "generate_and_dispatch", _fake_gen)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.get(
            "/api/v1/agent/situation/task-complete", params={"situation_id": " 42 "}
        )
        assert r.status_code == 200
        assert r.json()["data"] == {"dispatched": True, "situation_id": "42"}
        for _ in range(20):
            if calls:
                break
            await asyncio.sleep(0.01)
        assert calls == ["42"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_report_review_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连可达业务校验层（mock 查询 → 404）。"""
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 5},
    )
    assert r.status_code == 404
    assert "不存在" in r.json()["message"]


async def test_report_review_score_range_422(async_client):
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 0},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 6},
    )
    assert r.status_code == 422


async def test_report_review_contract_422(async_client):
    """pydantic 层契约：verdict 枚举 / 建议战术在库 / 不合理须意见 /
    tid 去重 / extra=forbid 拒脏键（旧 annotations 自由文本被拒）。"""
    bad_payloads = [
        # verdict 非法
        {"situation_id": "42", "score": 4, "target_reviews": [
            {"tid": "T-17", "verdict": "bad"}]},
        # 建议战术不在战术库
        {"situation_id": "42", "score": 4, "target_reviews": [
            {"tid": "T-17", "verdict": "unreasonable",
             "tactic_suggestion_ids": ["T99"], "tactic_note": "x"}]},
        # 判不合理但三意见全空
        {"situation_id": "42", "score": 4, "target_reviews": [
            {"tid": "T-17", "verdict": "unreasonable"}]},
        # target_reviews 内 tid 重复
        {"situation_id": "42", "score": 4, "target_reviews": [
            {"tid": "T-17", "verdict": "reasonable"},
            {"tid": "T-17", "verdict": "reasonable"}]},
        # extra=forbid 拒旧契约脏键
        {"situation_id": "42", "score": 4, "annotations": ["无"]},
    ]
    for payload in bad_payloads:
        r = await async_client.post(
            "/api/v1/agent/situation/report-review", json=payload
        )
        assert r.status_code == 422, payload


async def test_report_review_unknown_tid_422(async_client, monkeypatch):
    """端点层交叉校验：评审目标必须 ⊆ 实际下发方案 targets（override 优先）。"""
    from app.api.v1 import situation as situation_api

    async def _record(sid):
        return {
            "situation_id": "42",
            "coa_structured_json": {"situation_id": "42", "targets": [
                {"tid": "T-17", "tactic_ids": []}]},
            "coa_override_json": None,
            "card_json": {},
        }

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 4, "target_reviews": [
            {"tid": "T-17", "verdict": "reasonable"},
            {"tid": "T-99", "verdict": "unreasonable", "tactic_note": "x"}]},
    )
    assert r.status_code == 422
    assert "T-99" in r.json()["message"]


async def test_report_review_no_plan_400_and_query_error_500(
    async_client, monkeypatch
):
    from app.api.v1 import situation as situation_api

    async def _no_plan(sid):
        return {"situation_id": "42", "coa_structured_json": None,
                "coa_override_json": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _no_plan)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 4},
    )
    assert r.status_code == 400

    async def _boom(sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "get_coa_record", _boom)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 4},
    )
    assert r.status_code == 500


async def test_report_review_not_found_and_success(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    async def _record(sid):
        return {
            "situation_id": "42",
            "coa_structured_json": {"situation_id": "42", "targets": [
                {"tid": "T-17", "tactic_ids": ["T01"]},
                {"tid": "T-01", "tactic_ids": []}]},
            "coa_override_json": None,
            "card_json": {},
        }

    written: list[tuple[str, dict]] = []

    async def _update(sid, review):
        written.append((sid, review))
        return True

    monkeypatch.setattr(situation_api, "update_expert_review", _update)
    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 4, "comment": "y"},
    )
    assert r.status_code == 404

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situation_id": "42", "score": 4, "comment": "总评",
              "target_reviews": [
                  {"tid": "T-17", "verdict": "unreasonable",
                   "tactic_suggestion_ids": ["T04", "T06"],
                   "tactic_note": "应改为封堵", "equipment_note": "无人机前出"},
                  {"tid": "T-01", "verdict": "reasonable"}]},
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"saved": True, "situation_id": "42"}
    # 评审体全量落库（逐目标 verdict 与调整意见 + 审计字段 null）
    sid, review = written[0]
    assert sid == "42"
    assert review["score"] == 4 and review["comment"] == "总评"
    assert review["target_reviews"][0] == {
        "tid": "T-17", "verdict": "unreasonable",
        "tactic_suggestion_ids": ["T04", "T06"],
        "tactic_note": "应改为封堵", "equipment_note": "无人机前出",
    }
    assert review["target_reviews"][1]["verdict"] == "reasonable"
    assert review["reviewer_tenant_id"] is None and review["reviewer_user_id"] is None


# ============ GET /agent/situation/{sid}/coa 方案与评审回读 ============


async def test_coa_record_get_not_found_and_success(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 404
    assert "不存在" in r.json()["message"]

    async def _record(sid):
        return {
            "situation_id": "42",
            "coa_structured_json": {"situation_id": "42", "targets": [
                {"tid": "T-17", "tactic_ids": ["T01"]}]},
            "coa_override_json": {"situation_id": "42", "targets": [
                {"tid": "T-17", "tactic_ids": ["T03"]}]},
            "expert_review": {"score": 4, "target_reviews": []},
            "card_json": {"headline": "h"},
        }

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 200
    data = r.json()["data"]
    # 四键直传（评审 UI 取 override ?? structured 为实际下发版）
    assert data["situation_id"] == "42"
    assert data["structured"]["targets"][0]["tactic_ids"] == ["T01"]
    assert data["override"]["targets"][0]["tactic_ids"] == ["T03"]
    assert data["expert_review"]["score"] == 4
    assert "card_json" not in data


async def test_coa_record_get_none_fields_and_query_error(
    async_client, monkeypatch
):
    from app.api.v1 import situation as situation_api

    async def _record(sid):
        return {"situation_id": "42", "coa_structured_json": {"targets": []},
                "coa_override_json": None, "expert_review": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["override"] is None and data["expert_review"] is None

    async def _boom(sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "get_coa_record", _boom)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 500


# ============ publisher.py ============


class _FakeRedis:
    """记录 publish 调用；opts.fail_first 让首拍抛错走单拍跳过路径。"""

    def __init__(self, fail_first: bool = False):
        self.calls: list[tuple[str, str]] = []
        self.fail_first = fail_first
        self.failed_once = False
        self.attempts = 0

    async def publish(self, channel: str, message: str) -> int:
        self.attempts += 1
        if self.fail_first and not self.failed_once:
            self.failed_once = True
            raise RuntimeError("redis down")
        self.calls.append((channel, message))
        if self.attempts >= 2:
            simulation_state.stop_script()  # 第 2 拍（含失败拍）后置停退出
        return 1


async def _run_publisher(fake: _FakeRedis, monkeypatch) -> None:
    monkeypatch.setattr(publisher_mod, "str_redis_client", fake)
    monkeypatch.setattr(publisher_mod, "TICK_INTERVAL_SEC", 0.01)
    simulation_state.start_script()
    await publisher_mod.run_script_publisher()  # 直接协程跑，避免竞态


async def test_publisher_publishes_valid_payload(monkeypatch):
    fake = _FakeRedis()
    await _run_publisher(fake, monkeypatch)

    assert len(fake.calls) == 2
    channel, message = fake.calls[0]
    assert channel == settings.tracks_channel
    stream = UpstreamEventStream.model_validate_json(message)
    assert len(stream.targets) == 5
    # 本地航迹快照同步推进（两拍后 tick=2）
    assert simulation_state.tick == 2
    assert simulation_state.running is False   # 结束自动置停
    assert set(simulation_state.tracks) == {"T-01", "T-02", "T-03", "T-17", "T-21"}


async def test_publisher_skips_failed_tick(monkeypatch, caplog):
    fake = _FakeRedis(fail_first=True)
    await _run_publisher(fake, monkeypatch)

    # 首拍失败被跳过（WARN），第二拍成功，剧本不终止、拍号推进
    assert len(fake.calls) == 1
    assert simulation_state.tick == 2
