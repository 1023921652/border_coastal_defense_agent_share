"""token 用量统计测试：handler 聚合 / configure hook 机制 / usage_scope /
aggregator（days 增量 + 租户快照）/ merge_increment / repository（ODKU +
探活 + 孤儿 GC + SQL 表达式）/ 个人与企业端点 e2e。

隔离手段：autouse fixture 清空 aggregator 状态；repository 测试 monkeypatch
async_session_factory；端点测试 monkeypatch auth.py 命名空间内的数据函数。
"""
import asyncio
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from sqlalchemy import Delete
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import Insert as MysqlInsert

from app.agent.llm.token_usage import aggregator as agg
from app.agent.llm.token_usage.collector import _usage_cv, usage_scope
from app.agent.llm.token_usage.merging import merge_increment
from app.agent.llm.token_usage.schemas import (
    DAY_WINDOW,
    MONTH_WINDOW,
    build_token_usage_out,
)
from app.auth.deps import AuthContext, get_current_user
from app.core.time import now_bj_naive
from app.main import app


@pytest.fixture(autouse=True)
def _reset_state():
    agg.reset_for_tests()
    yield
    agg.reset_for_tests()


# ==========================================
# 1. handler 聚合
# ==========================================
def _llm_result(model: str, in_tok: int, out_tok: int) -> LLMResult:
    msg = AIMessage(
        content="x",
        usage_metadata={
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
        },
        response_metadata={"model_name": model},
    )
    return LLMResult(generations=[[ChatGeneration(message=msg)]])


def test_handler_aggregates_by_model():
    cb = UsageMetadataCallbackHandler()
    cb.on_llm_end(_llm_result("m1", 10, 5))
    cb.on_llm_end(_llm_result("m1", 1, 2))
    cb.on_llm_end(_llm_result("m2", 100, 50))
    assert cb.usage_metadata["m1"]["input_tokens"] == 11
    assert cb.usage_metadata["m1"]["total_tokens"] == 18
    assert cb.usage_metadata["m2"]["total_tokens"] == 150


def test_handler_skips_generation_without_model_name():
    cb = UsageMetadataCallbackHandler()
    msg = AIMessage(
        content="x",
        usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        response_metadata={},  # 缺 model_name
    )
    cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]))
    assert cb.usage_metadata == {}


# ==========================================
# 2. configure hook 机制（contextvar 全链路挂载）
# ==========================================
class _SpyHandler(UsageMetadataCallbackHandler):
    def __init__(self):
        super().__init__()
        self.chain_starts = 0

    def on_chain_start(self, serialized, inputs, **kwargs):
        self.chain_starts += 1


async def test_configure_hook_attaches_without_config():
    """var set 后，无 config 的 runnable ainvoke 也被钩到（task 直连路径依据）。"""
    from langchain_core.runnables import RunnableLambda

    spy = _SpyHandler()
    tok = _usage_cv.set(spy)
    try:
        await RunnableLambda(lambda x: x).ainvoke(1)
    finally:
        _usage_cv.reset(tok)
    assert spy.chain_starts >= 1


async def test_contextvar_copies_into_created_task():
    """create_task 拷贝 contextvar（子代理 inner agent 覆盖依据）。"""
    from app.agent.llm.token_usage.collector import _usage_cv

    handler = UsageMetadataCallbackHandler()
    tok = _usage_cv.set(handler)
    try:
        async def probe():
            return _usage_cv.get()
        assert await asyncio.create_task(probe()) is handler
    finally:
        _usage_cv.reset(tok)


# ==========================================
# 3. usage_scope 语义
# ==========================================
async def test_usage_scope_records_on_normal_exit(monkeypatch):
    calls = []
    async def fake_record(*, user_id, tenant_id, usage):
        calls.append((user_id, tenant_id, dict(usage)))
    monkeypatch.setattr(agg, "arecord", fake_record)

    async with usage_scope(user_id=7, tenant_id=3):
        _usage_cv.get().on_llm_end(_llm_result("m1", 10, 5))
    assert calls == [(7, 3, {"m1": {"input_tokens": 10, "output_tokens": 5,
                                    "total_tokens": 15}})]


