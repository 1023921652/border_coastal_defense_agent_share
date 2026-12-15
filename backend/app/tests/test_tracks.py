"""tracks 接入链测试：TrackWindowRegistry（TTL/硬上限/乱序插入/并发）+ tracks 端点（免鉴权直连/发布/超限/校验）。"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.tracks.schemas import UpstreamTargetIncrement
from app.agent.tracks.window import TrackWindowRegistry
from app.core.config import settings


def _pt(uuid="T-1", ts=None, **kw) -> UpstreamTargetIncrement:
    # 默认 ts 取当前时刻——写死历史日期会在跨天后被 TTL 窗口当过期点清掉（踩过的坑）
    base = dict(
        uuid=uuid,
        t=int(ts if ts is not None else time.time()),
        type="boat",
        iff="unknown",
        rcs=0.8,
        longitude=121.63,
        latitude=31.21,
        altitude=0.0,
        speed=5.14,
        domain="surface",
    )
    base.update(kw)
    return UpstreamTargetIncrement(**base)


def _stream(points: list[UpstreamTargetIncrement]) -> dict:
    return {
        "batchTimestamp": int(time.time()),
        "targets": [p.model_dump() for p in points],
    }


# ============ TrackWindowRegistry ============


class TestWindowRegistry:
    async def test_append_and_snapshot_order(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=int(now - 2)),
            _pt(ts=int(now - 1)),
        ])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 2
        assert snap["T-1"][0]["t"] < snap["T-1"][1]["t"]

    async def test_ttl_eviction(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=int(now - 400)),   # 过期
            _pt(ts=int(now - 100)),   # 窗口内
        ])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 1
        assert snap["T-1"][0]["t"] == int(now - 100)

    async def test_hard_cap_per_target(self):
        reg = TrackWindowRegistry(window_sec=3600, max_points_per_target=5)
        now = time.time()
        await reg.append_batch([_pt(ts=int(now - i)) for i in range(10)])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 5  # 留最新 5 点（now-4 .. now-0）
        assert snap["T-1"][0]["t"] == int(now - 4)

    async def test_out_of_order_insert_positioned(self):
        """乱序点按时间升序定位插入（剧本重启等边界），快照仍时间升序。"""
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([_pt(ts=int(now - 1))])
        await reg.append_batch([_pt(ts=int(now - 3))])  # 乱序旧点
        await reg.append_batch([_pt(ts=int(now - 2))])  # 乱序中间点
        snap = await reg.snapshot()
        ts_list = [p["t"] for p in snap["T-1"]]
        assert ts_list == sorted(ts_list) == [int(now - 3), int(now - 2), int(now - 1)]

    async def test_empty_target_removed(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([_pt(ts=int(now - 400))])
        snap = await reg.snapshot()
        assert "T-1" not in snap
        assert await reg.target_ids() == []

    async def test_snapshot_filters_target_ids(self):
        reg = TrackWindowRegistry(window_sec=300)
        await reg.append_batch([_pt("A"), _pt("B")])
        snap = await reg.snapshot(target_ids=["A", "C"])  # C 不存在
        assert set(snap.keys()) == {"A"}

    async def test_latest(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=int(now - 2)),
            _pt(ts=int(now - 1)),
        ])
        latest = await reg.latest("T-1")
        assert latest["t"] == int(now - 1)
        assert await reg.latest("nope") is None

    async def test_target_snapshots_latest_only(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=int(now - 2)),
            _pt("T-2", ts=int(now - 1), rcs=1.6),
        ])
        snaps = await reg.target_snapshots()
        assert set(snaps.keys()) == {"T-1", "T-2"}
        assert snaps["T-2"]["rcs"] == 1.6

    async def test_concurrent_append_snapshot(self):
        """并发 append + snapshot 不炸不丢锁（30 并发混跑）。"""
        reg = TrackWindowRegistry(window_sec=300)

        async def writer(i: int):
            await reg.append_batch([_pt(f"T-{i % 3}", ts=int(time.time()) - i)])

        async def reader():
            for _ in range(10):
                await reg.snapshot()

        await asyncio.gather(*(writer(i) for i in range(30)), *(reader() for _ in range(3)))
        snap = await reg.snapshot()
        assert set(snap.keys()) == {"T-0", "T-1", "T-2"}


# ============ tracks 端点 ============


async def _bootstrap_headers(client: AsyncClient):
    r = await client.post(
        "/v1/auth/register",
        json={"username": "trackuser", "email": "trackuser@x.com", "password": "Pass1234"},
    )
    assert r.status_code == 201, r.text
    from app.tests.conftest import _bootstrap_enterprise
    async with _bootstrap_enterprise(r.json()["user_id"], "Ent", "slug-trackuser") as eid:
        r = await client.post(
            "/v1/auth/login/enterprise",
            json={"enterprise_id": eid, "identifier": "trackuser", "password": "Pass1234"},
        )
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}


class TestTracksEndpoint:
    async def test_no_token_allowed(self):
        """免鉴权（认证预留）：无 token 直连空批 200 + 信封 accepted=0。"""
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post("/api/v1/agent/tracks", json={"batchTimestamp": 0, "targets": []})
            assert r.status_code == 200
            body = r.json()
            assert body["code"] == 200
            assert body["data"] == {"accepted": 0, "subscribers": 0}

    async def test_publish_ok(self, monkeypatch):
        from app.main import app
        calls: list[tuple[str, str]] = []

        async def fake_publish(channel: str, payload: str) -> int:
            calls.append((channel, payload))
            return 1

        monkeypatch.setattr(
            "app.api.v1.tracks.str_redis_client.publish", fake_publish
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            body = _stream([_pt("T-17", iff="hostile")])
            r = await c.post("/api/v1/agent/tracks", json=body, headers=headers)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["code"] == 200
            assert data["data"] == {"accepted": 1, "subscribers": 1}

        assert len(calls) == 1
        assert calls[0][0] == settings.tracks_channel
        parsed = json.loads(calls[0][1])
        assert parsed["batchTimestamp"] == body["batchTimestamp"]
        assert parsed["targets"][0]["uuid"] == "T-17"
        assert parsed["targets"][0]["iff"] == "hostile"

    async def test_empty_batch_no_publish(self, monkeypatch):
        from app.main import app
        called = []

        async def fake_publish(channel: str, payload: str) -> int:
            called.append(payload)
            return 0

        monkeypatch.setattr(
            "app.api.v1.tracks.str_redis_client.publish", fake_publish
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            r = await c.post("/api/v1/agent/tracks", json=_stream([]), headers=headers)
            assert r.status_code == 200
            assert r.json()["data"] == {"accepted": 0, "subscribers": 0}
        assert called == []

    async def test_oversize_batch_413(self):
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            body = _stream([_pt(f"T-{i}") for i in range(201)])
            r = await c.post("/api/v1/agent/tracks", json=body, headers=headers)
            assert r.status_code == 413
            assert r.json()["code"] == 41301
            assert r.json()["data"] is None

    async def test_extra_field_422(self):
        """extra=forbid：残留 name/motion 等旧键整包拒绝（40001）。"""
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            bad = _pt().model_dump() | {"name": "残留旧键"}
            body = _stream([]) | {"targets": [bad]}
            r = await c.post("/api/v1/agent/tracks", json=body, headers=headers)
            assert r.status_code == 422
            assert r.json()["code"] == 40001
            assert r.json()["data"]["errors"]  # 校验明细列表

    async def test_bad_point_422(self):
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            bad = _pt().model_dump() | {"longitude": 999}  # 平铺字段越界
            body = _stream([]) | {"targets": [bad]}
            r = await c.post("/api/v1/agent/tracks", json=body, headers=headers)
            assert r.status_code == 422
            assert r.json()["code"] == 40001
            assert r.json()["data"]["errors"]  # 校验明细列表

    async def test_nested_position_rejected_422(self):
        """旧嵌套结构（position 键）整包拒绝——V1.0 新契约经纬度顶层平铺。"""
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            bad = _pt().model_dump() | {
                "position": {"longitude": 121.63, "latitude": 31.21,
                             "altitude": 0.0, "speed": 5.14},
            }
            body = _stream([]) | {"targets": [bad]}
            r = await c.post("/api/v1/agent/tracks", json=body, headers=headers)
            assert r.status_code == 422
            assert r.json()["code"] == 40001

    async def test_rcs_zero_normalized_to_default(self, monkeypatch):
        """rcs=0（零散射物理不可能的上游误报值）入口归一默认 1.0，
        且归一值随 publish 流入 Redis 下游（非仅模型层）。"""
        from app.main import app
        calls: list[str] = []

        async def fake_publish(channel: str, payload: str) -> int:
            calls.append(payload)
            return 1

        monkeypatch.setattr(
            "app.api.v1.tracks.str_redis_client.publish", fake_publish
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            # 工厂构造即过校验器（已归一），必须 dict 覆写直发原始 0 值
            # 才能测到 HTTP 入口归一
            bad = _pt("T-17").model_dump() | {"rcs": 0}
            r = await c.post(
                "/api/v1/agent/tracks", json=_stream([]) | {"targets": [bad]}
            )
            assert r.status_code == 200, r.text
            assert r.json()["data"] == {"accepted": 1, "subscribers": 1}
        assert json.loads(calls[0])["targets"][0]["rcs"] == 1.0

    async def test_rcs_normal_value_untouched(self, monkeypatch):
        """正常 rcs 照常透传（防校验器误伤），缺省不传仍默认 1.0。"""
        from app.main import app
        calls: list[str] = []

        async def fake_publish(channel: str, payload: str) -> int:
            calls.append(payload)
            return 1

        monkeypatch.setattr(
            "app.api.v1.tracks.str_redis_client.publish", fake_publish
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            normal = _pt("T-17").model_dump() | {"rcs": 2.5}
            omitted = {
                k: v for k, v in _pt("T-21").model_dump().items() if k != "rcs"
            }
            body = _stream([]) | {"targets": [normal, omitted]}
            r = await c.post("/api/v1/agent/tracks", json=body)
            assert r.status_code == 200, r.text
        published = json.loads(calls[0])["targets"]
        assert [p["rcs"] for p in published] == [2.5, 1.0]
