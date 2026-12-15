"""指控平台仿真（app/simulation + HTTP 端点）测试——纯内存，不起 Redis/MySQL。

覆盖（契约对齐接口文档 V1.0）：
- script.py 剧本数学（海警跨域协同五目标，type 两值 uav/boat）：
  tick=0 起点、T-02 t=60 发现降高转向、T-03 t=120 前出占位、
  T-17 t=180 警告生效减速、T-21 背景恒速、全程 payload 可过
  UpstreamEventStream 校验（heading 已停报——方向断言改经纬航迹）
- state.py：seq 单调、环形淘汰 truncated、since=-1 尾部窗口、
  coa_by_sid/report_by_sid 各保 50（键 situationId/taskId）
- situation/coa-result/report-result 推送端点（免鉴权）：入 state 分流、
  extra 透传、coa 六键|error 恰一、report md|error 恰一、422 边界
- target-history 端点：窗口取材、lastMinutes 容错、未知 uuid 404、
  全超时 fallback 存量
- router：未认证 401、/state 响应形状、start 幂等、stop 置停
- coa-request：targets 派发、超长截断 500/300、免鉴权直连
- 任务链：POST /agent/task（taskId 指控携带 upsert 回显）、
  GET /agent/task-complete（404/500/派发简报）
- PUT/GET coa（五键 override 回写与回读）+ report-review（uuid 键）
- publisher：publish channel/payload 合法、单拍失败跳过、结束自动置停
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime

import pytest

from app.agent.tracks.schemas import UpstreamEventStream
from app.core.config import settings
from app.simulation import publisher as publisher_mod
from app.simulation import state as state_mod
from app.simulation.script import (
    COS_LAT,
    KN_MS,
    M_PER_DEG,
    ORIGIN_LAT,
    ORIGIN_LON,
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
    return next(t for t in payload.targets if t.uuid == tid)


def _lon(x: float) -> float:
    """局部平面 x(km) → 经度（度），镜像 script 的上报换算公式。"""
    return round(ORIGIN_LON + x * 1000.0 / (M_PER_DEG * COS_LAT), 6)


def _lat(y: float) -> float:
    return round(ORIGIN_LAT + y * 1000.0 / M_PER_DEG, 6)


def test_script_tick0_is_start_position():
    p = build_tick_payload(0, 1790000000)
    t01 = _target(p, "T-01")
    assert t01.longitude == _lon(-2.0)
    assert t01.latitude == _lat(2.0)
    assert t01.iff == "friendly"
    assert t01.rcs == 5.5
    assert t01.type == "boat" and t01.domain == "surface"
    t17 = _target(p, "T-17")
    assert t17.longitude == _lon(4.0)
    assert t17.latitude == _lat(-7.0)
    assert t17.iff == "unknown"
    assert t17.speed == round(32 * KN_MS, 2)
    assert t17.rcs == 0.3
    t21 = _target(p, "T-21")
    assert t21.iff == "unknown"
    assert t21.rcs == 8.0


def test_script_t02_detect_switches_at_tick60():
    """UAV 红外发现断点：t<60 盘旋搜索 alt250；t≥60 转向正西、降高 150m。"""
    p59 = build_tick_payload(59, 1790000000)
    t59 = _target(p59, "T-02")
    assert t59.type == "uav"
    assert t59.domain == "air"
    assert t59.altitude == 250.0
    assert t59.speed == round(40 * KN_MS, 2)

    p60 = build_tick_payload(60, 1790000000)
    t60 = _target(p60, "T-02")
    assert t60.type == "uav"
    assert t60.domain == "air"
    assert t60.altitude == 150.0
    assert t60.speed == round(30 * KN_MS, 2)
    # 270° 正西（heading 已停报，方向由经纬航迹断言）：经度递减、纬度不变
    t61 = _target(build_tick_payload(61, 1790000000), "T-02")
    assert t61.longitude < t60.longitude
    assert t61.latitude == t60.latitude


def test_script_t03_intercept_switches_at_tick120():
    """USV 占位断点：t<120 环形警戒 12kn；t≥120 加速 25kn 朝 230° 前出。"""
    p119 = build_tick_payload(119, 1790000000)
    t119 = _target(p119, "T-03")
    assert t119.speed == round(12 * KN_MS, 2)
    assert t119.iff == "friendly"

    p120 = build_tick_payload(120, 1790000000)
    t120 = _target(p120, "T-03")
    assert t120.speed == round(25 * KN_MS, 2)
    # 230° 西南对向封堵：经纬双降
    t121 = _target(build_tick_payload(121, 1790000000), "T-03")
    assert t121.longitude < t120.longitude
    assert t121.latitude < t120.latitude


def test_script_t17_decelerates_at_tick180():
    """声光警告生效断点：t<180 32kn 直线突防；t≥180 减速 8kn（iff 恒 unknown）。"""
    p179 = build_tick_payload(179, 1790000000)
    t179 = _target(p179, "T-17")
    assert t179.iff == "unknown"
    assert t179.speed == round(32 * KN_MS, 2)

    p180 = build_tick_payload(180, 1790000000)
    t180 = _target(p180, "T-17")
    assert t180.iff == "unknown"
    assert t180.speed == round(8 * KN_MS, 2)
    # 315°（西北）：经度递减、纬度递增（朝锚地/领海线内侧）
    assert t180.longitude < t179.longitude
    assert t180.latitude > t179.latitude


def test_script_t21_background_constant():
    """背景商船恒 60° 东北向 12kn 直航（heading 停报，方向由航迹断言）。"""
    p0 = build_tick_payload(0, 1790000000)
    p100 = build_tick_payload(100, 1790000000)
    for tick in (0, 100, 200, SCRIPT_MAX_TICKS - 1):
        t21 = _target(build_tick_payload(tick, 1790000000), "T-21")
        assert t21.speed == round(12 * KN_MS, 2)
    # 60° 东北：经纬双增
    t0, t100 = _target(p0, "T-21"), _target(p100, "T-21")
    assert t100.longitude > t0.longitude
    assert t100.latitude > t0.latitude


def test_script_payload_validates_all_ticks():
    # 全程抽查（含三个阶段断点与安全阀末拍）：round trip 过 pydantic 契约
    for tick in (0, 1, 59, 60, 119, 120, 179, 180, 299, SCRIPT_MAX_TICKS - 1):
        payload = build_tick_payload(tick, 1790000000)
        stream = UpstreamEventStream.model_validate_json(payload.model_dump_json())
        assert stream.batchTimestamp == 1790000000
        assert len(stream.targets) == 5
        for t in stream.targets:
            assert t.t == 1790000000
            assert t.speed > 0.0
            assert t.rcs > 0.0
            if t.uuid == "T-02":
                assert t.type == "uav"
                assert t.domain == "air"
                assert t.altitude > 0.0
            else:
                assert t.type == "boat"
                assert t.domain == "surface"
                assert t.altitude == 0.0
            assert 121.4 < t.longitude < 121.9
            assert 31.0 < t.latitude < 31.4


# ============ state.py ============


async def test_state_seq_monotonic_and_card_slot():
    st = state_mod.SimulationState()
    await st.append_frame({"type": "card", "data": {"situationId": "1"}})
    await st.append_frame({"type": "coa_result", "situationId": "1",
                           "planText": "x"})
    await st.append_frame({"type": "card", "data": {"situationId": "2"}})
    assert [e["seq"] for e in st.events] == [1, 2, 3]
    assert st.latest_card == {"situationId": "2"}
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
            {"type": "coa_result", "situationId": str(i), "planText": "x"}
        )
    assert len(st.coa_by_sid) == state_mod.COA_KEEP
    assert "0" not in st.coa_by_sid           # 最旧淘汰
    assert "50" in st.coa_by_sid              # 最新保留
    # 同 sid 重写更新内容不扩容
    await st.append_frame(
        {"type": "coa_result", "situationId": "50", "planText": "T-17 拦截"}
    )
    assert st.coa_by_sid["50"]["planText"] == "T-17 拦截"
    assert len(st.coa_by_sid) == state_mod.COA_KEEP


async def test_state_report_keeps_recent_50():
    st = state_mod.SimulationState()
    for i in range(51):
        await st.append_frame(
            {"type": "report_result", "taskId": str(i), "md": f"m{i}"}
        )
    assert len(st.report_by_sid) == state_mod.REPORT_KEEP
    assert "0" not in st.report_by_sid        # 最旧淘汰
    assert "50" in st.report_by_sid           # 最新保留


def test_state_apply_tracks_flattens():
    st = state_mod.SimulationState()
    payload = build_tick_payload(5, 1790000000)
    st.apply_tracks(payload.targets)
    assert set(st.tracks) == {"T-01", "T-02", "T-03", "T-17", "T-21"}
    t17 = st.tracks["T-17"]
    src = _target(payload, "T-17")
    assert t17["longitude"] == src.longitude
    assert t17["speed"] == src.speed
    assert t17["t"] == 1790000000
    assert t17["type"] == "boat" and t17["domain"] == "surface"
    t02 = st.tracks["T-02"]
    assert t02["type"] == "uav" and t02["domain"] == "air"


# ============ situation / coa-result / report-result 推送端点（免鉴权）============


async def test_push_situation_no_auth_and_extras(async_client):
    r = await async_client.post(
        "/api/v1/c2/situation",
        json={
            "situationId": "9",
            "headline": "测试态势",
            "createTime": "2026-11-20 15:00:00",
            "targets": [{"uuid": "T-17"}],  # extra 字段透传
            "synthesis": {},
            "degradedTargets": [],
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "seq": 1}

    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "card"
    assert frame["data"]["situationId"] == "9"
    assert frame["data"]["targets"] == [{"uuid": "T-17"}]
    assert simulation_state.latest_card["situationId"] == "9"


async def test_push_coa_result_success_frame(async_client):
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={
            "situationId": "7",
            "headline": "T-17 处置方案",
            "source": "generate",
            "summary": {"globalThreatLevel": 0.72, "globalLevelLabel": "严重"},
            "targetPlans": [{"uuid": "T-17", "policyNote": "双艇梯次拦截"}],
            "timeline": [{"tOffsetS": 30, "uuid": "T-17"}],
            "resourceUsage": [{"uid": "UNIT-CG-01", "used": 1}],
            "planText": "T-17 双艇梯次拦截；T-21 保持监视。",
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "seq": 1}
    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "coa_result"
    assert frame["targetPlans"][0]["uuid"] == "T-17"
    assert frame["planText"].startswith("T-17")
    # 服务端盖帧时刻（北京墙上时间表格格式，W5 方案时间数据源）
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", frame["createTime"])
    assert simulation_state.coa_by_sid["7"] == frame


async def test_push_coa_result_error_frame(async_client):
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={"situationId": "8", "error": "生成失败"},
    )
    assert r.status_code == 200
    assert simulation_state.coa_by_sid["8"]["error"] == "生成失败"
    # error 帧同样盖时间（失败时刻）
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}",
        simulation_state.coa_by_sid["8"]["createTime"],
    )


async def test_push_coa_result_client_create_time_wins(async_client):
    # 调用方自带 createTime（extra=allow）时透传，不被服务端值覆盖
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={
            "situationId": "6",
            "error": "生成失败",
            "createTime": "2026-12-07 09:30:00",
        },
    )
    assert r.status_code == 200
    assert simulation_state.coa_by_sid["6"]["createTime"] == "2026-12-07 09:30:00"


async def test_push_endpoints_validation_422(async_client):
    # situation 三键钉校验：缺 headline / situationId 非纯数字 / 超 9999 /
    # createTime 非表格格式（ISO 拒收）
    r = await async_client.post("/api/v1/c2/situation", json={"situationId": "1"})
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/situation",
        json={"situationId": "x", "headline": "h",
              "createTime": "2026-11-20 15:00:00"},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/situation",
        json={"situationId": "10000", "headline": "h",
              "createTime": "2026-11-20 15:00:00"},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/situation",
        json={"situationId": "9", "headline": "h",
              "createTime": "2026-11-20T15:00:00"},
    )
    assert r.status_code == 422
    # 钉必填（3.1.4）：缺 targets / synthesis / degradedTargets 各自 422
    for miss in ("targets", "synthesis", "degradedTargets"):
        body = {
            "situationId": "9", "headline": "h",
            "createTime": "2026-11-20 15:00:00",
            "targets": [{"uuid": "T-17"}], "synthesis": {},
            "degradedTargets": [],
        }
        body.pop(miss)
        r = await async_client.post("/api/v1/c2/situation", json=body)
        assert r.status_code == 422, miss
    # coa-result situationId 非纯数字 / 超 9999（pattern + 1~9999）
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situationId": "x9", "error": "e"}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situationId": "10000", "error": "e"}
    )
    assert r.status_code == 422
    # report-result 缺 source（3.2.4 必填）
    r = await async_client.post(
        "/api/v1/c2/report-result", json={"taskId": "1", "md": "x"}
    )
    assert r.status_code == 422
    # coa-result 成功帧六键齐全校验：只给部分方案字段
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situationId": "1", "summary": {"x": 1}}
    )
    assert r.status_code == 422
    # error 帧不得携带方案字段
    r = await async_client.post(
        "/api/v1/c2/coa-result",
        json={"situationId": "1", "error": "y", "planText": "z"},
    )
    assert r.status_code == 422
    # 旧 md-only 帧：无六键无 error → 拒收
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situationId": "1", "md": "x"}
    )
    assert r.status_code == 422
    # report-result md 与 error 必须恰给其一：都缺 / 都给
    r = await async_client.post("/api/v1/c2/report-result", json={"taskId": "1"})
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/c2/report-result", json={"taskId": "1", "md": "x", "error": "y"}
    )
    assert r.status_code == 422


async def test_push_report_result_success_and_error_frames(async_client):
    r = await async_client.post(
        "/api/v1/c2/report-result",
        json={"taskId": "7", "md": "任务简报正文", "source": "generate"},
    )
    assert r.status_code == 200
    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "report_result"
    assert frame["md"] == "任务简报正文"
    assert frame["source"] == "generate"
    assert simulation_state.report_by_sid["7"] == frame

    r = await async_client.post(
        "/api/v1/c2/report-result",
        json={"taskId": "8", "error": "生成失败", "source": "generate"},
    )
    assert r.status_code == 200
    assert simulation_state.report_by_sid["8"]["error"] == "生成失败"


# ============ target-history 端点（任务终结简报取材回调，免鉴权）============


async def _seed_window(uuid: str = "T-9", n: int = 2):
    from app.agent.tracks.schemas import UpstreamTargetIncrement
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    # ts 取当前时刻——写死历史时间跨天后会被 TTL 窗口清掉（踩过的坑）
    now = int(time.time())
    pts = [
        UpstreamTargetIncrement(
            uuid=uuid, t=now - 1 + i, type="boat", iff="hostile", rcs=0.8,
            longitude=121.63 + i * 0.001, latitude=31.21,
            altitude=0.0, speed=18.0,
            domain="surface",
        )
        for i in range(n)
    ]
    await track_registry.append_batch(pts)
    return track_registry


async def test_target_history_success(async_client):
    reg = await _seed_window()
    try:
        r = await async_client.get(
            "/api/v1/c2/target-history", params={"uuid": "T-9", "lastMinutes": "5"}
        )
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["uuid"] == "T-9" and data["type"] == "boat"
        assert data["iff"] == "hostile" and data["domain"] == "surface"
        assert data["rcs"] == 0.8
        assert len(data["tracks"]) == 2
        assert set(data["tracks"][0]) == {"longitude", "latitude",
                                          "altitude", "speed"}
        assert data["tracks"][0]["longitude"] == 121.63
        assert data["tracks"][1]["longitude"] == 121.631
        # lastMinutes 容错：带 min 后缀等价
        r2 = await async_client.get(
            "/api/v1/c2/target-history",
            params={"uuid": "T-9", "lastMinutes": "5min"},
        )
        assert r2.status_code == 200
        assert len(r2.json()["data"]["tracks"]) == 2
    finally:
        await reg.clear()


async def test_target_history_unknown_uuid_404(async_client):
    from app.agent.tracks.window import track_registry
    await track_registry.clear()
    r = await async_client.get(
        "/api/v1/c2/target-history", params={"uuid": "T-none"}
    )
    assert r.status_code == 404


async def test_target_history_bad_last_minutes_422(async_client):
    for bad in ("abc", "-3", "0", ""):
        r = await async_client.get(
            "/api/v1/c2/target-history",
            params={"uuid": "T-9", "lastMinutes": bad},
        )
        assert r.status_code == 422, bad


async def test_target_history_fallback_when_all_stale(async_client, monkeypatch):
    """lastMinutes 窗内全超时（时钟回拨等边界）→ 返回实际存量防空航迹。"""

    class _FakeReg:
        async def snapshot(self, ids=None):
            return {"T-old": [{
                "t": 1, "type": "boat", "iff": "unknown", "rcs": 1.0,
                "domain": "surface",
                "longitude": 121.6, "latitude": 31.2,
                "altitude": 0.0, "speed": 5.0,
            }]}

    monkeypatch.setattr("app.agent.tracks.window.track_registry", _FakeReg())
    r = await async_client.get(
        "/api/v1/c2/target-history",
        params={"uuid": "T-old", "lastMinutes": "1"},
    )
    assert r.status_code == 200
    assert len(r.json()["data"]["tracks"]) == 1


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
        {"type": "card", "data": {"situationId": "1"}}
    )
    r = await auth_client.get("/api/v1/c2/state")
    assert r.status_code == 200
    # 信封契约：code=200 + data 内为快照体；report_by_sid 为任务终结闭环后落地的键
    body = r.json()["data"]
    assert r.json()["code"] == 200
    assert set(body) == {
        "running", "tick", "started_at", "tracks", "latest_card",
        "coa_by_sid", "report_by_sid", "events", "next_cursor", "truncated",
    }
    assert len(body["tracks"]) == 5
    assert body["latest_card"]["situationId"] == "1"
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

    calls: list[tuple] = []

    async def _fake_gen(targets, suggestions="", constraints="") -> str:
        calls.append((targets, suggestions, constraints))
        return "ok"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", _fake_gen)
    r = await async_client.post(
        "/api/v1/agent/coa-request",
        json={
            "targets": [" 42 ", "T-17"],
            "suggestions": "指" * 600,
            "constraints": "约" * 400,
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"dispatched": True}

    # fire-and-forget 任务落地：targets 逐元素 strip + 指令/约束截断 500/300
    for _ in range(20):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls == [(["42", "T-17"], "指" * 500, "约" * 300)]


async def test_coa_request_rejects_blank_targets(async_client):
    r = await async_client.post(
        "/api/v1/agent/coa-request", json={"targets": ["   "]}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/coa-request", json={"targets": []}
    )
    assert r.status_code == 422


async def test_coa_request_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连派发成功（mock 防真算子任务派发）。"""
    from app.agent.subagent.coa_agent import service as coa_service

    async def fake_dispatch(targets, suggestions="", constraints=""):
        return "ok"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", fake_dispatch)
    r = await async_client.post(
        "/api/v1/agent/coa-request", json={"targets": ["T-17"]}
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"dispatched": True}