async def test_usage_scope_records_partial_usage_on_exception(monkeypatch):
    calls = []
    async def fake_record(**kw):
        calls.append(kw)
    monkeypatch.setattr(agg, "arecord", fake_record)

    with pytest.raises(ValueError):
        async with usage_scope(user_id=7, tenant_id=3):
            _usage_cv.get().on_llm_end(_llm_result("m1", 3, 3))
            raise ValueError("boom")
    assert len(calls) == 1  # 部分 usage 照记


async def test_usage_scope_nested_reset(monkeypatch):
    calls = []
    async def fake_record(**kw):
        calls.append(kw)
    monkeypatch.setattr(agg, "arecord", fake_record)

    async with usage_scope(user_id=1, tenant_id=1):
        outer = _usage_cv.get()
        async with usage_scope(user_id=2, tenant_id=2):
            assert _usage_cv.get() is not outer
        # 内层退出后外层 handler 仍生效（reset 语义，非 set(None)）
        assert _usage_cv.get() is outer
        outer.on_llm_end(_llm_result("m1", 1, 1))
    assert len(calls) == 1  # 内层无 usage 不记；外层记 1 次


async def test_usage_scope_disabled_skips_record(monkeypatch):
    from app.core.config import settings as real_settings
    monkeypatch.setattr(real_settings, "token_usage_enabled", False)
    calls = []
    async def fake_record(**kw):
        calls.append(kw)
    monkeypatch.setattr(agg, "arecord", fake_record)

    async with usage_scope(user_id=1, tenant_id=1):
        pass
    assert calls == []


# ==========================================
# 4. aggregator（days 增量形状 + 租户快照）
# ==========================================
async def test_arecord_accumulates_per_model_and_day():
    today = now_bj_naive().strftime("%Y-%m-%d")
    await agg.arecord(user_id=1, tenant_id=1, usage={
        "m1": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        "m2": {"input_tokens": 100, "output_tokens": 0, "total_tokens": 100},
    })
    await agg.arecord(user_id=1, tenant_id=1, usage={
        "m1": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    })
    val = agg._agg[(1, 1)]
    assert val["m1"]["days"][today]["total_tokens"] == 17
    assert val["m1"]["days"][today]["requests"] == 2
    assert val["m2"]["days"][today]["requests"] == 1
    assert val["m1"]["last_used_at"]


async def test_aflush_all_empties_and_failure_keeps_increment(monkeypatch):
    today = now_bj_naive().strftime("%Y-%m-%d")
    state = {"fail": True}

    async def fake_flush(*, enterprise_id, user_id, inc):
        if state["fail"]:
            raise RuntimeError("db down")
        return len(inc)

    monkeypatch.setattr(agg, "aflush_user_usage", fake_flush)
    await agg.arecord(user_id=1, tenant_id=2, usage={
        "m1": {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10}})
    assert await agg.aflush_all() == 0
    assert agg._agg[(2, 1)]["m1"]["days"][today]["total_tokens"] == 10  # 增量保留

    state["fail"] = False
    assert await agg.aflush_all() == 1
    assert agg._agg == {}  # 成功后清空


async def test_snapshot_all_for_tenant_filters_and_deep_copies():
    today = now_bj_naive().strftime("%Y-%m-%d")
    await agg.arecord(user_id=1, tenant_id=5, usage={
        "m1": {"input_tokens": 1, "output_tokens": 0, "total_tokens": 1}})
    await agg.arecord(user_id=2, tenant_id=5, usage={
        "m2": {"input_tokens": 2, "output_tokens": 0, "total_tokens": 2}})
    await agg.arecord(user_id=1, tenant_id=6, usage={
        "m3": {"input_tokens": 9, "output_tokens": 0, "total_tokens": 9}})

    snap = agg.snapshot_all_for_tenant(5)
    assert sorted(snap) == [1, 2]                    # 只含本租户
    assert "m3" not in {m for v in snap.values() for m in v}
    snap[1]["m1"]["days"][today]["total_tokens"] = 999  # 深拷贝：改快照
    assert agg._agg[(5, 1)]["m1"]["days"][today]["total_tokens"] == 1
    assert agg.snapshot_all_for_tenant(999) == {}


# ==========================================
# 5. merge_increment 纯函数
# ==========================================
def _day(i=0, o=0, t=None, r=1):
    return {"input_tokens": i, "output_tokens": o,
            "total_tokens": t if t is not None else i + o, "requests": r}


