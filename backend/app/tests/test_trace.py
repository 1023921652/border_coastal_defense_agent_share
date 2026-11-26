# trace 链路单测：contextvar 上下文语义 + recorder 永不抛/挤旧/降载 +
# flush 失败回滚重试 + trace_enabled 开关。
# no_db_reset：纯内存（buffer 级断言），DB 路径 mock repository 不触 MySQL。
import asyncio
import json
from collections import deque
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.trace import context as trace_context
from app.trace import recorder
from app.trace import repository as trace_repository

pytestmark = pytest.mark.no_db_reset


@pytest.fixture(autouse=True)
def _reset():
    recorder.reset_for_test()
    yield
    recorder.reset_for_test()


# ---------- contextvar 语义 ----------

def test_current_trace_unset_is_none():
    """未 set 时 current_trace() 返 None（散 span 语义）。"""
    assert trace_context.current_trace() is None


async def test_set_trace_visible_in_same_task_and_create_task_copy():
    """同 task await 链可见 + create_task 复制 context（PEP 567）子任务可见。"""
    trace_id = trace_context.new_trace_id("coa")
    assert "coa-" in trace_id and ":" not in trace_id

    token = trace_context.set_trace(trace_id)
    try:
        assert trace_context.current_trace() == trace_id

        async def child() -> str | None:
            return trace_context.current_trace()

        inner = await child()
        assert inner == trace_id
        # create_task 复制当前 context——LangGraph Send fanout 同范式
        task_result = await asyncio.create_task(child())
        assert task_result == trace_id
    finally:
        trace_context.reset_trace(token)
    assert trace_context.current_trace() is None


async def test_reset_with_wrong_token_does_not_raise():
    """已消费 token 二次 reset 不抛（RuntimeError 吞 + WARN），值保持不动。"""
    trace_context.set_trace("t-1")
    other_token = trace_context.set_trace("t-2")
    trace_context.reset_trace(other_token)
    assert trace_context.current_trace() == "t-1"
    # 配对恢复后再 reset 一次（已消费 token）——吞异常不炸，值不受影响
    trace_context.reset_trace(other_token)
    assert trace_context.current_trace() == "t-1"
    # 清场：显式置回 None（contextvar 无清空原语，get 语义等价未 set）
    trace_context.set_trace(None)
    assert trace_context.current_trace() is None


def test_reset_when_never_set_does_not_raise():
    """从未 set 时 reset(None) 安全（防御路径）。"""
    trace_context.reset_trace(None)


# ---------- record_span 行为 ----------

def test_record_span_basic_shape():
    recorder.record_span(
        interface="assess_intent", name="算子", agent="operator", stage_no=3,
        target_id="T-17", duration_ms=5.4,
        input_summary="target=T-17", output_summary="ok",
        request={"target": {"id": "T-17"}}, response={"intent": {}},
    )
    span = list(recorder._BUFFER)[0]
    assert span["interface"] == "assess_intent"
    assert span["ok"] is True
    assert span["duration_ms"] == 5  # round
    assert span["had_payload"] is True
    assert span["ts"] is not None
    # 无显式 trace_id 且上下文未 set → 散 span
    assert span["trace_id"] is None


def test_record_span_explicit_trace_id_wins(monkeypatch):
    """显式 trace_id 参数优先于 contextvar（异常路径 scope 已退出时用）。"""
    monkeypatch.setattr(settings, "trace_enabled", True)
    token = trace_context.set_trace("ctx-trace")
    try:
        recorder.record_span(
            interface="x", name="x", agent="c2", stage_no=5,
            trace_id="explicit-trace",
        )
    finally:
        trace_context.reset_trace(token)
    assert list(recorder._BUFFER)[0]["trace_id"] == "explicit-trace"


def test_record_span_disabled_zero_write(monkeypatch):
    """trace_enabled=False 时 record_span 直返零写入。"""
    monkeypatch.setattr(settings, "trace_enabled", False)
    recorder.record_span(interface="x", name="x", agent="c2", stage_no=5)
    assert len(recorder._BUFFER) == 0


def test_record_span_never_raises(monkeypatch):
    """埋点整体兜底：内部异常吞掉不抛（trace 故障不影响主链路）。"""
    def _boom(text, limit):
        raise RuntimeError("boom")

    monkeypatch.setattr(recorder, "_truncate", _boom)
    recorder.record_span(interface="x", name="x", agent="c2", stage_no=5)
    # 未抛即通过