# ============ 任务推送（POST /api/v1/agent/task，taskId 指控携带）============


def _override_body(sid: str = "42") -> dict:
    return {
        "situationId": sid,
        "summary": {"globalThreatLevel": 0.72, "globalLevelLabel": "严重"},
        "targetPlans": [
            {
                "uuid": "T-17", "intentLabel": "攻击突防", "threatIndex": 0.82,
                "policyNote": "双艇梯次拦截", "monitorOnly": False,
                "softKill": {"unitName": "光电干扰系统", "capability": "光电干扰",
                             "layerName": "软杀伤", "distance": 1800.0,
                             "launch": 20.0, "pkEffective": 0.6, "feasible": True},
                "interceptLayers": [
                    {"unitUid": "UNIT-CG-01", "unitName": "海警执法艇",
                     "capability": "拦截管制", "layer": 2, "layerName": "中程",
                     "pkEffective": 0.78, "distance": 2600.0,
                     "launch": 30.0, "intercept": 120.0, "feasible": True},
                ],
                "cumulativePk": 0.91, "actions": [],
            }
        ],
        "timeline": [{"tOffsetS": 30, "uuid": "T-17", "actor": "海警执法艇",
                      "action": "VHF 双语通告驱离"}],
        "resourceUsage": [{"uid": "UNIT-CG-01", "name": "海警执法艇",
                           "kind": "hard", "asset": "值班警戒锚地",
                           "used": 1, "magazine": -1}],
        "planText": "T-17 双艇梯次拦截；T-21 保持监视。",
    }