def test_merge_increment_adds_days_and_max_last_used():
    base = {"m1": {"days": {"2026-08-20": _day(5)}, "last_used_at": "2026-08-01 00:00:00+08:00"}}
    inc = {
        "m1": {"days": {"2026-08-20": _day(5), "2026-08-24": _day(5)},
               "last_used_at": "2026-08-24 12:00:00+08:00"},
        "m2": {"days": {}, "last_used_at": ""},
    }
    out = merge_increment(base, inc)
    m1 = out["m1"]
    assert m1["days"]["2026-08-20"]["total_tokens"] == 10  # 逐日加法
    assert m1["days"]["2026-08-24"]["total_tokens"] == 5
    assert m1["last_used_at"] == "2026-08-24 12:00:00+08:00"  # 取 max
    assert out["m2"]["last_used_at"] == ""


def test_merge_increment_dirty_never_raises():
    assert merge_increment({}, "corrupt") == {}       # inc 非 dict → 无操作
    out = merge_increment({}, {"m1": "y"})            # 模型值非 dict → 重建空壳
    assert out["m1"]["days"] == {}
    out = merge_increment({}, {"m1": {"days": "bad", "last_used_at": None}})
    assert out["m1"]["days"] == {}
    out = merge_increment({}, {"m1": {"days": {"2026-08-24": {
        "input_tokens": "3", "requests": True}}}})    # 非 int / bool 按 0
    assert out["m1"]["days"]["2026-08-24"]["input_tokens"] == 0
    assert out["m1"]["days"]["2026-08-24"]["requests"] == 0


# ==========================================
# 6. repository（mock session factory）
# ==========================================
class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value

    def fetchall(self):
        return self._value if isinstance(self._value, list) else []


class _FakeBegin:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    def __init__(self, results):
        self._results = list(results)
        self.executed = []

    def begin(self):
        return _FakeBegin()

    async def execute(self, stmt):
        self.executed.append(stmt)
        return self._results.pop(0)


class _FakeFactory:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *a):
        return False


_INC = {"m1": {"days": {"2026-08-24": _day(1, 1, t=2)},
               "last_used_at": "2026-08-24 12:00:00+08:00"}}


async def test_aflush_upserts_with_odku(monkeypatch):
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([
        _FakeResult(1),   # 探活 COUNT（membership 存在）
        _FakeResult(None),  # ODKU 执行结果
    ])
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    n = await repo.aflush_user_usage(enterprise_id=3, user_id=1, inc=_INC)
    assert n == 1
    assert isinstance(fake.executed[1], MysqlInsert)
    sql = str(fake.executed[1].compile(dialect=mysql.dialect()))
    assert "ON DUPLICATE KEY UPDATE" in sql
    # GREATEST NULL 陷阱：COALESCE 必须包裹旧值
    lower = sql.lower()
    assert "greatest" in lower and "coalesce" in lower


async def test_aflush_user_missing_discards(monkeypatch):
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([_FakeResult(0)])  # 探活 COUNT = 0
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    n = await repo.aflush_user_usage(enterprise_id=3, user_id=999, inc=_INC)
    assert n == 0
    assert len(fake.executed) == 1  # 只有探活，无 INSERT


async def test_aflush_skips_illegal_date_key(monkeypatch):
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([_FakeResult(1), _FakeResult(None)])
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    inc = {"m1": {"days": {"bad-date": _day(9, 9, t=18), "2026-08-24": _day(1, 1, t=2)},
                  "last_used_at": ""}}
    n = await repo.aflush_user_usage(enterprise_id=3, user_id=1, inc=inc)
    assert n == 1  # 非法日期行被跳过，只写 1 行


async def test_aget_series_literal_fmt_shared_expr(monkeypatch):
    """DATE_FORMAT 必须同表达式进 SELECT 与 GROUP BY（ONLY_FULL_GROUP_BY 防回归）。"""
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([_FakeResult([])])
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    await repo.aget_series(7, "%Y-%m", None)
    sql = str(fake.executed[0])
    assert sql.count("date_format") == 2   # SELECT + GROUP BY 同一表达式
    # 白名单值经 literal() 内联（literal_binds 下原样渲染，非绑定参数）
    compiled = fake.executed[0].compile(
        dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
    )
    # MySQL paramstyle=format 下字面 % 转义为 %%（执行时还原）
    assert "'%%Y-%%m'" in str(compiled)


