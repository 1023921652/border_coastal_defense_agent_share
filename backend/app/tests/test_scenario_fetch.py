"""想定/知识库拉取层测试：_ScenarioCache 全路径 + afetch_scenario 装配。

pytestmark no_db_reset 跳过 conftest 每测试全表 TRUNCATE（纯内存单测，
不打真 operator——remote_fetch 以工厂注入，零 HTTP）。

覆盖：
- 正常拉取 → 内容即远端数据；二次调用零 HTTP（TTL 缓存命中）
- 返回体与缓存体双层深拷贝（调用方污染不回写缓存/常量）
- 拉取失败 → WARN 降级本地常量 + 负缓存窗口内不再发 HTTP
- TTL 过期重新拉取；负缓存过期后重试远端；开关 False 全程零 HTTP
- 并发未命中单飞（asyncio.Lock 只放一个 HTTP，防缓存击穿）
- afetch_scenario 装配链：monkeypatch operators.afetch_scenario 注入
"""
from __future__ import annotations

import asyncio
import copy

import pytest

from app.agent.tracks import scenario as scenario_mod
from app.agent.tracks.scenario import (
    DEFAULT_SCENARIO,
    _ScenarioCache,
    afetch_scenario,
)
from app.core.config import settings

pytestmark = pytest.mark.no_db_reset

# 与 operator GET /v1/operators/scenario 响应 data 同构的最小想定
_REMOTE_SCENARIO = {
    "center": [121.62, 31.20],
    "assets": [
        {"name": "远端要地", "x": 2.0, "y": 2.0, "importance": 0.9, "alert_radius": 6.0},
    ],
    "border": [[-5.0, -5.0], [5.0, -5.0]],
    "zones": [{"name": "核心禁区", "center": [0.0, 0.0], "radius": 10.0}],
    "name": "远端想定",
}


class _Fetch:
    """可编程 remote_fetch 桩：记录调用次数，按脚本返回/抛错。"""

    def __init__(self, results: list):
        self.calls = 0
        self._results = list(results)

    async def __call__(self) -> dict:
        self.calls += 1
        r = self._results.pop(0)
        if isinstance(r, Exception):
            raise r
        return copy.deepcopy(r)


@pytest.fixture
def cache() -> _ScenarioCache:
    return _ScenarioCache("想定", DEFAULT_SCENARIO)


async def test_fetch_ok_and_cache_hit(cache):
    fetch = _Fetch([_REMOTE_SCENARIO, _REMOTE_SCENARIO])
    r1 = await cache.get(fetch)
    assert r1 == _REMOTE_SCENARIO
    r2 = await cache.get(fetch)  # TTL 内命中缓存，零 HTTP
    assert r2 == _REMOTE_SCENARIO
    assert fetch.calls == 1


async def test_return_is_deepcopy(cache):
    """返回体是缓存体的深拷贝：篡改返回值不污染缓存与后续响应。"""
    fetch = _Fetch([_REMOTE_SCENARIO])
    r1 = await cache.get(fetch)
    r1["assets"][0]["name"] = "已被篡改"
    r1["zones"].clear()
    r2 = await cache.get(fetch)
    assert r2["assets"][0]["name"] == "远端要地"
    assert len(r2["zones"]) == 1
    assert fetch.calls == 1


async def test_fetch_failure_falls_back_local(cache):
    fetch = _Fetch([RuntimeError("connect timeout")])
    r = await cache.get(fetch)
    assert r == DEFAULT_SCENARIO  # 降级本地常量
    assert fetch.calls == 1


async def test_fail_cache_prevents_http_storm(cache):
    """负缓存窗口：失败后窗口内的后续调用直接走本地，不再发 HTTP。"""
    fetch = _Fetch([RuntimeError("refused")])
    for _ in range(3):
        r = await cache.get(fetch)
        assert r == DEFAULT_SCENARIO
    assert fetch.calls == 1  # 仅首败一次 HTTP


async def test_fail_ttl_expiry_retries_remote(cache, monkeypatch):
    monkeypatch.setattr(settings, "tracks_scenario_fail_ttl_sec", 0.0)
    fetch = _Fetch([RuntimeError("down"), _REMOTE_SCENARIO])
    r1 = await cache.get(fetch)
    assert r1 == DEFAULT_SCENARIO
    r2 = await cache.get(fetch)  # 负缓存即刻过期 → 重试远端成功
    assert r2 == _REMOTE_SCENARIO
    assert fetch.calls == 2


async def test_ok_ttl_expiry_refetches(cache, monkeypatch):
    monkeypatch.setattr(settings, "tracks_scenario_cache_ttl_sec", 0.0)
    fetch = _Fetch([_REMOTE_SCENARIO, _REMOTE_SCENARIO])
    await cache.get(fetch)
    await cache.get(fetch)  # TTL=0 即刻过期 → 重新拉取
    assert fetch.calls == 2


async def test_disabled_switch_zero_http(cache, monkeypatch):
    monkeypatch.setattr(settings, "tracks_scenario_remote_enabled", False)
    fetch = _Fetch([])
    r = await cache.get(fetch)
    assert r == DEFAULT_SCENARIO
    assert fetch.calls == 0


async def test_concurrent_singleflight(cache):
    """并发未命中：单飞锁只放一个 HTTP，全部拿到同一份数据。"""
    fetch = _Fetch([_REMOTE_SCENARIO])

    async def slow_fetch():
        await asyncio.sleep(0.05)  # 拉大窗口让并发协程都在锁前排队
        return await fetch()

    results = await asyncio.gather(*(cache.get(slow_fetch) for _ in range(8)))
    assert fetch.calls == 1
    assert all(r == _REMOTE_SCENARIO for r in results)


# ============ 装配链：afetch_scenario → operators.afetch_scenario ============


async def test_afetch_scenario_wiring(monkeypatch):
    """afetch_scenario 延迟 import operators 并透传其函数（可注入替换）。"""
    from app.agent.tool._shared import operators

    fetch = _Fetch([_REMOTE_SCENARIO])
    fresh = _ScenarioCache("想定", DEFAULT_SCENARIO)
    monkeypatch.setattr(operators, "afetch_scenario", fetch)
    monkeypatch.setattr(scenario_mod, "_scenario_cache", fresh)
    r = await afetch_scenario()
    assert r == _REMOTE_SCENARIO
    assert fetch.calls == 1