def _task_plan() -> dict:
    return {k: v for k, v in _override_body().items() if k != "situationId"}


async def test_task_push_upserts_and_echoes(async_client, monkeypatch):
    """taskId 由指控载荷携带：backend 校验后按 taskId upsert 落库并回显。"""
    from app.api.v1 import situation as situation_api

    written = []

    async def _upsert(*, task_id, situation_id, plan_json, create_time):
        written.append((task_id, situation_id, plan_json, create_time))
        return True

    monkeypatch.setattr(situation_api, "upsert_task", _upsert)
    r = await async_client.post(
        "/api/v1/agent/task",
        json={
            "taskId": "101",
            "situationId": "37",
            "createTime": "2026-11-20 15:10:00",
            "plan": _task_plan(),
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "taskId": "101"}
    tid, sid, plan_json, create_time = written[0]
    assert tid == "101" and sid == "37"
    assert plan_json["targetPlans"][0]["uuid"] == "T-17"
    assert plan_json["targetPlans"][0]["softKill"]["unitName"] == "光电干扰系统"
    assert create_time == datetime(2026, 11, 20, 15, 10)


async def test_task_push_validation_422(async_client):
    base = {"taskId": "101", "situationId": "37",
            "createTime": "2026-11-20 15:10:00", "plan": _task_plan()}
    # taskId 缺失 / 空白 / createTime 非表格格式 / plan 缺
    r = await async_client.post(
        "/api/v1/agent/task",
        json={k: v for k, v in base.items() if k != "taskId"},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/task", json={**base, "taskId": ""}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/task",
        json={**base, "createTime": "2026-11-20T15:10:00"},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/task",
        json={k: v for k, v in base.items() if k != "plan"},
    )
    assert r.status_code == 422


async def test_task_push_db_failure_500(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _boom(**kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "upsert_task", _boom)
    r = await async_client.post(
        "/api/v1/agent/task",
        json={"taskId": "101", "situationId": "37",
              "createTime": "2026-11-20 15:10:00", "plan": _task_plan()},
    )
    assert r.status_code == 500


# ============ 任务终结（GET /api/v1/agent/task-complete）============


async def test_task_complete_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连可达业务校验层（mock 查询 → 404）。"""
    from app.api.v1 import situation as situation_api

    async def _none(tid):
        return None

    monkeypatch.setattr(situation_api, "get_task", _none)
    r = await async_client.get(
        "/api/v1/agent/task-complete", params={"taskId": "42"}
    )
    assert r.status_code == 404
    assert "不存在" in r.json()["msg"]


async def test_task_complete_blank_task_id_422(async_client):
    r = await async_client.get(
        "/api/v1/agent/task-complete", params={"taskId": "   "}
    )
    assert r.status_code == 422


async def test_task_complete_query_failure_500(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _boom(tid):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "get_task", _boom)
    r = await async_client.get(
        "/api/v1/agent/task-complete", params={"taskId": "42"}
    )
    assert r.status_code == 500


async def test_task_complete_dispatches_report_agent(async_client, monkeypatch):
    """成功路径：预校验任务存在 → fire-and-forget 激活简报生成 service。"""
    from app.agent.subagent.report_agent import service as report_service
    from app.api.v1 import situation as situation_api

    async def _task(tid):
        return {"task_id": "42", "situation_id": "37", "plan_json": {}}

    calls: list[str] = []

    async def _fake_gen(tid: str) -> None:
        calls.append(tid)

    monkeypatch.setattr(situation_api, "get_task", _task)
    monkeypatch.setattr(report_service, "generate_and_dispatch", _fake_gen)
    r = await async_client.get(
        "/api/v1/agent/task-complete", params={"taskId": "42"}
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True}
    for _ in range(20):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls == ["42"]


# ============ PUT /api/v1/agent/situation/{sid}/coa（指挥员修改后方案回写） ============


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
        assert "不存在" in r.json()["msg"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_override_no_structured_400(async_client, monkeypatch):
    """尚无生成方案（无 structured）→ 400：override 前提是已有方案。"""
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _record(sid):
        return {"coa_structured_json": None,
                "coa_override_json": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    app.dependency_overrides[get_current_user] = _ctx
    try:
        r = await async_client.put(
            "/api/v1/agent/situation/42/coa", json=_override_body()
        )
        assert r.status_code == 400
        assert "尚无处置方案" in r.json()["msg"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_coa_override_success_writes_and_pushes(async_client, monkeypatch):
    """成功路径：写库 + 推帧刷新大屏（五键 override 透传）。"""
    from app.agent.subagent.coa_agent import service as coa_service
    from app.api.v1 import situation as situation_api
    from app.auth.deps import get_current_user
    from app.main import app

    async def _get(sid):
        return {"coa_structured_json": {"targetPlans": []},
                "coa_override_json": None, "card_json": {}}

    written: list[tuple[str, dict]] = []

    async def _update(sid, override):
        written.append((sid, override))
        return True

    pushed: list[str] = []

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
        assert r.json()["data"] == {"dispatched": True, "situationId": "42"}
        # 写库收到完整 override（五键透传）
        assert len(written) == 1 and written[0][0] == "42"
        assert written[0][1]["targetPlans"][0]["uuid"] == "T-17"
        assert written[0][1]["targetPlans"][0]["softKill"]["unitName"] == "光电干扰系统"
        assert written[0][1]["targetPlans"][0]["interceptLayers"][0]["layer"] == 2
        assert pushed == ["42"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


# ============ 专家评审回传（POST report-review）============


async def test_report_review_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连可达业务校验层（mock 查询 → 404）。"""
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 5},
    )
    assert r.status_code == 404
    assert "不存在" in r.json()["msg"]


