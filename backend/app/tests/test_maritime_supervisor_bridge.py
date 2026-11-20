"""bridge 回写主控实证测试：真 create_agent + 真 Redis AsyncRedisSaver。

不是 mock——直接验证 as_node=模型节点 的写入语义（本仓库最关键的
 LangGraph aupdate_state 用法，写错节点名会抛 InvalidUpdateError
或留 pending 分支污染下一轮 nonstream_chat）：
- 写入后 aget_state: next==() 干净态 + [海防研判] 问答对入 thread
- 随后真 ainvoke 可正常续跑（写入不炸图）
Redis 不可达 / saver 构造失败 → 整组 skip（get_redis_checkpointer 返 None）。
LLM 用 FakeMessagesListChatModel（不真调模型）。
"""
from __future__ import annotations

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.checkpointer import get_redis_checkpointer
from app.agent.subagent.maritime import bridge as bridge_mod
from app.agent.subagent.maritime.bridge import writeback_to_supervisor

pytestmark = pytest.mark.no_db_reset

_TEST_THREAD = "bridge-writeback-test"

_CARD = {
    "situationId": "17",
    "headline": "T-17 越核心禁区，威胁升至高危",
    "createTime": "2026-11-20 10:00:00",
    "synthesis": {"globalThreatLevel": "severe", "globalLevelLabel": "严重",
                  "aiAssess": "全域指数抬升", "mainAttackText": "东侧不明快艇高速抵近",
                  "priorityOrder": ["T-17", "T-09"]},
    "targets": [
        {"uuid": "T-17", "type": "boat", "typeLabel": "船", "domain": "surface",
         "iff": "hostile", "intentLabel": "攻击突防", "intentConfidence": 0.86,
         "threatIndex": 0.82, "threatLevel": "severe", "threatLevelLabel": "严重",
         "status": "ok"},
        {"uuid": "T-09", "type": "boat", "typeLabel": "船", "domain": "surface",
         "iff": "friendly", "intentLabel": "例行巡逻", "intentConfidence": 0.90,
         "threatIndex": 0.20, "threatLevel": "low", "threatLevelLabel": "低",
         "status": "ok"},
    ],
    "degradedTargets": [],
}


@pytest.fixture()
async def supervisor_agent(monkeypatch):
    """真 agent + 真 saver（独立 namespace，不碰生产 thread）。"""
    cp = await get_redis_checkpointer(namespace="checkpoints:subagent:bridge_test")
    if cp is None:
        pytest.skip("Redis checkpointer 不可达")
    agent = create_agent(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="收到，态势已了解。")]),
        tools=[],
        checkpointer=cp,
        name="supervisor_bridge_test",
        system_prompt="测试主控",
    )
    from app.agent.tracks import activator
    monkeypatch.setattr(activator, "get_auto_agent", lambda: agent)
    monkeypatch.setattr(bridge_mod, "SUPERVISOR_THREAD_ID", _TEST_THREAD)
    await cp.adelete_thread(_TEST_THREAD)   # 前次残留清场
    yield agent
    await cp.adelete_thread(_TEST_THREAD)   # 测后清理（失败忽略）


class TestWriteback:
    async def test_writeback_clean_state_and_continuity(self, supervisor_agent):
        """写入 → 干净态（next==()）+ 问答对入 thread + ainvoke 续跑不炸。"""
        ok = await writeback_to_supervisor(_CARD, "**T-17 越核心禁区**\n分析正文")
        assert ok is True

        snap = await supervisor_agent.aget_state(
            {"configurable": {"thread_id": _TEST_THREAD}}
        )
        # 干净态：无 pending 分支，后续 nonstream_chat 不会先跑残留路由
        assert snap.next == ()
        msgs = snap.values.get("messages") or []
        assert len(msgs) == 2
        q, a = msgs
        # Human：[海防研判] 摘要（headline + 全域等级 + 目标行 + 系统标注）
        assert q.content.startswith("[海防研判 ")
        assert "T-17 越核心禁区，威胁升至高危" in q.content
        assert "全域威胁等级「严重」" in q.content
        assert "T-17（hostile）：攻击突防，威胁指数 0.82（严重）" in q.content
        assert "非值班员提问" in q.content
        # AI：智能体分析 markdown 原样入记忆
        assert a.content == "**T-17 越核心禁区**\n分析正文"

        # 续答：写入历史不炸图（2 写入 + 1 提问 + 1 回答）
        final = await supervisor_agent.ainvoke(
            {"messages": [HumanMessage(content="刚才 T-17 什么情况")]},
            {"configurable": {"thread_id": _TEST_THREAD}},
        )
        assert len(final["messages"]) == 4
        assert final["messages"][-1].content == "收到，态势已了解。"

    async def test_digest_lists_targets_with_cap(self, supervisor_agent):
        """目标摘要逐行列出且超限截断（防 N 目标撑爆主控上下文）。"""
        card = dict(_CARD)
        card["targets"] = [
            {"uuid": f"T-{i}", "iff": "unknown", "intentLabel": "正常过境",
             "threatIndex": 0.10, "threatLevelLabel": "低"}
            for i in range(10)
        ]
        ok = await writeback_to_supervisor(card, "md")
        assert ok is True
        snap = await supervisor_agent.aget_state(
            {"configurable": {"thread_id": _TEST_THREAD}}
        )
        q = snap.values["messages"][0].content
        assert "仅列前 6，余 4 略" in q

    async def test_truncates_long_analysis_md(self, supervisor_agent):
        """analysis_md 超 4000 字符截断（写入侧兜底）。"""
        long_md = "x" * 5000
        ok = await writeback_to_supervisor(_CARD, long_md)
        assert ok is True
        snap = await supervisor_agent.aget_state(
            {"configurable": {"thread_id": _TEST_THREAD}}
        )
        a = snap.values["messages"][1]
        assert len(a.content) == bridge_mod._MAX_MD_LEN


# ============ 纯内存降级路径（不依赖 Redis） ============


class TestWritebackDegradation:
    async def test_agent_not_ready_returns_false(self, monkeypatch):
        from app.agent.tracks import activator
        monkeypatch.setattr(activator, "get_auto_agent", lambda: None)
        assert await writeback_to_supervisor(_CARD, "md") is False

    async def test_update_failure_returns_false(self, monkeypatch):
        from types import SimpleNamespace

        class BoomAgent:
            def get_graph(self, xray=False):
                return SimpleNamespace(nodes={"model": 1, "tools": 1})

            async def aupdate_state(self, *a, **kw):
                raise RuntimeError("redis 挂了")

        from app.agent.tracks import activator
        monkeypatch.setattr(activator, "get_auto_agent", lambda: BoomAgent())
        assert await writeback_to_supervisor(_CARD, "md") is False  # 仅 WARN 不抛