def test_buffer_evicts_oldest_when_full(monkeypatch):
    """buffer 满挤最旧（deque maxlen 语义）——小 maxlen 验证丢最旧保最新。"""
    small = deque(maxlen=3)
    monkeypatch.setattr(recorder, "_BUFFER", small)
    for i in range(5):
        recorder.record_span(interface=f"op{i}", name="x", agent="operator", stage_no=3)
    assert [s["interface"] for s in small] == ["op2", "op3", "op4"]


# ---------- payload 降载 ----------

def test_build_payload_gradual_degrade(monkeypatch):
    """超限逐级丢 attributes → response → 只留截断标记。"""
    big = "x" * 4096
    span = {
        "request": {"q": big}, "response": {"r": big},
        "attributes": {"a": big}, "error_text": None,
    }
    # 上限收到极小 → 第一轮（全量）超限 → 丢 attributes 仍超 → 丢 response 仍超 → 截断标记
    monkeypatch.setattr(settings, "trace_span_json_max_bytes", 512)
    payload = recorder._build_payload(dict(span))
    assert payload is not None and payload.get("truncated") is True
    assert "size_exceeded" in payload

    # 中间上限（全量 ~12.3KB 超限，丢 attributes 后 ~8.2KB 通过）
    monkeypatch.setattr(settings, "trace_span_json_max_bytes", 10000)
    payload2 = recorder._build_payload(dict(span))
    assert "attributes" not in payload2
    assert payload2.get("truncated") is True

    # 全量放得下：三键齐全无截断标记
    monkeypatch.setattr(settings, "trace_span_json_max_bytes", 1 << 20)
    payload3 = recorder._build_payload(dict(span))
    assert set(payload3) == {"request", "response", "attributes"}


def test_build_payload_none_when_no_payload_keys():
    assert recorder._build_payload({"request": None, "response": None}) is None


def test_build_payload_includes_error_text():
    payload = recorder._build_payload(
        {"request": {"a": 1}, "response": None, "attributes": None, "error_text": "E_V"}
    )
    assert payload is not None and payload["error"] == "E_V"


def test_build_payload_flat_flattens_with_error():
    """flat 平铺通道：消息键与元属性直入 payload 顶层 + error 附加（失败轮）。"""
    payload = recorder._build_payload({
        "flat": {"SystemMessage": "sys", "HumanMessage": "hi",
                 "ToolMessage": "md", "AIMessage": None,
                 "trigger": "timer", "thread_id": "supervisor-timer"},
        "error_text": "RuntimeError: x",
    })
    assert payload == {
        "SystemMessage": "sys", "HumanMessage": "hi",
        "ToolMessage": "md", "AIMessage": None,
        "trigger": "timer", "thread_id": "supervisor-timer",
        "error": "RuntimeError: x",
    }


def test_build_payload_flat_wins_over_request():
    """flat 与 request/response/attributes 同传：flat 优先其余忽略（互斥语义）。"""
    payload = recorder._build_payload({
        "flat": {"k": "v"},
        "request": {"ignored": 1}, "response": {"ignored": 2},
        "attributes": {"ignored": 3}, "error_text": None,
    })
    assert payload == {"k": "v"}


async def test_aspan_detail_drops_summary_keys(monkeypatch):
    """L1 详情响应契约：无 input_summary/output_summary（DB 列保留供列表
    tooltip 消费，只是详情 JSON 不再显示）；对话面键按 _DETAIL_KEY_ORDER
    重排——payload_json 给乱序 dict 模拟 MySQL JSON 列读出序。"""
    row = SimpleNamespace(
        id=7, trace_id="t-1", stage_no=1, agent="supervisor",
        interface="supervisor_activation", name="定时激活主控智能体",
        target_id=None, task_id=None, ok=True, duration_ms=1234,
        error_text=None,
        # 乱序：模拟 MySQL「键长升序」重排后的读出形态
        payload_json={"trigger": "timer", "AIMessage": None, "thread_id": "supervisor-timer",
                      "ToolMessage": "md", "HumanMessage": "hi", "SystemMessage": "sys",
                      "AIMessageToolCall": {"name": "run_maritime_round", "args": {}},
                      "error": "RuntimeError: x"},
        ts=datetime(2026, 11, 25, 10, 0, 0),
        input_summary="in", output_summary="out",  # DB 列仍在——响应必须丢弃
    )

    class _FakeSession:
        async def scalar(self, *_args, **_kw):
            return row

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(
        trace_repository, "async_session_factory", lambda: _FakeSession()
    )
    d = await trace_repository.aspan_detail(7)
    assert d is not None
    assert "input_summary" not in d and "output_summary" not in d
    # 恢复对话时序键序；未命中键（error）按读出序殿后
    assert list(d["payload"].keys()) == [
        "SystemMessage", "HumanMessage", "AIMessageToolCall",
        "ToolMessage", "AIMessage", "trigger", "thread_id", "error",
    ]
    assert d["payload"]["SystemMessage"] == "sys" and d["payload"]["trigger"] == "timer"