async def test_read_paths_tenant_isolation(monkeypatch):
    """uid=None 企业级只按 eid 过滤；uid 给定追加 user_id 条件。"""
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([_FakeResult([]), _FakeResult([])])
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    await repo.aget_model_totals(7)                    # 企业级
    await repo.aget_model_totals(7, user_id=3)         # 个人
    ent_sql = str(fake.executed[0])
    personal_sql = str(fake.executed[1])
    assert "enterprise_id" in ent_sql and "user_id" not in ent_sql
    assert "enterprise_id" in personal_sql and "user_id" in personal_sql


async def test_adelete_orphans_select_then_delete_loop(monkeypatch):
    """MySQL DELETE JOIN 不支持 LIMIT → SELECT id LIMIT 再 DELETE IN。"""
    import app.agent.llm.token_usage.repository as repo
    fake = _FakeSession([
        _FakeResult([(1,), (2,)]),  # 第 1 轮 SELECT 命中 2 行
        _FakeResult(None),          # 第 1 轮 DELETE
        _FakeResult([]),            # 第 2 轮 SELECT 空 → 收敛退出
    ])
    monkeypatch.setattr(repo, "async_session_factory", lambda: _FakeFactory(fake))

    n = await repo.adelete_orphans()
    assert n == 2
    assert len(fake.executed) == 3
    assert isinstance(fake.executed[1], Delete)


# ==========================================
# 7. 个人端点 e2e
# ==========================================
def _usage_ctx() -> AuthContext:
    return AuthContext(
        user_id=1, tenant_id=1, roles=["member"], scopes=["user:read"],
        jti="j", exp=9999999999,
    )


def _get_endpoint(monkeypatch, *, totals_rows=(), series_rows=(), today_rows=(),
                  pending=None, qs="", fail_totals=False):
    import app.api.v1.auth as auth_mod

    async def fake_totals(eid, uid=None):
        if fail_totals:
            raise RuntimeError("db down")
        return list(totals_rows)

    async def fake_series(eid, fmt, since, uid=None):
        return list(series_rows)

    async def fake_today(eid, uid, today):
        return list(today_rows)

    monkeypatch.setattr(auth_mod, "aget_model_totals", fake_totals)
    monkeypatch.setattr(auth_mod, "aget_series", fake_series)
    monkeypatch.setattr(auth_mod, "aget_today", fake_today)
    monkeypatch.setattr(auth_mod, "snapshot_pending", lambda t, u: pending)
    app.dependency_overrides[get_current_user] = lambda: _usage_ctx()
    client = TestClient(app)
    resp = client.get("/v1/auth/me/token-usage" + qs)
    app.dependency_overrides.pop(get_current_user, None)
    return resp