async def test_report_review_score_range_422(async_client):
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 0},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 6},
    )
    assert r.status_code == 422


async def test_report_review_contract_422(async_client):
    """pydantic 层契约：verdict 枚举 / 不合理须意见 / uuid 去重 /
    extra=forbid 拒脏键（战术建议字段已随战术库退役，同旧 annotations）。"""
    bad_payloads = [
        # verdict 非法
        {"situationId": "42", "score": 4, "target_reviews": [
            {"uuid": "T-17", "verdict": "bad"}]},
        # 判不合理但两意见全空
        {"situationId": "42", "score": 4, "target_reviews": [
            {"uuid": "T-17", "verdict": "unreasonable"}]},
        # target_reviews 内 uuid 重复
        {"situationId": "42", "score": 4, "target_reviews": [
            {"uuid": "T-17", "verdict": "reasonable"},
            {"uuid": "T-17", "verdict": "reasonable"}]},
        # extra=forbid 拒旧契约脏键（战术建议 ids）
        {"situationId": "42", "score": 4, "target_reviews": [
            {"uuid": "T-17", "verdict": "reasonable",
             "tactic_suggestion_ids": ["T04"]}]},
        {"situationId": "42", "score": 4, "annotations": ["无"]},
    ]
    for payload in bad_payloads:
        r = await async_client.post(
            "/api/v1/agent/situation/report-review", json=payload
        )
        assert r.status_code == 422, payload


