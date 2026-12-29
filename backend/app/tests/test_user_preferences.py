"""用户偏好学习中间件单测（Mock LLM + tmp_path，不依赖 Redis/MySQL）。

覆盖：Store 读写/缓存/独占标志、注入幂等、触发水位（含 env 阈值可调 +
系统回写消息排除/水位自愈）、checkpoint 裁剪（官方 RemoveMessage 模式 +
add_messages reducer 语义）、后台总结异常矩阵、no_usage_metering 计量隔离。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES, add_messages

from app.agent.middleware.preference_injection import (
    PreferenceInjectionMiddleware, _INJECTION_HEADER,
)
from app.agent.middleware.preference_summarization import (
    PreferenceSummarizationMiddleware,
)
from app.agent.user_preferences.store import PreferenceStore
from app.main import app


# ============ 测试工具 ============

class FakeLLM:
    """总结 LLM 替身：可控返回内容 / 抛异常 / 记录调用次数与收到的 config。"""

    def __init__(self, content: str = "## 角色\n指挥值班用户", exc: Exception | None = None):
        self.content = content
        self.exc = exc
        self.calls = 0
        self.configs: list = []

    async def ainvoke(self, msgs, config=None, **kw):
        self.calls += 1
        self.configs.append(config)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(content=self.content)


def h(i: int) -> HumanMessage:
    return HumanMessage(content=f"h{i}", id=f"h{i}")


def ai(i: int, with_call: bool = False) -> AIMessage:
    return AIMessage(
        content=f"a{i}",
        id=f"a{i}",
        tool_calls=[{"name": "t", "args": {}, "id": f"tc{i}"}] if with_call else [],
    )


def t(i: int) -> ToolMessage:
    return ToolMessage(content=f"t{i}", tool_call_id=f"tc{i}", id=f"tm{i}")


def make_state(n_user: int, watermark: int | None = None) -> dict:
    """n_user 轮对话（每轮 H + A），带身份与可选水位。"""
    msgs = []
    for i in range(n_user):
        msgs.append(h(i))
        msgs.append(ai(i))
    state = {"messages": msgs, "user_id": 2, "tenant_id": 1}
    if watermark is not None:
        state["pref_last_summarized_count"] = watermark
    return state


@pytest.fixture
def store(tmp_path: Path) -> PreferenceStore:
    return PreferenceStore(root=tmp_path, cache_ttl=60.0)


@pytest.fixture(autouse=True)
def pin_user_prefs_defaults(monkeypatch):
    """钉死 USER_PREFS 设置，隔离 .env 中用户自定义值（如 threshold=4）对
    测试的干扰；用例内 monkeypatch 后执行，可覆盖本 fixture 的值。"""
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_enabled", True)
    monkeypatch.setattr(settings, "user_prefs_summarize_threshold", 10)
    monkeypatch.setattr(settings, "user_prefs_window_max", 40)
    monkeypatch.setattr(settings, "user_prefs_keep_recent_messages", 20)
    monkeypatch.setattr(settings, "user_prefs_llm_timeout_sec", 60.0)
    monkeypatch.setattr(settings, "user_prefs_max_concurrent_summaries", 2)
    monkeypatch.setattr(settings, "user_prefs_max_chars", 2000)


# ============ 1. Store ============

async def test_store_roundtrip_and_layout(store, tmp_path):
    await store.asave(1, 2, "## 角色\n测试")
    path = tmp_path / "enterprise-1" / "user-2" / "preferences.md"
    assert path.read_text(encoding="utf-8") == "## 角色\n测试"
    assert await store.aload(1, 2) == "## 角色\n测试"


async def test_store_missing_returns_empty(store):
    assert await store.aload(9, 9) == ""


async def test_store_cache_hit_and_invalidate(store, tmp_path):
    await store.asave(1, 2, "v1")
    assert await store.aload(1, 2) == "v1"
    # 缓存命中：删文件后 TTL 内仍返缓存值
    (tmp_path / "enterprise-1" / "user-2" / "preferences.md").unlink()
    assert await store.aload(1, 2) == "v1"
    # asave 主动失效缓存
    await store.asave(1, 2, "v2")
    assert await store.aload(1, 2) == "v2"


async def test_store_load_sync(store):
    await store.asave(1, 2, "sync")
    assert store.load_sync(1, 2) == "sync"
    assert store.load_sync(9, 9) == ""


def test_store_acquire_release_exclusive(store):
    assert store.try_acquire(1, 2) is True
    assert store.try_acquire(1, 2) is False  # 同用户互斥
    assert store.try_acquire(1, 3) is True   # 其他用户不受影响
    store.release(1, 3)
    store.release(1, 2)
    assert store.try_acquire(1, 2) is True   # 释放后可再占


# ============ 2. 注入中间件 ============

def make_injection(store) -> PreferenceInjectionMiddleware:
    return PreferenceInjectionMiddleware(store=store, base_prompt="BASE_PROMPT")


def make_request(prefs_state: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        state=prefs_state if prefs_state is not None else {"user_id": 2, "tenant_id": 1},
        system_message=None,
    )


async def test_inject_replaces_system_message(store):
    await store.asave(1, 2, "## 角色\n指挥值班")
    mw = make_injection(store)
    req = make_request()
    req.system_message = type("SM", (), {"content": "BASE_PROMPT"})()
    captured = {}

    async def handler(r):
        captured["msg"] = r.system_message
        return "ok"

    assert await mw.awrap_model_call(req, handler) == "ok"
    assert captured["msg"].content.startswith("BASE_PROMPT")
    assert _INJECTION_HEADER.strip() in captured["msg"].content
    assert "指挥值班" in captured["msg"].content


async def test_inject_empty_prefs_keeps_base(store):
    mw = make_injection(store)
    req = make_request()
    original = type("SM", (), {"content": "BASE_PROMPT"})()
    req.system_message = original
    captured = {}

    async def handler(r):
        captured["msg"] = r.system_message
        return "ok"

    await mw.awrap_model_call(req, handler)
    assert captured["msg"] is original  # 空档案不动 system_message


async def test_inject_identity_missing_passthrough(store):
    await store.asave(1, 2, "有档案但无身份")
    mw = make_injection(store)
    req = make_request(prefs_state={})  # 无 user_id/tenant_id
    req.system_message = type("SM", (), {"content": "BASE_PROMPT"})()
    captured = {}

    async def handler(r):
        captured["msg"] = r.system_message
        return "ok"

    await mw.awrap_model_call(req, handler)
    assert captured["msg"].content == "BASE_PROMPT"  # 直接放行


async def test_inject_idempotent_no_duplication(store):
    await store.asave(1, 2, "档案内容")
    mw = make_injection(store)

    async def run_once() -> str:
        req = make_request()
        req.system_message = type("SM", (), {"content": "BASE_PROMPT"})()
        captured = {}

        async def handler(r):
            captured["msg"] = r.system_message
            return "ok"

        await mw.awrap_model_call(req, handler)
        return captured["msg"].content

    first = await run_once()
    second = await run_once()
    # 两次调用均从 base 整体重建，不重复追加（幂等）
    assert first == second
    assert first.count("档案内容") == 1


def test_inject_sync_path(store):
    store.load_sync = lambda *a: "同步档案"
    mw = make_injection(store)
    req = make_request()
    req.system_message = type("SM", (), {"content": "BASE_PROMPT"})()
    captured = {}

    def handler(r):
        captured["msg"] = r.system_message
        return "ok"

    mw.wrap_model_call(req, handler)
    assert "同步档案" in captured["msg"].content


# ============ 3. 触发水位 ============

def make_summarizer(store, llm: FakeLLM) -> PreferenceSummarizationMiddleware:
    return PreferenceSummarizationMiddleware(store=store, get_llm_fn=lambda: llm)


async def drain_bg(mw: PreferenceSummarizationMiddleware) -> None:
    if mw._bg_tasks:
        await asyncio.gather(*list(mw._bg_tasks), return_exceptions=True)


async def test_threshold_not_reached(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    updates = await mw.abefore_model(make_state(9), None)
    assert updates is None
    await drain_bg(mw)
    assert llm.calls == 0


async def test_threshold_triggers_once_and_advances(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    updates = await mw.abefore_model(make_state(10), None)
    assert updates is not None
    assert updates["pref_last_summarized_count"] >= 1
    await drain_bg(mw)
    assert llm.calls == 1
    assert "指挥值班" in await store.aload(1, 2)


async def test_retrigger_at_twenty(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    # 水位 10 + 当前 20 → 再触发
    updates = await mw.abefore_model(make_state(20, watermark=10), None)
    assert updates is not None
    await drain_bg(mw)
    assert llm.calls == 1


async def test_threshold_env_configurable(store, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_summarize_threshold", 3)
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    assert await mw.abefore_model(make_state(2), None) is None
    updates = await mw.abefore_model(make_state(3), None)
    assert updates is not None
    await drain_bg(mw)
    assert llm.calls == 1


async def test_threshold_clamped_low(store, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_summarize_threshold", 1)  # clamp 到 3
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    assert await mw.abefore_model(make_state(2), None) is None
    assert await mw.abefore_model(make_state(3), None) is not None
    await drain_bg(mw)


async def test_inflight_flag_skips(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    assert store.try_acquire(1, 2) is True  # 模拟同用户总结在跑
    try:
        assert await mw.abefore_model(make_state(10), None) is None
    finally:
        store.release(1, 2)
    await drain_bg(mw)
    assert llm.calls == 0


async def test_no_retry_after_llm_failure(store):
    llm = FakeLLM(exc=RuntimeError("provider down"))
    mw = make_summarizer(store, llm)
    updates = await mw.abefore_model(make_state(10), None)
    assert updates is not None  # 水位照推进
    await drain_bg(mw)
    assert llm.calls == 1
    # 同一 state 再调：user_count == 水位 → 不再触发（不重试）
    assert await mw.abefore_model(updates | {"messages": make_state(10)["messages"]}, None) is None
    assert llm.calls == 1


async def test_disabled_flag_skips(store, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_enabled", False)
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    assert await mw.abefore_model(make_state(50), None) is None
    await drain_bg(mw)
    assert llm.calls == 0


# ============ 3b. 系统回写消息排除（防画像污染）============


def wb_h(i: int) -> HumanMessage:
    """带 ba_system_writeback 标记的回写 Human（研判材料，非值班员对话）。"""
    return HumanMessage(
        content=f"研判材料{i}",
        id=f"wb-h{i}",
        additional_kwargs={"ba_system_writeback": True},
    )


def wb_ai(i: int) -> AIMessage:
    """带 ba_system_writeback 标记的回写 AI（研判结论，非值班员对话）。"""
    return AIMessage(
        content=f"研判结论{i}",
        id=f"wb-a{i}",
        additional_kwargs={"ba_system_writeback": True},
    )


def make_polluted_state(n_writeback: int, n_user: int, watermark: int | None = None) -> dict:
    """n_writeback 轮研判回写混在 n_user 轮真实对话之前的污染态 state。"""
    msgs: list = []
    for i in range(n_writeback):
        msgs.append(wb_h(i))
        msgs.append(wb_ai(i))
    msgs.extend(make_state(n_user)["messages"])
    state = {"messages": msgs, "user_id": 2, "tenant_id": 1}
    if watermark is not None:
        state["pref_last_summarized_count"] = watermark
    return state


async def test_writeback_messages_excluded_from_watermark(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    # 50 轮研判回写（15s/轮 ≈ 12 分钟即可冲满旧版无差别水位）+ 9 轮真实
    # 对话：过滤口径下 user_count=9 < 10 → 不触发总结也不写档案
    assert await mw.abefore_model(make_polluted_state(50, 9), None) is None
    await drain_bg(mw)
    assert llm.calls == 0
    assert await store.aload(1, 2) == ""


async def test_writeback_messages_excluded_from_summary_window(store):
    class CaptureLLM(FakeLLM):
        """额外捕获喂给总结 LLM 的 payload（末条 HumanMessage 内容）。"""

        def __init__(self):
            super().__init__()
            self.payloads: list[str] = []

        async def ainvoke(self, msgs, config=None, **kw):
            self.payloads.append(msgs[-1].content)
            return await super().ainvoke(msgs, config, **kw)

    llm = CaptureLLM()
    mw = make_summarizer(store, llm)
    # 30 轮回写混在 12 轮真实对话前：触发总结时增量窗口只取真实对话，
    # 研判材料/结论不得进入画像证据
    updates = await mw.abefore_model(make_polluted_state(30, 12), None)
    assert updates is not None
    await drain_bg(mw)
    assert llm.calls == 1
    payload = llm.payloads[0]
    assert "研判材料" not in payload
    assert "研判结论" not in payload
    assert "[用户] h0" in payload
    assert "[用户] h11" in payload


async def test_watermark_written_back_when_exceeds_user_count(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    # 存量污染自愈：旧口径水位 40 按含回写消息的计数推进，过滤后
    # user_count=4 → 写回修正水位为 4（本轮不总结、不裁剪），
    # 解除「user_count - watermark 恒负」永不触发的死锁
    updates = await mw.abefore_model(make_state(4, watermark=40), None)
    assert updates == {"pref_last_summarized_count": 4}
    await drain_bg(mw)
    assert llm.calls == 0
    # 水位修正后再攒满 10 条真实 user 消息 → 恢复正常触发
    assert await mw.abefore_model(make_state(14, watermark=4), None) is not None
    await drain_bg(mw)
    assert llm.calls == 1


# ============ 4. checkpoint 裁剪（官方 RemoveMessage 模式）============

def test_compute_trim_keep_ge_total_noop():
    msgs = [h(0), ai(0), h(1), ai(1)]
    cut, preserved = PreferenceSummarizationMiddleware._compute_trim(msgs, 10)
    assert cut == 0
    assert preserved is msgs


def test_compute_trim_human_boundary():
    msgs = [h(0), ai(0), h(1), ai(1), h(2), ai(2)]
    cut, preserved = PreferenceSummarizationMiddleware._compute_trim(msgs, 2)
    # target=4 落在 h(2) → 整轮保留 [h2, a2]
    assert cut == 4
    assert [m.id for m in preserved] == ["h2", "a2"]


def test_compute_trim_tool_message_pair_backtracked():
    # target 恰落在 ToolMessage 上 → 回溯到持有 tc6 的 AIMessage（整对保留），
    # 再前移到 HumanMessage 轮次边界
    msgs = [h(0), ai(1, with_call=True), t(1), ai(2), h(3),
            h(5), ai(6, with_call=True), t(6), ai(7), h(8)]
    # 10 条 keep=2 → target=8 → msgs[8] 恰是 ai(7)（非 Tool）→ 前移 Human → h(8)?
    # 重构用例：keep=1 → target=9 → msgs[9]=h(8)
    cut, preserved = PreferenceSummarizationMiddleware._compute_trim(msgs, 1)
    assert cut == 9  # h(8) 本身是 HumanMessage 边界
    assert [m.id for m in preserved] == ["h8"]

    # 让 target 落在 t(6)（index 7）：keep=3 → target=7
    cut2, preserved2 = PreferenceSummarizationMiddleware._compute_trim(msgs, 3)
    assert msgs[7] is not None
    # 回溯：t(6) → ai(6)（index 6）→ Human 边界 h(5)（index 5）
    assert cut2 == 5
    ids2 = [m.id for m in preserved2]
    assert ids2[0] == "h5"
    # AI(tool_calls)/Tool 配对完整保留（ToolMessage id 前缀是 tm）
    assert "a6" in ids2 and "tm6" in ids2


def test_compute_trim_ensures_ids():
    no_id = [HumanMessage(content="x"), AIMessage(content="y")]
    cut, preserved = PreferenceSummarizationMiddleware._compute_trim(list(no_id), 0)
    assert all(m.id is not None for m in no_id)  # 补 id 后才可进 reducer


def test_trim_updates_reducer_semantics():
    msgs = [h(0), ai(0), h(1), ai(1), h(2), ai(2), h(3), ai(3)]
    cut, preserved = PreferenceSummarizationMiddleware._compute_trim(list(msgs), 2)
    assert cut > 0
    update_msgs = [
        type("RM", (), {"id": REMOVE_ALL_MESSAGES})()  # RemoveMessage 占位
    ]
    # 用真实 RemoveMessage 喂 reducer
    from langchain_core.messages import RemoveMessage
    update_msgs = [RemoveMessage(id=REMOVE_ALL_MESSAGES), *preserved]
    result = add_messages(msgs, update_msgs)
    # REMOVE_ALL + 重加语义：结果恰等于保留后缀
    assert list(result) == preserved


async def test_watermark_realigned_to_preserved_suffix(store):
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    state = make_state(30)  # 30 轮 60 条消息，keep 默认 20 → 裁剪
    updates = await mw.abefore_model(state, None)
    await drain_bg(mw)
    assert "messages" in updates  # 确实发生裁剪
    preserved = updates["messages"][1:]  # 跳过 RemoveMessage
    human_in_preserved = sum(1 for m in preserved if isinstance(m, HumanMessage))
    assert updates["pref_last_summarized_count"] == human_in_preserved
    # 配对完整性：保留后缀内每个 tool_call 都有响应
    tool_call_ids = {
        tc.get("id") for m in preserved if isinstance(m, AIMessage)
        for tc in (m.tool_calls or [])
    }
    responded = {m.tool_call_id for m in preserved if isinstance(m, ToolMessage)}
    assert tool_call_ids <= responded


# ============ 5. 后台总结异常矩阵 ============

async def test_bg_overwrites_md(store):
    await store.asave(1, 2, "旧档案")
    llm = FakeLLM(content="## 角色\n新档案")
    mw = make_summarizer(store, llm)
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)
    assert await store.aload(1, 2) == "## 角色\n新档案"


async def test_bg_llm_error_keeps_old_md(store):
    await store.asave(1, 2, "旧档案")
    llm = FakeLLM(exc=RuntimeError("boom"))
    mw = make_summarizer(store, llm)
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)
    assert await store.aload(1, 2) == "旧档案"
    assert store.try_acquire(1, 2) is True  # finally 已释放标志
    store.release(1, 2)


async def test_bg_timeout_swallowed(store, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_llm_timeout_sec", 0.01)

    class SlowLLM(FakeLLM):
        async def ainvoke(self, msgs, config=None, **kw):
            self.calls += 1
            await asyncio.sleep(1)

    mw = make_summarizer(store, SlowLLM())
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)  # 超时被吞，不抛
    assert await store.aload(1, 2) == ""
    assert store.try_acquire(1, 2) is True
    store.release(1, 2)


async def test_bg_content_hard_truncated(store, monkeypatch):
    # _MAX_PREFS_CHARS 是模块 import 期固化的常量（settings 快照），须直接
    # patch 模块属性；patch settings.user_prefs_max_chars 无效（API 用例才读它）
    from app.agent.middleware import preference_summarization as psm
    monkeypatch.setattr(psm, "_MAX_PREFS_CHARS", 2000)
    llm = FakeLLM(content="x" * 5000)
    mw = make_summarizer(store, llm)
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)
    assert len(await store.aload(1, 2)) == 2000  # 硬上限 _MAX_PREFS_CHARS


async def test_bg_empty_llm_output_not_saved(store):
    llm = FakeLLM(content="   ")
    mw = make_summarizer(store, llm)
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)
    assert await store.aload(1, 2) == ""


# ============ 6. 触发零阻塞 / 前端隔离 / 并发上限 ============

async def test_trigger_path_zero_io_await(store):
    """abefore_model 触发路径零 IO await：aload 只在 bg task 内调用。

    asyncio 语义：create_task 只调度不执行，测试协程从 await abefore_model
    返回到断言之间无 await → bg 不可能已运行 → 此刻 aload 计数非 0 只能
    来自触发路径本身。
    """
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    aload_calls: list = []
    orig_aload = store.aload

    async def spy_aload(*a, **kw):
        aload_calls.append(a)
        return await orig_aload(*a, **kw)

    store.aload = spy_aload
    updates = await mw.abefore_model(make_state(10), None)
    assert updates is not None
    assert aload_calls == []  # 触发路径未读档（old_md 已移 bg）
    await drain_bg(mw)
    assert len(aload_calls) == 1  # bg task 内读取
    store.aload = orig_aload


async def test_bg_llm_callbacks_isolated_from_sse(store):
    """bg LLM 必须显式空 callbacks——否则从 create_task 拷贝的 contextvar
    继承主 run 的 SSE handler（ensure_config L271），总结 token 流进前端。"""
    llm = FakeLLM()
    mw = make_summarizer(store, llm)
    await mw.abefore_model(make_state(10), None)
    await drain_bg(mw)
    assert llm.calls == 1
    assert llm.configs[0] is not None
    assert llm.configs[0].get("callbacks") == []  # 防前端泄露回归


async def test_asave_write_through_cache(store, tmp_path):
    """asave 写穿：落盘后删文件，aload 仍返新值（注入热路径零磁盘读）。"""
    await store.asave(1, 2, "v1")
    (tmp_path / "enterprise-1" / "user-2" / "preferences.md").unlink()
    assert await store.aload(1, 2) == "v1"
    # 冷启动路径：新 store 实例（空缓存）从磁盘读
    await store.asave(1, 2, "v2")
    (tmp_path / "enterprise-1" / "user-2" / "preferences.md").unlink()
    cold = PreferenceStore(root=tmp_path, cache_ttl=60.0)
    # 文件已删（写穿值只在本实例缓存）→ 冷实例返空
    assert await cold.aload(1, 2) == ""


async def test_semaphore_caps_concurrent_summaries(store, monkeypatch):
    """全局总结并发上限：3 用户同时触发，同时在飞 ainvoke 峰值 ≤ 2。"""
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_summarize_threshold", 3)
    monkeypatch.setattr(settings, "user_prefs_max_concurrent_summaries", 2)

    class CountingLLM(FakeLLM):
        inflight = 0
        peak = 0

        async def ainvoke(self, msgs, config=None, **kw):
            self.calls += 1
            type(self).inflight += 1
            type(self).peak = max(type(self).peak, type(self).inflight)
            await asyncio.sleep(0.05)
            type(self).inflight -= 1
            return SimpleNamespace(content="ok")

    llm = CountingLLM()
    mw = make_summarizer(store, llm)
    # 3 个不同用户满阈值触发（abefore_model 内 create_task 后无 await，
    # 逐个触发即可构造 3 个并发 bg）
    for uid in (2, 3, 4):
        state = make_state(3)
        state["user_id"] = uid
        assert await mw.abefore_model(state, None) is not None
    await drain_bg(mw)
    assert llm.calls == 3
    assert CountingLLM.peak <= 2  # semaphore 生效


# ============ 7. 计量隔离 ============

async def test_no_usage_metering_shields_handler(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "token_usage_enabled", True)
    from app.agent.llm.token_usage import aggregator
    from app.agent.llm.token_usage.collector import _usage_cv, no_usage_metering, usage_scope

    recorded: list[dict] = []

    async def fake_arecord(**kw):
        recorded.append(kw)

    monkeypatch.setattr(aggregator, "arecord", fake_arecord)

    async with usage_scope(user_id=1, tenant_id=1):
        handler = _usage_cv.get()
        assert handler is not None
        async with no_usage_metering():
            assert _usage_cv.get() is None  # 遮蔽外层 handler
        assert _usage_cv.get() is handler  # 恢复
    # usage 为空（无真实 LLM 调用）→ 不上报
    assert recorded == []


async def test_usage_scope_still_records_when_enabled(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "token_usage_enabled", True)
    from app.agent.llm.token_usage import aggregator
    from app.agent.llm.token_usage.collector import _usage_cv, usage_scope

    recorded: list[dict] = []

    async def fake_arecord(**kw):
        recorded.append(kw)

    monkeypatch.setattr(aggregator, "arecord", fake_arecord)

    async with usage_scope(user_id=1, tenant_id=1):
        # 直接向 handler 塞 usage 模拟真实 LLM 调用产出
        _usage_cv.get().usage_metadata["test-model"] = {
            "input_tokens": 10, "output_tokens": 5,
            "total_tokens": 15,
        }
    assert len(recorded) == 1  # 正常路径照常计量（对照组）


# ============ 8. REST API e2e（/v1/user-preferences）============

def _api_ctx(uid: int = 2, eid: int = 1):
    from app.auth.deps import AuthContext
    return AuthContext(
        user_id=uid,
        tenant_id=eid,
        roles=["member"],
        scopes=["enterprise:read"],
        jti="test-jti",
        exp=9999999999,
    )


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    """端点隔离环境：tmp store 替换 get_preference_store + 认证 override。

    limiter.reset() 清计数：slowapi 内存存储进程级共享，防跨用例 PUT 累计
    触发 429（reset 失败仅忽略——Redis backend 下无本地计数可清）。
    返回 (store, current)；current["ctx"] 可切换身份做跨用户用例。
    """
    import app.api.v1.user_preferences as ep
    from app.auth.deps import get_current_user
    from app.core.rate_limit import limiter

    store = PreferenceStore(root=tmp_path, cache_ttl=60.0)
    monkeypatch.setattr(ep, "get_preference_store", lambda: store)
    current = {"ctx": _api_ctx()}
    app.dependency_overrides[get_current_user] = lambda: current["ctx"]
    try:
        limiter.reset()
    except Exception:
        pass
    yield store, current
    app.dependency_overrides.pop(get_current_user, None)
    try:
        limiter.reset()
    except Exception:
        pass


def _client():
    # 不用 with：不触发 lifespan（不连 Redis/MySQL），路由层逻辑已足够覆盖
    from fastapi.testclient import TestClient
    return TestClient(app)


def test_api_get_empty_profile(api_env, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_max_chars", 2000)
    r = _client().get("/v1/user-preferences")
    assert r.status_code == 200
    body = r.json()
    assert body["content"] == ""
    assert body["updated_at"] is None
    assert body["max_chars"] == 2000


def test_api_put_then_get_roundtrip(api_env):
    r = _client().put("/v1/user-preferences", json={"content": "## 角色与职责\n手动编辑版"})
    assert r.status_code == 200
    assert r.json()["content"] == "## 角色与职责\n手动编辑版"
    assert r.json()["updated_at"] is not None

    r2 = _client().get("/v1/user-preferences")
    assert r2.status_code == 200
    assert "手动编辑版" in r2.json()["content"]
    assert r2.json()["updated_at"] is not None


def test_api_put_injection_effect(api_env):
    """应用生效链路：PUT 写穿缓存 → 注入中间件下一次 model call 拿到用户版。"""
    _client().put("/v1/user-preferences", json={"content": "## 业务习惯\n偏好表格输出"})

    store, _ = api_env
    mw = make_injection(store)
    req = make_request()  # state 默认 user_id=2 / tenant_id=1，与 _api_ctx 一致
    req.system_message = type("SM", (), {"content": "BASE_PROMPT"})()
    captured = {}

    def handler(r):
        captured["msg"] = r.system_message
        return "ok"

    assert mw.wrap_model_call(req, handler) == "ok"
    assert "偏好表格输出" in captured["msg"].content


def test_api_put_too_large_413(api_env, monkeypatch, tmp_path):
    from app.core.config import settings
    monkeypatch.setattr(settings, "user_prefs_max_chars", 100)
    r = _client().put("/v1/user-preferences", json={"content": "超" * 101})
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "content_too_large"
    # 写盘前拦截：旧档案（这里无）保持不动，无残留文件
    assert not (tmp_path / "enterprise-1" / "user-2" / "preferences.md").exists()


def test_api_put_empty_clears_profile(api_env):
    c = _client()
    assert c.put("/v1/user-preferences", json={"content": "## 角色\n旧档案"}).status_code == 200
    assert c.put("/v1/user-preferences", json={"content": ""}).status_code == 200
    body = c.get("/v1/user-preferences").json()
    assert body["content"] == ""


def test_api_cross_user_isolation(api_env):
    store, current = api_env
    c = _client()
    assert c.put("/v1/user-preferences", json={"content": "user-2 的档案"}).status_code == 200

    current["ctx"] = _api_ctx(uid=3)  # 同企业另一用户
    assert c.get("/v1/user-preferences").json()["content"] == ""
    assert c.put("/v1/user-preferences", json={"content": "user-3 的档案"}).status_code == 200

    current["ctx"] = _api_ctx(uid=2)
    assert "user-2" in c.get("/v1/user-preferences").json()["content"]
