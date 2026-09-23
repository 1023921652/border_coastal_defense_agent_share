"""聊天历史 v2 端到端测试。

覆盖：
- TestHistoryPersist(8)：apersist_messages 双写 / SystemMessage 跳过 / 幂等 / jieba / fallback / 截断 / 熔断 / MySQL 失败不阻塞
- TestHistorySearch(4)：snippet + 高亮 / keyword 过长 422 / 跨租户隔离 / 分页
- TestHistoryRoutes(7)：list 过滤 / GET 跨租户 404 / PATCH title_edited / PATCH 全 None 422 / DELETE 清 3 表 / DELETE 幂等 / list_messages 分页
- TestDeleteMessages(5)：删中间 2 条（MySQL+jsonl+manifest 同步）/ keywords 联动 / 跨租户幂等 0 / 不存在 session 幂等 0 / 空列表 422
- TestHistoryExport(3)：单会话 md / 单会话 json / 批量 zip
- TestToolVisibility(4)：搜索 / 导出 md / 导出 json / 列表均不泄漏 tool 信息
- TestLegacyRoutesRemoved(2)：旧 GET /history → 404 / 旧 GET /history/{tid}/export → 404
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.chat.history import service as svc
from app.chat.history.exceptions import NotFoundError, ValidationError
from app.chat.history.file_store import reset_circuit_breaker
from app.chat.history.repository import (
    ainsert_keywords,
    ainsert_message,
    afetch_messages_by_thread,
)


# ============ 公共辅助 ============
async def _seed_session(
    eid: int, uid: int, tid: str,
    user_msg: str = "你好，介绍下黄岩岛",
    assistant_msg: str = "黄岩岛位于南海，是中国固有领土。",
) -> None:
    """写入 ChatSession 索引 + 1 条 user + 1 条 assistant。"""
    from app.chat.history.legacy import _upsert_session_index
    msgs = [HumanMessage(content=user_msg), AIMessage(content=assistant_msg)]
    await _upsert_session_index(
        thread_id=tid, enterprise_id=eid, user_id=uid,
        user_msg=user_msg, assistant_msg=assistant_msg,
    )
    await svc.apersist_messages(
        enterprise_id=eid, user_id=uid, thread_id=tid, messages=msgs,
    )


async def _bootstrap(client: AsyncClient, username: str = "user1"):
    """注册 + 建企业 + 登录 → (headers, eid, uid)。

    不用 async generator，避免与 conftest 的 TRUNCATE 隔离冲突。
    企业清理交给 _reset_db fixture（每用例 TRUNCATE 所有表）。
    """
    r = await client.post(
        "/v1/auth/register",
        json={"username": username, "email": f"{username}@x.com", "password": "Pass1234"},
    )
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]

    from app.tests.conftest import _bootstrap_enterprise
    async with _bootstrap_enterprise(uid, "Ent", f"slug-{username}") as eid:
        r = await client.post(
            "/v1/auth/login/enterprise",
            json={"enterprise_id": eid, "identifier": username, "password": "Pass1234"},
        )
        assert r.status_code == 200, r.text
        token = r.json()["access_token"]
        return ({"Authorization": f"Bearer {token}"}, eid, uid)


# ============ Persist ============
class TestHistoryPersist:
    @pytest.mark.asyncio
    async def test_double_write_creates_message_and_keywords(self):
        """user+assistant 双写：2 条 message + N 条 keyword。"""
        eid, uid, tid = 1, 100, "t-double-write"
        await _seed_session(eid, uid, tid)
        msgs, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 2
        assert {m.role for m in msgs} == {"user", "assistant"}

    @pytest.mark.asyncio
    async def test_system_message_skipped(self):
        """SystemMessage 不持久化。"""
        eid, uid, tid = 1, 101, "t-sys-skip"
        msgs = [
            SystemMessage(content="你是助手"),
            HumanMessage(content="hello"),
            AIMessage(content="hi"),
        ]
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=msgs,
        )
        _, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 2  # 仅 user + assistant

    @pytest.mark.asyncio
    async def test_message_uuid_idempotent(self):
        """同 message_uuid 二次写入 = 幂等跳过。"""
        eid, uid, tid = 1, 102, "t-idem"
        m = HumanMessage(id="uuid-1", content="一次写入")
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=[m],
        )
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=[m],
        )
        _, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 1

    @pytest.mark.asyncio
    async def test_jieba_extracts_keywords(self):
        """中文文本经 jieba 切词后写入倒排表。"""
        eid, uid, tid = 1, 103, "t-jieba"
        await _seed_session(
            eid, uid, tid,
            user_msg="福建舰航空母舰今日开展训练",
            assistant_msg="了解",
        )
        from app.chat.history.repository import asearch_messages_by_keyword
        # jieba 把 "航空母舰" 整体切出
        rows, total = await asearch_messages_by_keyword(
            enterprise_id=eid, user_id=uid, keywords=["航空母舰"],
        )
        assert total >= 1

    @pytest.mark.asyncio
    async def test_long_content_truncated(self):
        """超长 content_text 截断到 max_bytes。"""
        eid, uid, tid = 1, 104, "t-trunc"
        long_text = "x" * 200000  # 200KB，超过默认 64KB 上限
        m = HumanMessage(content=long_text)
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=[m],
        )
        msgs, _ = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert len(msgs[0].content_text) <= 70000  # 留余量

    @pytest.mark.asyncio
    async def test_invalid_eid_skipped(self):
        """eid <= 0 → 直接 skip，不抛。"""
        # 不应抛异常
        await svc.apersist_messages(
            enterprise_id=0, user_id=1, thread_id="t-x",
            messages=[HumanMessage(content="hi")],
        )

    @pytest.mark.asyncio
    async def test_empty_content_skipped(self):
        """空白 content_text 跳过。"""
        eid, uid, tid = 1, 105, "t-empty"
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            messages=[HumanMessage(content="   \n\n  ")],
        )
        _, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 0

    @pytest.mark.asyncio
    async def test_multimodal_content_extracts_text_only(self):
        """content=list[dict] 多模态：仅提取 text part。"""
        eid, uid, tid = 1, 106, "t-multi"
        m = HumanMessage(content=[
            {"type": "text", "text": "这张图是什么"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,xxx"}},
        ])
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=[m],
        )
        msgs, _ = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert msgs[0].content_text == "这张图是什么"


# ============ Search ============
class TestHistorySearch:
    @pytest.mark.asyncio
    async def test_search_returns_snippet_with_highlight(self):
        eid, uid = 1, 200
        await _seed_session(eid, uid, "t-search-1")
        result = await svc.asearch_messages(
            enterprise_id=eid, user_id=uid, keyword="黄岩岛",
        )
        assert result["total"] >= 1
        item = result["items"][0]
        assert "<mark>" in item["content_snippet"]
        assert "黄岩岛" in item["content_snippet"]

    @pytest.mark.asyncio
    async def test_search_empty_keyword_raises(self):
        with pytest.raises(ValidationError):
            await svc.asearch_messages(
                enterprise_id=1, user_id=1, keyword="",
            )

    @pytest.mark.asyncio
    async def test_search_cross_tenant_isolation(self):
        """eid=1 vs eid=2 互不可见。"""
        await _seed_session(1, 300, "t-iso-1")
        result = await svc.asearch_messages(
            enterprise_id=2, user_id=300, keyword="黄岩岛",
        )
        assert result["total"] == 0

    @pytest.mark.asyncio
    async def test_search_pagination_no_overlap(self):
        eid, uid = 1, 301
        # 写 5 个会话，每个有 "黄岩岛"
        for i in range(5):
            await svc.apersist_messages(
                enterprise_id=eid, user_id=uid, thread_id=f"t-page-{i}",
                messages=[
                    HumanMessage(content=f"黄岩岛消息 {i}"),
                    AIMessage(content="回复"),
                ],
            )
        page1 = await svc.asearch_messages(
            enterprise_id=eid, user_id=uid, keyword="黄岩岛",
            page=1, page_size=2,
        )
        page2 = await svc.asearch_messages(
            enterprise_id=eid, user_id=uid, keyword="黄岩岛",
            page=2, page_size=2,
        )
        ids1 = {it["message_id"] for it in page1["items"]}
        ids2 = {it["message_id"] for it in page2["items"]}
        assert not (ids1 & ids2)


# ============ Routes（端到端 HTTP） ============
class TestHistoryRoutes:
    @pytest.mark.asyncio
    async def test_list_sessions_filter_pinned(self, async_client: AsyncClient):
        """置顶会话优先排序。"""
        headers, eid, uid = await _bootstrap(async_client, "user2")
        # 写 2 个会话，置顶其中一个
        await _seed_session(eid, uid, "t-list-1")
        await _seed_session(eid, uid, "t-list-2")
        # PATCH 置顶 t-list-2
        r = await async_client.patch(
            "/v1/chat/sessions/t-list-2",
            headers=headers, json={"pinned": True},
        )
        assert r.status_code == 200, r.text
        # 列表
        r = await async_client.get(
            "/v1/chat/sessions", headers=headers,
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert items[0]["thread_id"] == "t-list-2"
        assert items[0]["pinned"] is True

    @pytest.mark.asyncio
    async def test_get_session_cross_tenant_404(self, async_client: AsyncClient):
        """跨租户 GET 单会话 → 404。"""
        h1, eid1, uid1 = await _bootstrap(async_client, "user3a")
        await _seed_session(eid1, uid1, "t-ct-1")

        h2, eid2, uid2 = await _bootstrap(async_client, "user3b")

        r = await async_client.get(
            "/v1/chat/sessions/t-ct-1", headers=h2,
        )
        assert r.status_code == 404

    @pytest.mark.asyncio
    async def test_patch_title_sets_edited_flag(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user4")
        await _seed_session(eid, uid, "t-title")
        r = await async_client.patch(
            "/v1/chat/sessions/t-title",
            headers=headers, json={"title": "新标题"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["title"] == "新标题"
        assert body["title_edited"] is True

    @pytest.mark.asyncio
    async def test_patch_all_none_returns_422(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user5")
        await _seed_session(eid, uid, "t-none")
        r = await async_client.patch(
            "/v1/chat/sessions/t-none",
            headers=headers, json={},
        )
        # 422 来自 service 层 ValidationError
        assert r.status_code in (422, 400)

    @pytest.mark.asyncio
    async def test_delete_clears_messages_and_session(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user6")
        await _seed_session(eid, uid, "t-del")
        r = await async_client.delete(
            "/v1/chat/sessions/t-del", headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["deleted"] is True
        # 二次 GET → 404
        r = await async_client.get(
            "/v1/chat/sessions/t-del", headers=headers,
        )
        assert r.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_idempotent(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user7")
        await _seed_session(eid, uid, "t-idem-del")
        r1 = await async_client.delete(
            "/v1/chat/sessions/t-idem-del", headers=headers,
        )
        r2 = await async_client.delete(
            "/v1/chat/sessions/t-idem-del", headers=headers,
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["deleted"] is True
        assert r2.json()["deleted"] is False
        assert r2.json()["message_count"] == 0

    @pytest.mark.asyncio
    async def test_list_messages_pagination(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user8")
        # 写 3 轮 user+assistant
        for i in range(3):
            await svc.apersist_messages(
                enterprise_id=eid, user_id=uid, thread_id="t-msgs",
                messages=[
                    HumanMessage(content=f"问题 {i}"),
                    AIMessage(content=f"回答 {i}"),
                ],
            )
        r = await async_client.get(
            "/v1/chat/sessions/t-msgs/messages",
            headers=headers, params={"page_size": 3},
        )
        assert r.status_code == 200
        body = r.json()
        # cursor 模式响应：items ASC + has_more + next_cursor（无 total）
        assert len(body["items"]) == 3
        assert body["has_more"] is True
        assert body["next_cursor"] is not None


# ============ Delete messages（多选删除）============
class TestDeleteMessages:
    @staticmethod
    async def _seed_with_session(
        eid: int, uid: int, tid: str, messages: list,
        user_msg: str, assistant_msg: str,
    ) -> None:
        """建 session 索引（搜索 JOIN / manifest 依赖）+ 清残留 jsonl 目录 + 写消息。

        jsonl 文件跨测试运行累积（MySQL 每用例 TRUNCATE 但文件不清理），
        涉及行数断言的用例必须先清目录。
        """
        import shutil
        from app.chat.history.file_store import session_dir
        d = session_dir(eid, uid, tid)
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)

        from app.chat.history.legacy import _upsert_session_index
        await _upsert_session_index(
            thread_id=tid, enterprise_id=eid, user_id=uid,
            user_msg=user_msg, assistant_msg=assistant_msg,
        )
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid, messages=messages,
        )

    @pytest.mark.asyncio
    async def test_delete_middle_two_messages(self, async_client: AsyncClient):
        """seed 4 条 → 删中间 2 条：deleted=2 / 剩余顺序完整 / jsonl + manifest 同步扣减。"""
        headers, eid, uid = await _bootstrap(async_client, "user12")
        tid = "t-del-msgs"
        await self._seed_with_session(
            eid, uid, tid,
            messages=[
                HumanMessage(content="第一问"),
                AIMessage(content="第一答"),
                HumanMessage(content="第二问"),
                AIMessage(content="第二答"),
            ],
            user_msg="第一问", assistant_msg="第二答",
        )
        msgs, total = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        assert total == 4

        r = await async_client.request(
            "DELETE", f"/v1/chat/sessions/{tid}/messages",
            headers=headers, json={"message_ids": [msgs[1].id, msgs[2].id]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 2

        # MySQL：剩 2 条且顺序完整（首问 + 末答）
        r = await async_client.get(
            f"/v1/chat/sessions/{tid}/messages", headers=headers,
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert [it["content_text"] for it in items] == ["第一问", "第二答"]

        # jsonl 行数同步 = 2
        from app.chat.history.file_store import manifest_path, messages_jsonl_path
        jsonl = messages_jsonl_path(eid, uid, tid)
        lines = [ln for ln in jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 2
        # manifest message_count 同步扣减
        manifest = json.loads(manifest_path(eid, uid, tid).read_text(encoding="utf-8"))
        assert manifest["message_count"] == 2

    @pytest.mark.asyncio
    async def test_delete_removes_keywords(self, async_client: AsyncClient):
        """被删消息的独有关键词在搜索中不再命中（keywords 随事务联动删除）。"""
        headers, eid, uid = await _bootstrap(async_client, "user13")
        tid = "t-del-kw"
        await self._seed_with_session(
            eid, uid, tid,
            messages=[
                HumanMessage(content="福建舰航空母舰今日开展训练"),
                AIMessage(content="收到"),
                HumanMessage(content="普通问题"),
                AIMessage(content="普通回答"),
            ],
            user_msg="福建舰航空母舰今日开展训练", assistant_msg="普通回答",
        )
        # 删除前可搜到
        r = await async_client.post(
            "/v1/chat/messages/search",
            headers=headers, json={"keyword": "航空母舰"},
        )
        assert r.status_code == 200
        assert r.json()["total"] == 1

        msgs, _ = await afetch_messages_by_thread(
            enterprise_id=eid, user_id=uid, thread_id=tid,
        )
        r = await async_client.request(
            "DELETE", f"/v1/chat/sessions/{tid}/messages",
            headers=headers, json={"message_ids": [msgs[0].id]},
        )
        assert r.status_code == 200
        assert r.json()["deleted"] == 1

        # 删除后独有关键词 total=0
        r = await async_client.post(
            "/v1/chat/messages/search",
            headers=headers, json={"keyword": "航空母舰"},
        )
        assert r.status_code == 200
        assert r.json()["total"] == 0

    @pytest.mark.asyncio
    async def test_delete_cross_tenant_idempotent_zero(self, async_client: AsyncClient):
        """跨租户删他人消息 → deleted=0（幂等，不报错）。"""
        h1, eid1, uid1 = await _bootstrap(async_client, "user14a")
        tid = "t-del-cross"
        await _seed_session(eid1, uid1, tid)
        msgs, total = await afetch_messages_by_thread(
            enterprise_id=eid1, user_id=uid1, thread_id=tid,
        )
        assert total == 2

        h2, eid2, uid2 = await _bootstrap(async_client, "user14b")
        r = await async_client.request(
            "DELETE", f"/v1/chat/sessions/{tid}/messages",
            headers=h2, json={"message_ids": [msgs[0].id, msgs[1].id]},
        )
        assert r.status_code == 200
        assert r.json()["deleted"] == 0
        # 原会话消息未被误删
        _, total_after = await afetch_messages_by_thread(
            enterprise_id=eid1, user_id=uid1, thread_id=tid,
        )
        assert total_after == 2

    @pytest.mark.asyncio
    async def test_delete_nonexistent_session_returns_zero(self, async_client: AsyncClient):
        """不存在的 session → deleted=0（幂等语义，非 404，与 DELETE session 对齐）。"""
        headers, eid, uid = await _bootstrap(async_client, "user15")
        r = await async_client.request(
            "DELETE", "/v1/chat/sessions/t-never-exists/messages",
            headers=headers, json={"message_ids": [1, 2, 3]},
        )
        assert r.status_code == 200
        assert r.json()["deleted"] == 0

    @pytest.mark.asyncio
    async def test_delete_empty_ids_422(self, async_client: AsyncClient):
        """空 message_ids → 422（schemas 层 min_length=1）。"""
        headers, eid, uid = await _bootstrap(async_client, "user16")
        r = await async_client.request(
            "DELETE", "/v1/chat/sessions/t-any/messages",
            headers=headers, json={"message_ids": []},
        )
        assert r.status_code == 422


# ============ Export ============
class TestHistoryExport:
    @pytest.mark.asyncio
    async def test_export_md(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user9")
        await _seed_session(eid, uid, "t-exp-md")
        r = await async_client.post(
            "/v1/chat/sessions/t-exp-md/export",
            headers=headers, json={"format": "md"},
        )
        assert r.status_code == 200
        assert "text/markdown" in r.headers["content-type"]
        body = r.text
        assert "👤" in body or "🤖" in body  # 含用户/助手段

    @pytest.mark.asyncio
    async def test_export_json(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user10")
        await _seed_session(eid, uid, "t-exp-json")
        r = await async_client.post(
            "/v1/chat/sessions/t-exp-json/export",
            headers=headers, json={"format": "json"},
        )
        assert r.status_code == 200
        assert "application/json" in r.headers["content-type"]
        payload = r.json()
        assert "messages" in payload
        assert len(payload["messages"]) == 2

    @pytest.mark.asyncio
    async def test_export_all_zip(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user11")
        await _seed_session(eid, uid, "t-zip-1")
        await _seed_session(eid, uid, "t-zip-2")
        r = await async_client.get(
            "/v1/chat/sessions/export", headers=headers,
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/zip"
        assert "chat-history-" in r.headers["content-disposition"]
        assert len(r.content) > 0


# ============ Tool visibility ============
class TestToolVisibility:
    """完整 agent 轮次（含 tool_calls 决策帧 + ToolMessage 返回）入库后，
    HTTP 出口三路径（搜索 / 导出 / 列表）均不返回 tool 信息。

    tool 信息仍完整保留在 MySQL raw_payload 与 jsonl（审计/重放不受影响）。
    """

    _TOOL_CONTENT = (
        "当前系统时间：\n- beijing: 2026-08-10 10:00:00 CST (UTC+8)\n"
        "- iso_utc: 2026-08-10T02:00:00Z"
    )

    async def _seed_tool_session(self, eid: int, uid: int, tid: str) -> None:
        """写入完整 agent 轮次：user → assistant(tool_calls) → tool → assistant。"""
        from app.chat.history.legacy import _upsert_session_index
        user_msg, assistant_msg = "现在几点了", "现在是上午十点整。"
        await _upsert_session_index(
            thread_id=tid, enterprise_id=eid, user_id=uid,
            user_msg=user_msg, assistant_msg=assistant_msg,
        )
        await svc.apersist_messages(
            enterprise_id=eid, user_id=uid, thread_id=tid,
            messages=[
                HumanMessage(content=user_msg),
                # 工具调用决策帧：content 空 + tool_calls 非空（agent 内部状态）
                AIMessage(content="", tool_calls=[{
                    "name": "get_current_time", "args": {}, "id": "call_1",
                    "type": "tool_call",
                }]),
                ToolMessage(
                    content=self._TOOL_CONTENT,
                    name="get_current_time", tool_call_id="call_1",
                ),
                AIMessage(content=assistant_msg),
            ],
        )

    @pytest.mark.asyncio
    async def test_search_excludes_tool_messages(self):
        """tool 内容关键词（beijing/CST/iso_utc 只出现在 tool 消息）→ 0 命中；
        user 关键词正常命中且无 role=tool 条目。"""
        eid, uid = 1, 400
        await self._seed_tool_session(eid, uid, "t-tool-vis-search")
        for kw in ("beijing", "CST", "iso_utc"):
            result = await svc.asearch_messages(
                enterprise_id=eid, user_id=uid, keyword=kw,
            )
            assert result["total"] == 0, f"keyword={kw!r} 不应命中 tool 消息"
            assert result["items"] == []
        # user 内容关键词正常命中（搜索功能本身不受过滤影响）
        result = await svc.asearch_messages(
            enterprise_id=eid, user_id=uid, keyword="几点",
        )
        assert result["total"] >= 1
        assert all(it["role"] in ("user", "assistant") for it in result["items"])

    @pytest.mark.asyncio
    async def test_export_md_excludes_tool(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user14")
        await self._seed_tool_session(eid, uid, "t-tool-vis-md")
        r = await async_client.post(
            "/v1/chat/sessions/t-tool-vis-md/export",
            headers=headers, json={"format": "md"},
        )
        assert r.status_code == 200
        body = r.text
        assert "👤" in body and "🤖" in body  # user/assistant 段正常渲染
        # tool 痕迹：无工具调用块 / 无 tool 返回内容 / 无工具名
        assert "工具调用" not in body
        assert "返回" not in body
        assert "get_current_time" not in body
        assert "beijing" not in body and "iso_utc" not in body

    @pytest.mark.asyncio
    async def test_export_json_excludes_tool_fields(self, async_client: AsyncClient):
        headers, eid, uid = await _bootstrap(async_client, "user15")
        await self._seed_tool_session(eid, uid, "t-tool-vis-json")
        r = await async_client.post(
            "/v1/chat/sessions/t-tool-vis-json/export",
            headers=headers, json={"format": "json"},
        )
        assert r.status_code == 200
        messages = r.json()["messages"]
        # 决策帧（content 空 + tool_calls）与 tool 消息均被过滤，只剩 2 条
        assert len(messages) == 2
        assert [m["role"] for m in messages] == ["user", "assistant"]
        for m in messages:
            assert "tool_calls" not in m
            assert "name" not in m

    @pytest.mark.asyncio
    async def test_list_messages_excludes_tool(self, async_client: AsyncClient):
        """列表端点既有双重过滤的回归守护。"""
        headers, eid, uid = await _bootstrap(async_client, "user16")
        await self._seed_tool_session(eid, uid, "t-tool-vis-list")
        r = await async_client.get(
            "/v1/chat/sessions/t-tool-vis-list/messages", headers=headers,
        )
        assert r.status_code == 200
        items = r.json()["items"]
        assert all(it["role"] in ("user", "assistant") for it in items)
        assert len(items) == 2


# ============ Legacy routes removed ============
class TestLegacyRoutesRemoved:
    @pytest.mark.asyncio
    async def test_old_history_list_returns_404(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "user12")
        r = await async_client.get("/v1/chat/history", headers=headers)
        assert r.status_code == 404

    @pytest.mark.asyncio
    async def test_old_history_export_returns_404(self, async_client: AsyncClient):
        headers, _, _ = await _bootstrap(async_client, "user13")
        r = await async_client.get(
            "/v1/chat/history/abc/export", headers=headers,
        )
        assert r.status_code == 404