async def test_aspan_detail_non_chat_payload_order_untouched(monkeypatch):
    """非对话面 span（request/response/attributes 结构）零命中键 → 原序
    不动（重排兼容性守护）。"""
    row = SimpleNamespace(
        id=9, trace_id="t-2", stage_no=2, agent="operator",
        interface="assess_intent", name="意图研判", target_id="T-17",
        task_id=None, ok=True, duration_ms=8,
        error_text=None,
        payload_json={"response": {"intent": {}}, "request": {"target": {}}},
        ts=datetime(2026, 11, 25, 10, 0, 1),
        input_summary=None, output_summary="ok",
    )

    class _FakeSession:
        async def scalar(self, *_args, **_kw):
            return row

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(
        trace_repository, "async_session_factory", lambda: _FakeSession()
    )
    d = await trace_repository.aspan_detail(9)
    assert list(d["payload"].keys()) == ["response", "request"]


# ---------- flush 失败回滚重试 ----------

async def test_flush_once_pushes_back_on_db_failure(monkeypatch):
    """写库失败整批回 buffer 头保序（下轮重试），异常上抛由 loop WARN。"""
    recorder.record_span(interface="a", name="x", agent="operator", stage_no=3)
    recorder.record_span(interface="b", name="x", agent="operator", stage_no=3)
    boom = AsyncMock(side_effect=RuntimeError("db down"))
    monkeypatch.setattr(trace_repository, "abatch_insert", boom)

    with pytest.raises(RuntimeError):
        await recorder._flush_once()
    # 整批回滚保序
    assert [s["interface"] for s in recorder._BUFFER] == ["a", "b"]


async def test_flush_once_success_clears_buffer(monkeypatch):
    insert = AsyncMock(return_value=None)
    monkeypatch.setattr(trace_repository, "abatch_insert", insert)
    recorder.record_span(interface="a", name="x", agent="c2", stage_no=5,
                         request={"type": "card"})
    written = await recorder._flush_once()
    assert written == 1
    assert len(recorder._BUFFER) == 0
    # 行已组装为 DB 形态（payload_json 已构建、enterprise_id 注入）
    row = insert.call_args.args[0][0] if insert.call_args.args else insert.call_args[0][0]
    assert row["interface"] == "a"
    assert row["payload_json"] == {"request": {"type": "card"}}
    assert row["enterprise_id"] == settings.tracks_system_tenant_id


async def test_gc_once_skips_when_disabled(monkeypatch):
    """retention_days<=0 直返 0 不触库。"""
    monkeypatch.setattr(settings, "trace_retention_days", 0)
    assert await recorder._gc_once() == 0


# ---------- flush loop 容错 ----------

async def test_flush_loop_survives_failure(monkeypatch):
    """flusher 单轮失败不退出循环（下一拍继续）。"""
    monkeypatch.setattr(settings, "trace_flush_interval_sec", 0.01)
    monkeypatch.setattr(settings, "trace_retention_days", 0)
    calls = {"n": 0}

    async def _flaky_flush():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        raise asyncio.CancelledError  # 第二拍退出循环（模拟任务取消）

    monkeypatch.setattr(recorder, "_flush_once", _flaky_flush)
    with pytest.raises(asyncio.CancelledError):
        await recorder.trace_flush_loop()
    assert calls["n"] == 2  # 第一拍失败后循环存活进入第二拍


def test_take_batch_serializes_payload_only_once():
    """_push_back 回滚的行重取时不重复组装 payload（幂等）。"""
    recorder.record_span(interface="a", name="x", agent="operator", stage_no=3,
                         request={"k": 1})
    batch = recorder._take_batch()
    assert batch[0]["payload_json"] == {"request": {"k": 1}}
    recorder._push_back(batch)
    batch2 = recorder._take_batch()
    assert batch2[0]["payload_json"] == {"request": {"k": 1}}
    assert json.dumps(batch2[0]["payload_json"])  # JSON 可序列化
