"""指控平台仿真（app/simulation + HTTP 端点）测试——纯内存，不起 Redis/MySQL。

覆盖（契约对齐接口文档 V1.0）：
- script.py 剧本数学（海警跨域协同，type 两值 uav/boat；未知目标数
  SIMULATION_UNKNOWN_TARGET_COUNT 参数化，默认 2 = 原五目标零漂移）：
  tick=0 起点、T-02 t=60 发现降高转向、T-03 t=120 前出占位、
  T-17 t=180 警告生效减速、T-21 背景恒速、全程 payload 可过
  UpstreamEventStream 校验（heading 已停报——方向断言改经纬航迹）；
  生成目标（T-Uxx）确定性/画布边界/数量守卫
- state.py：seq 单调、环形淘汰 truncated、since=-1 尾部窗口、
  coa_by_sid/report_by_sid 各保 50（键 situationId/taskId）
- situation/coa-result/report-result 推送端点（免鉴权）：入 state 分流、
  extra 透传、coa 三键|error 恰一 + 幂等短路、report md|error 恰一、422 边界
- target-history 端点：窗口取材、lastMinutes 容错、未知 uuid 404、
  全超时 fallback 存量
- router：未认证 401、/state 响应形状、start 幂等、stop 置停
- coa-request：异构 targets（str|组）清洗派发、跨元素去重、超长截断 500、
  免鉴权直连
- 任务链：POST /agent/coa-post（6.4 修订两步：预校验卡行 + 落卡行 task_id +
  coa_override_json，不回环推帧——大屏刷新由 admin 本地写帧承担）、
  GET /agent/task-complete（404/500/派发简报）
- GET coa 回读 + report-review（targetUuids 展平交叉校验）
- publisher：publish channel/payload 合法、单拍失败跳过、结束自动置停
"""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from app.agent.tracks.schemas import UpstreamEventStream
from app.core.config import settings
from app.simulation import publisher as publisher_mod
from app.simulation import script as script_mod
from app.simulation import state as state_mod
from app.simulation.script import (
    COS_LAT,
    KN_MS,
    M_PER_DEG,
    ORIGIN_LAT,
    ORIGIN_LON,
    SCRIPT_MAX_TICKS,
    _build_target_specs,
    build_tick_payload,
)
from app.simulation.state import simulation_state

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
def _reset_singleton():
    simulation_state.reset_for_test()
    yield
    simulation_state.reset_for_test()


@pytest.fixture(autouse=True)
def _baseline_script_targets(monkeypatch):
    """剧本目标表固定基线（3 友方 + T-17/T-21）——本机 .env 设了
    SIMULATION_UNKNOWN_TARGET_COUNT 时既有用例语义不受影响。"""
    monkeypatch.setattr(script_mod, "_TARGET_SPECS", _build_target_specs(2))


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


def test_script_default_baseline_five_targets():
    """N=2（默认）零漂移：目标集合恰为原五目标，生成器不介入。"""
    specs = _build_target_specs(2)
    assert [s.target_id for s in specs] == [
        "T-01", "T-02", "T-03", "T-17", "T-21",
    ]


def test_script_single_unknown_keeps_t17_only():
    """N=1 只留查缉目标 T-17（剧本未知目标顺序即优先级）。"""
    specs = _build_target_specs(1)
    assert [s.target_id for s in specs] == ["T-01", "T-02", "T-03", "T-17"]


