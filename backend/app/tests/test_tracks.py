"""tracks 接入链测试：TrackWindowRegistry（TTL/硬上限/坏 ts/并发）+ publish 端点（鉴权/发布/超限/校验）。"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.tracks.schemas import TrackPoint
from app.agent.tracks.window import TrackWindowRegistry, ts_to_epoch
from app.core.config import settings


def _pt(target_id="T-1", ts=None, **kw) -> TrackPoint:
    # 默认 ts 取当前时刻——写死历史日期会在跨天后被 TTL 窗口当过期点清掉（踩过的坑）
    base = dict(
        target_id=target_id, lon=121.5, lat=31.2, sog=5.0, cog=90.0,
        ts=ts or _iso(time.time()), flag="unknown", anomaly_tags=[],
    )
    base.update(kw)
    return TrackPoint(**base)


def _iso(epoch: float) -> str:
    from datetime import datetime, timedelta, timezone
    bj = timezone(timedelta(hours=8))
    return datetime.fromtimestamp(epoch, tz=bj).isoformat()


# ============ ts 解析 ============


def test_ts_to_epoch_valid_and_invalid():
    assert ts_to_epoch("2026-10-08T15:00:00+08:00") is not None
    assert ts_to_epoch("not-a-time") is None
    assert ts_to_epoch("") is None
    # naive ts 兜底按北京时区解释（不抛）
    assert ts_to_epoch("2026-10-08T15:00:00") is not None


# ============ TrackWindowRegistry ============


class TestWindowRegistry:
    async def test_append_and_snapshot_order(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=_iso(now - 2)),
            _pt(ts=_iso(now - 1)),
        ])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 2
        assert snap["T-1"][0]["ts"] < snap["T-1"][1]["ts"]

    async def test_ttl_eviction(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([
            _pt(ts=_iso(now - 400)),   # 过期
            _pt(ts=_iso(now - 100)),   # 窗口内
        ])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 1
        assert snap["T-1"][0]["ts"] == _iso(now - 100)

    async def test_bad_ts_dropped_not_batch(self):
        reg = TrackWindowRegistry(window_sec=300)
        n = await reg.append_batch([
            _pt(ts="garbage"),
            _pt(ts=_iso(time.time())),
        ])
        assert n == 1
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 1

    async def test_hard_cap_per_target(self):
        reg = TrackWindowRegistry(window_sec=3600, max_points_per_target=5)
        now = time.time()
        await reg.append_batch([_pt(ts=_iso(now - i)) for i in range(10)])
        snap = await reg.snapshot()
        assert len(snap["T-1"]) == 5  # 留最新 5 点

    async def test_empty_target_removed(self):
        reg = TrackWindowRegistry(window_sec=300)
        now = time.time()
        await reg.append_batch([_pt(ts=_iso(now - 400))])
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
            _pt(ts=_iso(now - 2)),
            _pt(ts=_iso(now - 1)),
        ])
        latest = await reg.latest("T-1")
        assert latest["ts"] == _iso(now - 1)
        assert await reg.latest("nope") is None

    async def test_concurrent_append_snapshot(self):
        """并发 append + snapshot 不炸不丢锁（30 并发混跑）。"""
        reg = TrackWindowRegistry(window_sec=300)

        async def writer(i: int):
            await reg.append_batch([_pt(f"T-{i % 3}", ts=_iso(time.time() - 0.1 * i))])

        async def reader():
            for _ in range(10):
                await reg.snapshot()

        await asyncio.gather(*(writer(i) for i in range(30)), *(reader() for _ in range(3)))
        snap = await reg.snapshot()
        assert set(snap.keys()) == {"T-0", "T-1", "T-2"}


# ============ publish 端点 ============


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


class TestPublishEndpoint:
    async def test_no_token_401(self):
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post("/api/v3/tracks/publish", json=[])
            assert r.status_code == 401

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
            body = [_pt("T-17", flag="black", anomaly_tags=["speed_surge"]).model_dump()]
            r = await c.post("/api/v3/tracks/publish", json=body, headers=headers)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data == {"accepted": 1, "subscribers": 1}

        assert len(calls) == 1
        assert calls[0][0] == settings.tracks_channel
        parsed = json.loads(calls[0][1])
        assert parsed[0]["target_id"] == "T-17"
        assert parsed[0]["flag"] == "black"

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
            r = await c.post("/api/v3/tracks/publish", json=[], headers=headers)
            assert r.status_code == 200
            assert r.json() == {"accepted": 0, "subscribers": 0}
        assert called == []

    async def test_oversize_batch_413(self):
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            body = [_pt(f"T-{i}").model_dump() for i in range(201)]
            r = await c.post("/api/v3/tracks/publish", json=body, headers=headers)
            assert r.status_code == 413

    async def test_bad_point_422(self):
        from app.main import app
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            headers = await _bootstrap_headers(c)
            bad = _pt().model_dump() | {"lon": 999}
            r = await c.post("/api/v3/tracks/publish", json=[bad], headers=headers)
            assert r.status_code == 422