async def test_report_review_unknown_uuid_422(async_client, monkeypatch):
    """端点层交叉校验：评审目标必须 ⊆ 实际下发方案 targetPlans（override 优先）。"""
    from app.api.v1 import situation as situation_api

    async def _record(sid):
        return {
            "coa_structured_json": {"targetPlans": [{"uuid": "T-17"}]},
            "coa_override_json": None,
            "card_json": {},
        }

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 4, "target_reviews": [
            {"uuid": "T-17", "verdict": "reasonable"},
            {"uuid": "T-99", "verdict": "unreasonable", "tactic_note": "x"}]},
    )
    assert r.status_code == 422
    assert "T-99" in r.json()["msg"]


async def test_report_review_no_plan_400_and_query_error_500(
    async_client, monkeypatch
):
    from app.api.v1 import situation as situation_api

    async def _no_plan(sid):
        return {"coa_structured_json": None,
                "coa_override_json": None, "card_json": {}}

    monkeypatch.setattr(situation_api, "get_coa_record", _no_plan)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 4},
    )
    assert r.status_code == 400

    async def _boom(sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "get_coa_record", _boom)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 4},
    )
    assert r.status_code == 500


async def test_report_review_not_found_and_success(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    async def _record(sid):
        return {
            "coa_structured_json": {"targetPlans": [
                {"uuid": "T-17"}, {"uuid": "T-01"}]},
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
        json={"situationId": "42", "score": 4, "comment": "y"},
    )
    assert r.status_code == 404

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.post(
        "/api/v1/agent/situation/report-review",
        json={"situationId": "42", "score": 4, "comment": "总评",
              "target_reviews": [
                  {"uuid": "T-17", "verdict": "unreasonable",
                   "tactic_note": "应改为封堵", "equipment_note": "无人机前出"},
                  {"uuid": "T-01", "verdict": "reasonable"}]},
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"saved": True, "situationId": "42"}
    # 评审体全量落库（逐目标 verdict 与调整意见 + 审计字段 null）
    sid, review = written[0]
    assert sid == "42"
    assert review["score"] == 4 and review["comment"] == "总评"
    assert review["target_reviews"][0] == {
        "uuid": "T-17", "verdict": "unreasonable",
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
    assert "不存在" in r.json()["msg"]

    async def _record(sid):
        return {
            "coa_structured_json": {"targetPlans": [
                {"uuid": "T-17", "policyNote": "p"}]},
            "coa_override_json": {"targetPlans": [
                {"uuid": "T-17", "policyNote": "改"}]},
            "expert_review": {"score": 4, "target_reviews": []},
            "card_json": {"headline": "h"},
        }

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 200
    data = r.json()["data"]
    # 四键直传（评审 UI 取 override ?? structured 为实际下发版）
    assert data["situationId"] == "42"
    assert data["structured"]["targetPlans"][0]["policyNote"] == "p"
    assert data["override"]["targetPlans"][0]["policyNote"] == "改"
    assert data["expert_review"]["score"] == 4
    assert "card_json" not in data


async def test_coa_record_get_none_fields_and_query_error(
    async_client, monkeypatch
):
    from app.api.v1 import situation as situation_api

    async def _record(sid):
        return {"coa_structured_json": {"targetPlans": []},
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


async def test_publisher_skips_failed_tick(monkeypatch):
    fake = _FakeRedis(fail_first=True)
    await _run_publisher(fake, monkeypatch)

    # 首拍失败被跳过（WARN），第二拍成功，剧本不终止、拍号推进
    assert len(fake.calls) == 1
    assert simulation_state.tick == 2


# ============ situation 落库真库回归（e2e 抓到的漏网守护） ============


async def test_save_card_real_db_roundtrip():
    """save_card V1.0 upsert 真库往返——曾因写已退役 report_md/report_generated_at
    列每拍 CompileError（模型已删列）→ situation_cards 恒空 → coa 链「无卡」
    断链；全 mock 测试（fake save_card）与端点内存态测试均不触达，唯真库
    INSERT 能锁住。槽位顶替语义（同 sid 重推覆盖）一并验证。"""
    from app.situation import repository as repo
    from app.situation.models import SituationCardRecord

    # priority 列已删（drop_priority_from_situation_cards 迁移）——锁 ORM 层
    # 不再复活：NOT NULL 无默认的残留列会让每拍 INSERT 静默挂掉
    assert not hasattr(SituationCardRecord, "priority")

    card = {
        "situationId": "9901",
        "createTime": "2026-11-20 12:00:00",
        "headline": "回归卡v1",
        "targets": [{"uuid": "T-17"}],
        "synthesis": {"globalThreatLevel": "high"},
        "degradedTargets": [],
    }
    await repo.save_card(card)
    got = await repo.get_latest_card()
    assert got and got["situationId"] == "9901"
    assert got["headline"] == "回归卡v1"
    assert got["synthesis"]["globalThreatLevel"] == "high"

    # 同 sid 重推 = 槽位顶替整行覆盖（headline 更新，旧方案列置 NULL 语义）
    card["headline"] = "回归卡v2"
    await repo.save_card(card)
    got2 = await repo.get_latest_card()
    assert got2["headline"] == "回归卡v2"