def test_script_generated_specs_deterministic_and_in_canvas():
    """N=10：13 目标 = 3 友方 + T-17/T-21 + T-U01~T-U08；确定性可复现、
    生成目标全 unknown、uav/boat 域自洽、起讫两拍均在 ±20km 画布内。"""
    specs = _build_target_specs(10)
    ids = [s.target_id for s in specs]
    assert len(specs) == 13
    assert len(set(ids)) == 13  # uuid 唯一
    assert ids[:5] == ["T-01", "T-02", "T-03", "T-17", "T-21"]
    assert ids[5:] == [f"T-U{i:02d}" for i in range(1, 9)]

    # 确定性：两次构建逐字段全等（跨运行可复现）
    again = _build_target_specs(10)
    keys = lambda seq: [(s.target_id, s.type, round(s.start_x, 9),
                         round(s.start_y, 9), s.domain) for s in seq]
    assert keys(specs) == keys(again)

    generated = specs[5:]
    assert any(s.type == "uav" for s in generated)  # air 域混合被覆盖
    for s in generated:
        assert s.state_at(0)[2] == "unknown"          # iff 恒 unknown
        assert s.state_at(0)[1] > 0.0                 # 速度恒正
        if s.type == "uav":
            assert s.domain == "air"
            assert s.alt_at is not None and s.alt_at(0) > 0.0
        else:
            assert s.domain == "surface"
            assert s.alt_at is None
    for tick in (0, SCRIPT_MAX_TICKS - 1):
        for s in generated:
            x, y = script_mod._position_at(s, tick)
            assert abs(x) <= 20.0 and abs(y) <= 20.0  # 画布 ±20km 内


def test_script_unknown_count_validation():
    """守卫：越界（<1 或 >197）raise ValueError（Settings 之外的第二道闸）。"""
    for bad in (0, -1, 198):
        with pytest.raises(ValueError):
            _build_target_specs(bad)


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


def _coa_frame_body(sid: str = "7", headline: str = "T-17,T-21的处置方案") -> dict:
    """coa-result 成功帧请求体（三键，任务项 7.3 tasks 契约）。"""
    return {
        "situationId": sid,
        "headline": headline,
        "targetPlans": [
            {
                "targetUuids": ["T-17"],
                "taskType": "intercept",
                "taskTypeLabel": "拦截",
                "planText": "T-17 对抗活动，梯次拦截保持 500 米距离。",
                "equipments": [
                    {"equipmentType": "无人拦截艇",
                     "equipmentTypeCode": "UNIT-USV",
                     "domain": "surface", "quantity": 2},
                ],
            },
            {
                "targetUuids": ["T-21"],
                "taskType": "monitor",
                "taskTypeLabel": "监视",
                "planText": "T-21 正常过境保持监视。",
                "equipments": [],
            },
        ],
    }


async def test_push_coa_result_success_frame(async_client):
    r = await async_client.post(
        "/api/v1/c2/coa-result", json=_coa_frame_body()
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True, "seq": 1}
    frame = simulation_state.events[-1]["frame"]
    assert frame["type"] == "coa_result"
    assert frame["headline"] == "T-17,T-21的处置方案"
    task = frame["targetPlans"][0]
    assert task["targetUuids"] == ["T-17"]
    assert task["taskType"] == "intercept" and task["taskTypeLabel"] == "拦截"
    assert task["equipments"][0]["equipmentTypeCode"] == "UNIT-USV"
    assert frame["targetPlans"][1]["equipments"] == []
    # 帧三键（source 已随 V1.0 契约退役）
    assert "source" not in frame and "summary" not in frame
    # 服务端盖帧时刻（北京墙上时间表格格式，W5 方案时间数据源）
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", frame["createTime"])
    assert simulation_state.coa_by_sid["7"] == frame