def test_endpoint_returns_per_model_usage(monkeypatch):
    today = now_bj_naive().date().isoformat()
    totals_rows = [
        ("m1", 10, 5, 15, 2, datetime(2026, 8, 24, 12, 0, 0), datetime(2026, 8, 24, 12, 0, 5)),
        ("m2", 100, 0, 100, 1, None, None),
    ]
    series_rows = [
        ("m1", today, 6, 3, 9, 1),
        ("m2", today, 10, 0, 10, 1),
    ]
    today_rows = [("m1", 6, 3, 9, 1), ("m2", 10, 0, 10, 1)]
    resp = _get_endpoint(
        monkeypatch,
        totals_rows=totals_rows, series_rows=series_rows, today_rows=today_rows,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"]["total_tokens"] == 115       # Σ 各模型
    assert body["today"]["total_tokens"] == 19        # Σ 当日
    assert body["current_period"]["total_tokens"] == 19  # series 末桶
    assert len(body["models"]) == 2
    assert body["models"][0]["model"] == "m2"         # total_tokens 降序
    assert body["models"][0]["today"]["total_tokens"] == 10
    assert len(body["series"]) == DAY_WINDOW
    assert body["series"][-1]["period"] == today      # 升序、末桶=今天
    assert body["models"][0]["series"][-1]["total_tokens"] == 10
    assert body["updated_at"].startswith("2026-08-24")


def test_endpoint_merges_pending_memory(monkeypatch):
    today = now_bj_naive().date().isoformat()
    pending = {"m1": {"days": {today: _day(5)}, "last_used_at": "2026-08-24 13:00:00+08:00"}}
    resp = _get_endpoint(monkeypatch, pending=pending)
    body = resp.json()
    assert body["total"]["total_tokens"] == 5
    assert body["today"]["total_tokens"] == 5
    assert body["current_period"]["total_tokens"] == 5
    assert body["models"][0]["last_used_at"] == "2026-08-24 13:00:00+08:00"


def test_endpoint_corrupted_rows_returns_zeros(monkeypatch):
    """行形状损坏（列缺失）→ 全 0 + updated_at=None，绝不 500。"""
    resp = _get_endpoint(monkeypatch, totals_rows=[("m1", 1)])
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"]["total_tokens"] == 0
    assert body["models"] == []
    assert body["updated_at"] is None


def test_endpoint_query_failure_degrades(monkeypatch):
    resp = _get_endpoint(monkeypatch, fail_totals=True)
    assert resp.status_code == 200
    assert resp.json()["total"]["total_tokens"] == 0


def test_endpoint_month_granularity_fills_12_buckets(monkeypatch):
    series_rows = [("m1", "2026-08", 10, 0, 10, 1)]
    resp = _get_endpoint(
        monkeypatch, series_rows=series_rows,
        totals_rows=[("m1", 10, 0, 10, 1, None, None)],
        qs="?granularity=month",
    )
    body = resp.json()
    assert len(body["series"]) == MONTH_WINDOW
    assert body["series"][0]["period"] == "2025-09"   # 跨月补零
    assert body["series"][-1]["period"] == "2026-08"
    zeros = [p for p in body["series"] if p["total_tokens"] == 0]
    assert len(zeros) == MONTH_WINDOW - 1


def test_endpoint_year_granularity_fills_gap_years(monkeypatch):
    series_rows = [("m1", "2024", 4, 0, 4, 1), ("m1", "2026", 6, 0, 6, 1)]
    resp = _get_endpoint(
        monkeypatch, series_rows=series_rows,
        totals_rows=[("m1", 10, 0, 10, 2, None, None)],
        qs="?granularity=year",
    )
    body = resp.json()
    assert [p["period"] for p in body["series"]] == ["2024", "2025", "2026"]
    assert body["series"][1]["total_tokens"] == 0     # 中间年份补零
    assert body["series"][-1]["total_tokens"] == 6


def test_endpoint_invalid_granularity_422(monkeypatch):
    resp = _get_endpoint(monkeypatch, qs="?granularity=week")
    assert resp.status_code == 422


# ==========================================
# 8. 企业端点 e2e
# ==========================================
def _admin_ctx(scopes=("usage:enterprise",), tenant_id=1) -> AuthContext:
    return AuthContext(
        user_id=9, tenant_id=tenant_id, roles=["admin"], scopes=list(scopes),
        jti="j", exp=9999999999,
    )


def _get_ent_endpoint(monkeypatch, *, ctx=None, eid=1, totals_rows=(),
                      series_rows=(), top_rows=(), user_count=2,
                      pending_by_user=None, qs=""):
    import app.api.v1.auth as auth_mod

    async def fake_totals(eid_, uid=None):
        return list(totals_rows)

    async def fake_series(eid_, fmt, since, uid=None):
        return list(series_rows)

    async def fake_top(eid_, limit=10):
        return list(top_rows)

    async def fake_count(eid_):
        return user_count

    monkeypatch.setattr(auth_mod, "aget_model_totals", fake_totals)
    monkeypatch.setattr(auth_mod, "aget_series", fake_series)
    monkeypatch.setattr(auth_mod, "aget_top_users", fake_top)
    monkeypatch.setattr(auth_mod, "aget_user_count", fake_count)
    monkeypatch.setattr(
        auth_mod, "snapshot_all_for_tenant", lambda t: pending_by_user or {}
    )
    ctx = ctx or _admin_ctx()
    app.dependency_overrides[get_current_user] = lambda: ctx
    client = TestClient(app)
    resp = client.get(f"/v1/auth/enterprises/{eid}/token-usage{qs}")
    app.dependency_overrides.pop(get_current_user, None)
    return resp


def test_ent_endpoint_aggregates_and_ranks(monkeypatch):
    today = now_bj_naive().date().isoformat()
    totals_rows = [("m1", 10, 0, 10, 1, None, None)]
    series_rows = [("m1", today, 10, 0, 10, 1)]
    top_rows = [
        (1, "alice", 100, 9, datetime(2026, 8, 24, 12, 0, 0)),
        (2, "bob", 50, 5, None),
    ]
    resp = _get_ent_endpoint(
        monkeypatch, totals_rows=totals_rows, series_rows=series_rows,
        top_rows=top_rows, user_count=2,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"]["total_tokens"] == 10
    assert body["top_users"][0]["username"] == "alice"
    assert body["top_users"][0]["last_used_at"].startswith("2026-08-24")
    assert body["top_users"][1]["last_used_at"] is None
    assert body["user_count"] == 2
    assert "today" not in body  # 企业视图无当日字段


def test_ent_endpoint_merges_multi_user_pending(monkeypatch):
    today = now_bj_naive().date().isoformat()
    pending_by_user = {
        1: {"m1": {"days": {today: _day(5)}, "last_used_at": ""}},
        2: {"m1": {"days": {today: _day(7)}, "last_used_at": ""}},
    }
    resp = _get_ent_endpoint(monkeypatch, pending_by_user=pending_by_user)
    body = resp.json()
    assert body["total"]["total_tokens"] == 12       # 跨用户求和
    assert body["current_period"]["total_tokens"] == 12
    assert body["models"][0]["totals"]["total_tokens"] == 12


def test_ent_endpoint_scope_missing_403(monkeypatch):
    resp = _get_ent_endpoint(monkeypatch, ctx=_admin_ctx(scopes=("user:read",)))
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "insufficient_scope"


def test_ent_endpoint_cross_tenant_403(monkeypatch):
    resp = _get_ent_endpoint(
        monkeypatch, ctx=_admin_ctx(tenant_id=2), eid=1
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "cross_tenant"


def test_ent_endpoint_month_granularity(monkeypatch):
    series_rows = [("m1", "2026-07", 3, 0, 3, 1)]
    resp = _get_ent_endpoint(
        monkeypatch, series_rows=series_rows, qs="?granularity=month"
    )
    body = resp.json()
    assert len(body["series"]) == MONTH_WINDOW
    assert body["series"][-2]["period"] == "2026-07"
    assert body["series"][-2]["total_tokens"] == 3


# ==========================================
# 9. build_token_usage_out 补零（纯函数）
# ==========================================
def test_build_out_fills_missing_days_with_zero():
    today = now_bj_naive().date()
    out = build_token_usage_out(
        totals_rows=[("m1", 1, 1, 2, 1, None, None)],
        series_rows=[("m1", today.isoformat(), 1, 1, 2, 1)],
        today_rows=[("m1", 1, 1, 2, 1)],
        pending=None,
        granularity="day",
        today=today,
    )
    zeros = [p for p in out.series if p.total_tokens == 0]
    assert len(zeros) == DAY_WINDOW - 1  # 其余天补零


def test_build_out_dirty_pending_no_double_count():
    """totals = DB 全量 + pending 全部日增量；series 窗口行不得重复计入 totals。"""
    today = now_bj_naive().date()
    out = build_token_usage_out(
        totals_rows=[("m1", 100, 0, 100, 9, None, None)],
        series_rows=[("m1", today.isoformat(), 100, 0, 100, 9)],
        today_rows=[],
        pending={"m1": {"days": {today.isoformat(): _day(5)}, "last_used_at": ""}},
        granularity="day",
        today=today,
    )
    m = out.models[0]
    assert m.totals.total_tokens == 105   # DB 100 + pending 5，不重复计窗口
    assert m.series[-1].total_tokens == 105  # series 末桶叠 pending
    assert out.current_period.total_tokens == 105


# ==========================================
# 10. stream_usage 防回归
# ==========================================
def test_dashscope_stream_usage_enabled():
    from app.agent.llm.dashscope import dashscope_llm
    assert dashscope_llm.stream_usage is True