async def test_push_coa_result_idempotent_repush(async_client):
    """幂等（接口 3.3 幂等=是）：同内容帧重推跳过入环返现帧 seq——
    服务端重盖 createTime，比对剔除该键后内容等价即短路。"""
    body = _coa_frame_body()
    r1 = await async_client.post("/api/v1/c2/coa-result", json=body)
    assert r1.json()["data"] == {"ok": True, "seq": 1}
    # 中间插入他 sid 帧推进序号
    r_mid = await async_client.post(
        "/api/v1/c2/coa-result", json=_coa_frame_body(sid="8", headline="另案")
    )
    assert r_mid.json()["data"]["seq"] == 2
    # 同内容重推 → 短路返现帧 seq，不重复入 events、不消耗序号
    r2 = await async_client.post("/api/v1/c2/coa-result", json=body)
    assert r2.status_code == 200
    assert r2.json()["data"] == {"ok": True, "seq": 1}
    assert len(simulation_state.events) == 2
    sid7_frames = [e for e in simulation_state.events
                   if e["frame"].get("type") == "coa_result"
                   and e["frame"]["situationId"] == "7"]
    assert len(sid7_frames) == 1
    # 内容变化（headline 定稿）→ 正常入环消耗新 seq
    r3 = await async_client.post(
        "/api/v1/c2/coa-result", json=_coa_frame_body(headline="定稿版方案")
    )
    assert r3.json()["data"]["seq"] == 3
    assert simulation_state.coa_by_sid["7"]["headline"] == "定稿版方案"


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
    # coa-result 成功帧三键齐全校验：只给部分方案字段（无 targetPlans/headline）
    r = await async_client.post(
        "/api/v1/c2/coa-result", json={"situationId": "1", "summary": {"x": 1}}
    )
    assert r.status_code == 422
    # error 帧不得携带方案字段（headline / targetPlans 互斥）
    for extra in ({"headline": "h"}, {"targetPlans": _coa_frame_body()["targetPlans"]}):
        r = await async_client.post(
            "/api/v1/c2/coa-result",
            json={"situationId": "1", "error": "y", **extra},
        )
        assert r.status_code == 422, extra
    # 旧 md-only 帧：无三键无 error → 拒收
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
        "target_count": 5,  # 基线 fixture（3 友方 + 2 未知）下透出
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

    async def _fake_gen(targets, suggestions="") -> str:
        calls.append((targets, suggestions))
        return "ok"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", _fake_gen)
    r = await async_client.post(
        "/api/v1/agent/coa-request",
        json={
            "targets": [" 42 ", [" T-21 ", "T-22"]],
            "suggestions": "指" * 600,
        },
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"dispatched": True}

    # fire-and-forget 任务落地：str 保形/组保形逐层 strip + 指令截断 500
    for _ in range(20):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls == [(["42", ["T-21", "T-22"]], "指" * 500)]


async def test_coa_request_rejects_invalid_targets(async_client):
    """异构 targets 校验：空列表/空白 str/空组/组内空白/跨元素重复。"""
    for bad in (
        [],
        ["   "],
        [[]],
        [["T-17", "  "]],
        ["T-17", ["T-17"]],
        ["T-17", "T-17"],
    ):
        r = await async_client.post(
            "/api/v1/agent/coa-request", json={"targets": bad}
        )
        assert r.status_code == 422, bad
        assert r.json()["code"] == 40001, bad


async def test_coa_request_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连派发成功（mock 防真算子任务派发）。"""
    from app.agent.subagent.coa_agent import service as coa_service

    async def fake_dispatch(targets, suggestions=""):
        return "ok"

    monkeypatch.setattr(coa_service, "generate_and_dispatch", fake_dispatch)
    r = await async_client.post(
        "/api/v1/agent/coa-request", json={"targets": ["T-17"]}
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"dispatched": True}


# ============ 任务下发（POST /api/v1/agent/coa-post，接口 6.4）============


def _coa_post_body(sid: str = "42", task_id: str = "101") -> dict:
    """coa-post 请求体（taskId + 三键；targetPlans 与帧四处同构）。"""
    body = _coa_frame_body(sid=sid, headline="T-17,T-21的处置方案")
    return {"taskId": task_id, **body}


async def test_coa_post_success_writes_override_and_task_id(async_client, monkeypatch):
    """成功路径两步：预校验卡行存在 → 落库 task_id + override（含 taskId 审计）；
    **不回环推帧**（6.4 修订：push_coa_result 零调用防回归守护）；data.ok=true。"""
    from app.api.v1 import situation as situation_api
    from app.c2 import client as c2_mod

    async def _record(sid):
        return {"coa_structured_json": {"headline": "算子版",
                                        "targetPlans": []},
                "coa_override_json": None, "card_json": {}}

    overrides: list[tuple[str, dict, str]] = []
    pushes: list[dict] = []

    async def _update(sid, override, task_id):
        overrides.append((sid, override, task_id))
        return True

    async def _push(envelope):
        pushes.append(dict(envelope))
        return True

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    monkeypatch.setattr(situation_api, "update_coa_override", _update)
    monkeypatch.setattr(c2_mod, "push_coa_result", _push)
    r = await async_client.post("/api/v1/agent/coa-post", json=_coa_post_body())
    assert r.status_code == 200
    assert r.json()["data"] == {"ok": True}

    # 落库：task_id 同行 + override 四键（taskId 审计；targetPlans 已归一为 dict 列表）
    sid, override, task_id = overrides[0]
    assert sid == "42"
    assert task_id == "101"
    assert override["taskId"] == "101"
    assert override["situationId"] == "42"
    assert override["headline"] == "T-17,T-21的处置方案"
    assert override["targetPlans"][0]["targetUuids"] == ["T-17"]
    assert override["targetPlans"][0]["equipments"][0]["equipmentTypeCode"] == "UNIT-USV"
    # 6.4 修订：backend 不回环推帧（大屏刷新由 admin 本地写帧承担）
    assert pushes == []


async def test_coa_post_not_found_404(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _none(sid):
        return None

    monkeypatch.setattr(situation_api, "get_coa_record", _none)
    r = await async_client.post("/api/v1/agent/coa-post", json=_coa_post_body())
    assert r.status_code == 404
    assert "不存在" in r.json()["msg"]


async def test_coa_post_query_failure_500(async_client, monkeypatch):
    from app.api.v1 import situation as situation_api

    async def _boom(sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(situation_api, "get_coa_record", _boom)
    r = await async_client.post("/api/v1/agent/coa-post", json=_coa_post_body())
    assert r.status_code == 500


async def test_coa_post_validation_422(async_client):
    base = _coa_post_body()
    # 缺 targetPlans / 空数组 / taskType 非枚举 / equipments 域非枚举 /
    # situationId 超 9999 / taskId 空白
    r = await async_client.post(
        "/api/v1/agent/coa-post",
        json={k: v for k, v in base.items() if k != "targetPlans"},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/coa-post", json={**base, "targetPlans": []}
    )
    assert r.status_code == 422
    bad_type = {**base["targetPlans"][0], "taskType": "destroy"}
    r = await async_client.post(
        "/api/v1/agent/coa-post",
        json={**base, "targetPlans": [bad_type]},
    )
    assert r.status_code == 422
    bad_domain = {**base["targetPlans"][0]["equipments"][0], "domain": "sea"}
    bad_task = {**base["targetPlans"][0], "equipments": [bad_domain]}
    r = await async_client.post(
        "/api/v1/agent/coa-post",
        json={**base, "targetPlans": [bad_task]},
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/coa-post", json={**base, "situationId": "10000"}
    )
    assert r.status_code == 422
    r = await async_client.post(
        "/api/v1/agent/coa-post", json={**base, "taskId": "  "}
    )
    assert r.status_code == 422
    # 信封：422 → 40001
    assert r.json()["code"] == 40001


async def test_coa_post_db_failure_500(async_client, monkeypatch):
    """落库失败 500 不静默（任务链铁律）：override 写入抛错 / 未命中行两态。"""
    from app.api.v1 import situation as situation_api

    async def _record(sid):
        return {"coa_structured_json": {"targetPlans": []},
                "coa_override_json": None, "card_json": {}}

    async def _boom(sid, override, task_id):
        raise RuntimeError("db down")

    async def _miss(sid, override, task_id):
        return False

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    for fake in (_boom, _miss):
        monkeypatch.setattr(situation_api, "update_coa_override", fake)
        r = await async_client.post(
            "/api/v1/agent/coa-post", json=_coa_post_body()
        )
        assert r.status_code == 500


# ============ 任务终结（GET /api/v1/agent/task-complete）============


async def test_task_complete_no_auth_required(async_client, monkeypatch):
    """免鉴权（认证预留）：无 token 直连可达业务校验层（mock 查询 → 404）。"""
    from app.api.v1 import situation as situation_api

    async def _none(tid):
        return None

    monkeypatch.setattr(situation_api, "get_card_by_task_id", _none)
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

    monkeypatch.setattr(situation_api, "get_card_by_task_id", _boom)
    r = await async_client.get(
        "/api/v1/agent/task-complete", params={"taskId": "42"}
    )
    assert r.status_code == 500


async def test_task_complete_dispatches_report_agent(async_client, monkeypatch):
    """成功路径：预校验任务存在 → fire-and-forget 激活简报生成 service。"""
    from app.agent.subagent.report_agent import service as report_service
    from app.api.v1 import situation as situation_api

    async def _card(tid):
        # get_card_by_task_id 卡行形状（端点只判 None；service 层取材全 mock）
        return {"task_id": "42", "situation_id": "37",
                "coa_override_json": {}, "coa_structured_json": None}

    calls: list[str] = []

    async def _fake_gen(tid: str) -> None:
        calls.append(tid)

    monkeypatch.setattr(situation_api, "get_card_by_task_id", _card)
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
            "coa_structured_json": {"targetPlans": [
                {"targetUuids": ["T-17"]}]},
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
                {"targetUuids": ["T-17"]}, {"targetUuids": ["T-01"]}]},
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
            "coa_structured_json": {"headline": "算子版方案",
                                    "targetPlans": [
                {"targetUuids": ["T-17"], "taskType": "intercept",
                 "taskTypeLabel": "拦截", "planText": "算子原文",
                 "equipments": []}]},
            "coa_override_json": {"taskId": "101", "situationId": "42",
                                  "headline": "指挥员定稿",
                                  "targetPlans": [
                {"targetUuids": ["T-17"], "taskType": "intercept",
                 "taskTypeLabel": "拦截", "planText": "定稿改",
                 "equipments": []}]},
            "expert_review": {"score": 4, "target_reviews": []},
            "card_json": {"headline": "h"},
        }

    monkeypatch.setattr(situation_api, "get_coa_record", _record)
    r = await async_client.get("/api/v1/agent/situation/42/coa")
    assert r.status_code == 200
    data = r.json()["data"]
    # 四键直传（评审 UI 取 override ?? structured 为实际下发版；override 含 taskId 审计）
    assert data["situationId"] == "42"
    assert data["structured"]["targetPlans"][0]["planText"] == "算子原文"
    assert data["override"]["taskId"] == "101"
    assert data["override"]["targetPlans"][0]["planText"] == "定稿改"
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


async def test_task_chain_real_db_roundtrip():
    """任务链归一卡上真库往返：update_coa_override 落 task_id+override、
    换 taskId 条件清简报、get_card_by_task_id 取全材、update_card_report
    回填——update_card_report 曾因 SQLAlchemy update() 不支持 order_by
    链式 AttributeError 静默失败（service 层全 mock 测试不触达，唯真库
    UPDATE 能锁住 SQL 构造期错误）。"""
    from app.situation import repository as repo

    card = {
        "situationId": "9902",
        "createTime": "2026-11-20 12:00:00",
        "headline": "任务链往返卡",
        "targets": [{"uuid": "T-17"}],
        "synthesis": {"globalThreatLevel": "high"},
        "degradedTargets": [],
    }
    await repo.save_card(card)

    override = {
        "taskId": "9101", "situationId": "9902", "headline": "定稿v1",
        "targetPlans": [{"targetUuids": ["T-17"], "taskType": "intercept",
                          "taskTypeLabel": "拦截", "planText": "拦截。",
                          "equipments": []}],
    }
    assert await repo.update_coa_override("9902", override, "9101")

    row = await repo.get_card_by_task_id("9101")
    assert row and row["situation_id"] == "9902"
    assert row["task_id"] == "9101"
    assert row["coa_override_json"]["taskId"] == "9101"
    assert row["card_json"]["headline"] == "任务链往返卡"

    assert await repo.update_card_report("9101", "# 简报v1")
    row = await repo.get_card_by_task_id("9101")
    assert row["report_md"] == "# 简报v1"

    # 同 taskId 幂等重推：简报保留（简报对既往执行负责）
    assert await repo.update_coa_override("9902", override, "9101")
    row = await repo.get_card_by_task_id("9101")
    assert row["report_md"] == "# 简报v1"

    # 换 taskId 重推：旧简报清（防旧任务简报串新任务）
    assert await repo.update_coa_override("9902", override, "9102")
    row = await repo.get_card_by_task_id("9102")
    assert row["task_id"] == "9102"
    assert row["report_md"] is None

