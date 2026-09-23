"""chat history 业务编排（apersist / asearch / aexport / aupdate / adelete）。

核心原则：
- 永不阻塞主聊天路径（apersist_messages 内部 try/except 兜底）
- 异常分级：MySQL 失败 → WARN；文件失败 → 熔断器；jieba 失败 → fallback
- 跨租户访问 = NotFoundError / 空（与 defense repository 隔离策略一致）
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from datetime import datetime
from typing import Any, Optional

from app.chat.history import file_store
from app.core.config import settings as _settings
from app.chat.history.exceptions import (
    CircuitOpenError,
    HistoryError,
    NotFoundError,
    PersistenceError,
    ValidationError,
)
from app.chat.history.repository import (
    adelete_messages as adelete_messages_repo,
    adelete_session_message_data,
    afetch_all_session_message_data,
    afetch_messages_by_thread,
    afetch_session,
    ainsert_keywords,
    ainsert_message,
    alist_sessions,
    arecalc_session_stats,
    asearch_messages_by_keyword,
)
from app.chat.history.models import ChatMessage
from app.chat.history.tokenizer import tokenize
from app.chat.models import ChatSession

logger = logging.getLogger(__name__)


# ============ 公共工具 ============
def _content_to_text(content: Any) -> str:
    """langchain message.content → 纯文本。

    content 可能是 str（普通消息）或 list[dict]（多模态：text/image_url）。
    image_url part 不计入文本，跳过（用 _extract_image_asset_ids 单独抽）。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text", ""))
        return "".join(parts)
    return str(content) if content else ""


# asset:// 协议前缀：发图时前端先上传，再以 asset://<id> 形式嵌入 image_url
# _deferred_persist 解析 raw_payload 时按此前缀抽 asset_id 列表，绑定到 chat_assets
_ASSET_URL_PREFIX = "asset://"


def _extract_image_asset_ids(content: Any) -> list[str]:
    """langchain message.content → 图片资产 id 列表（仅 asset:// 协议；data: 内联 base64 不抽）。

    多模态消息 content 形如：
        [
          {"type": "text", "text": "..."},
          {"type": "image_url", "image_url": {"url": "asset://abc123"}},
          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}
        ]
    本函数仅返回 asset:// 协议的 id 列表，data: 内联 base64 由历史包袱保留在 raw_payload 中
    （未来完全迁移到 asset:// 协议后可彻底去除）。

    用途：apersist_messages 落库后绑定 chat_assets.message_uuid；MessageItem schema 暴露
    image_asset_ids 给前端。
    """
    if not isinstance(content, list):
        return []
    out: list[str] = []
    for p in content:
        if not isinstance(p, dict) or p.get("type") != "image_url":
            continue
        url = (p.get("image_url") or {}).get("url") or ""
        if isinstance(url, str) and url.startswith(_ASSET_URL_PREFIX):
            asset_id = url[len(_ASSET_URL_PREFIX):].strip()
            if asset_id and asset_id not in out:
                out.append(asset_id)
    return out


def _role_of(message: Any) -> str | None:
    """langchain BaseMessage → 'user'/'assistant'/'tool'，SystemMessage → None。"""
    cls = type(message).__name__
    return {
        "HumanMessage": "user",
        "AIMessage": "assistant",
        "ToolMessage": "tool",
    }.get(cls)


def _truncate(text: str, max_bytes: int) -> str:
    """UTF-8 字节级截断（防超长 content_text 撑爆 MySQL TEXT）。"""
    if not text:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


# ============ apersist_messages：主路径写入 ============
async def apersist_messages(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    messages: list[Any],
) -> None:
    """stream/nonstream chat 完成后调用：双写 MySQL + 文件。

    永不抛异常（caller 可不再加 try/except；但加 suppress 兜底更安全）。
    """
    if enterprise_id <= 0 or user_id <= 0 or not thread_id:
        logger.debug(
            "apersist_messages skip: invalid eid/uid/tid (%s/%s/%s)",
            enterprise_id, user_id, thread_id,
        )
        return

    text_max = _settings.chat_history_message_text_max_bytes

    for m in messages:
        role = _role_of(m)
        # SystemMessage（role=None）跳过（无业务文本价值，不进 MySQL/文件）
        # ToolMessage（role='tool'）保留入库（审计/重放需要）；前端展示由
        # list_messages 过滤层排除（仅返 user + tool_calls 为空的 assistant）
        if role is None:
            continue
        try:
            content_text = _truncate(_content_to_text(getattr(m, "content", "")), text_max)
            # 抽取 asset:// 协议引用的资产 id（用于后续绑定 chat_assets.message_uuid）
            image_asset_ids = _extract_image_asset_ids(getattr(m, "content", None))
            # 跳过空白消息：但纯图消息（content_text="" + 有 image_asset_ids）必须保留
            # 否则图片消息会被沉默丢弃。AIMessage tool_calls 场景 content="" 通常无 image_asset_ids → 跳过
            # if not content_text.strip() and not image_asset_ids:
            #     continue
            message_uuid = str(getattr(m, "id", "") or "")
            if not message_uuid:
                # fallback：uuid4 随机（旧实现 sha1(thread|role|content[:200]) 在
                # 图片消息 / 空 content_text 场景会碰撞——同 thread 多图同 uuid
                # → ainsert_message 幂等命中跳过 → 后续图片消息沉默丢失。
                # 改 uuid4 后单次 apersist 调用安全（_deferred_persist 单次触发，
                # 不会重复入库）；唯一性退化为概率性（uuid4 碰撞 ≈ 0）。
                import uuid as _uuid
                message_uuid = _uuid.uuid4().hex
            if image_asset_ids:
                logger.debug(
                    "apersist msg has image assets tid=%s uuid=%s assets=%s",
                    thread_id, message_uuid, image_asset_ids,
                )

            # ----- 1. MySQL chat_messages（幂等）-----
            try:
                msg_id = await ainsert_message(
                    enterprise_id=enterprise_id,
                    user_id=user_id,
                    thread_id=thread_id,
                    message_uuid=message_uuid,
                    role=role,
                    content_text=content_text,
                    raw_payload=_message_to_raw(m),
                )
                from app.chat.history.metrics import inc_persist
                inc_persist("ok" if msg_id else "dup", "mysql")
            except Exception as e:
                logger.warning(
                    "apersist insert_message failed (non-blocking) tid=%s uuid=%s: %s",
                    thread_id, message_uuid, e,
                )
                from app.chat.history.metrics import inc_persist
                inc_persist("fail", "mysql")
                msg_id = None

            # msg_id is None 表示幂等命中（已存在该条消息）或失败；不再写 keywords / 文件
            if msg_id is None:
                continue

            # ----- 2. jieba 分词 → 倒排表 -----
            # 带 tool_calls 的 assistant 中间消息：content_text 是工具调用原因说明
            # （thinking 流式引入，非最终回复），分词进倒排表会让历史搜索命中思考
            # 过程——跳过倒排（与 _frontend_visible 展示过滤同规则；MySQL/文件仍写，
            # 审计与重放不受影响）
            if not (role == "assistant" and getattr(m, "tool_calls", None)):
                try:
                    keywords = tokenize(content_text)
                    if keywords:
                        await ainsert_keywords(
                            enterprise_id=enterprise_id,
                            message_id=msg_id,
                            keywords=keywords,
                        )
                except Exception as e:
                    logger.warning(
                        "apersist insert_keywords failed (non-blocking) tid=%s mid=%s: %s",
                        thread_id, msg_id, e,
                    )

            # ----- 3. 文件 .jsonl + manifest -----
            try:
                await file_store.aappend_message_jsonl(
                    enterprise_id, user_id, thread_id,
                    message={
                        "id": msg_id,
                        "message_uuid": message_uuid,
                        "role": role,
                        "content_text": content_text,
                        "created_at": datetime.now().replace(tzinfo=None),
                    },
                )
                # manifest 仅写最小元数据（与 ChatSession 同步由 _upsert_session_index 负责）
                await file_store.awrite_manifest(
                    enterprise_id, user_id, thread_id,
                    manifest={
                        "thread_id": thread_id,
                        "enterprise_id": enterprise_id,
                        "user_id": user_id,
                        "updated_at": datetime.now().replace(tzinfo=None).isoformat(),
                    },
                )
            except CircuitOpenError as e:
                logger.info(
                    "apersist file skipped (circuit open) tid=%s: %s",
                    thread_id, e,
                )
            except Exception as e:
                logger.warning(
                    "apersist file write failed (non-blocking) tid=%s: %s",
                    thread_id, e,
                )

        except Exception as e:
            # 外层兜底：单条消息处理失败绝不阻塞其它消息
            logger.exception(
                "apersist_messages per-message error (non-blocking) tid=%s: %s",
                thread_id, e,
            )


def _message_to_raw(message: Any) -> dict[str, Any]:
    """langchain BaseMessage → JSON-friendly dict（raw_payload）。

    content: str | list 透传；tool_calls 转可序列化形式。
    """
    return {
        "role": _role_of(message) or type(message).__name__,
        "content": getattr(message, "content", None),
        "tool_calls": getattr(message, "tool_calls", None) or [],
        # HumanMessage 的name为None
        "name": getattr(message, "name", None),
    }


# ============ asearch_messages：跨会话全文搜索 ============
_SNIPPET_RADIUS = 50                                   # snippet 前后 50 字
_MARK_PATTERN_TMPL = re.compile                        # 类型别名


def _highlight(content: str, keywords: list[str], radius: int = _SNIPPET_RADIUS) -> str:
    """生成 snippet：定位首个 keyword 出现位置，前后各 radius 字 + <mark> 高亮。"""
    if not content:
        return ""
    if not keywords:
        return content[: radius * 2]

    # 找最早出现的 keyword
    earliest_idx = -1
    matched_kw: Optional[str] = None
    for kw in keywords:
        idx = content.find(kw)
        if idx >= 0 and (earliest_idx == -1 or idx < earliest_idx):
            earliest_idx = idx
            matched_kw = kw
    if earliest_idx < 0 or matched_kw is None:
        # 找不到原词，按字面返回前 2*radius 字
        return content[: radius * 2]

    start = max(0, earliest_idx - radius)
    end = min(len(content), earliest_idx + len(matched_kw) + radius)
    snippet = content[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(content):
        snippet = snippet + "…"

    # <mark> 高亮：所有 keyword（保序去重）
    for kw in sorted(set(keywords), key=len, reverse=True):
        snippet = snippet.replace(kw, f"<mark>{kw}</mark>")
    return snippet


async def asearch_messages(
    *,
    enterprise_id: int,
    user_id: int,
    keyword: str,
    thread_id: Optional[str] = None,
    page: int = 1,
    page_size: Optional[int] = None,
) -> dict[str, Any]:
    """跨会话全文检索 → {total, page, page_size, items}。"""
    if not keyword or not keyword.strip():
        raise ValidationError("keyword must be non-empty")
    page_size = page_size or _settings.chat_history_search_default_page_size
    page = max(1, page)
    page_size = max(1, min(100, page_size))

    keywords = tokenize(keyword)
    if not keywords:
        # 用户输入全部被过滤（纯停用词 / 标点），直接返空
        return {"total": 0, "page": page, "page_size": page_size, "items": []}

    import time as _time
    from app.chat.history.metrics import observe_search_duration
    t0 = _time.perf_counter()
    try:
        rows, total = await asearch_messages_by_keyword(
            enterprise_id=enterprise_id,
            user_id=user_id,
            keywords=keywords,
            thread_id=thread_id,
            page=page,
            page_size=page_size,
        )
    finally:
        observe_search_duration(_time.perf_counter() - t0)

    items = [
        {
            "thread_id": r["thread_id"],
            "thread_title": r["thread_title"],
            "message_id": r["message_id"],
            "role": r["role"],
            "content_snippet": _highlight(r["content_text"] or "", keywords),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return {"total": total, "page": page, "page_size": page_size, "items": items}


# ============ alist_messages_cursor：Phase 3 懒加载 ============
import base64
import json as _json


def _encode_cursor(ts: datetime, msg_id: int) -> str:
    """cursor 编码：base64url(json({ts: iso, id}))，前端不透明。

    前端拉下一页时透传回服务端；服务端解码得到 (ts, id)。
    """
    payload = _json.dumps({"ts": ts.isoformat(), "id": msg_id}, ensure_ascii=False)
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, int] | None:
    """解码 cursor；非法格式返 None（caller 当作首次拉处理）。"""
    try:
        # 补齐 base64 padding
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        obj = _json.loads(raw)
        ts = datetime.fromisoformat(obj["ts"])
        return ts, int(obj["id"])
    except Exception:
        return None


def _frontend_visible(m: ChatMessage) -> bool:
    """前端展示过滤谓词：tool role 与带 tool_calls 的 assistant（agent 内部
    工具调用决策帧，无用户可见文本）不返回给前端。列表 / 搜索 / 导出共用语义。
    """
    if m.role == "tool":
        return False
    if m.role == "assistant":
        raw = m.raw_payload if isinstance(m.raw_payload, dict) else None
        if raw and raw.get("tool_calls"):
            return False
    return True


async def alist_messages_cursor(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    cursor: Optional[str] = None,
    page_size: int = 30,
) -> dict[str, Any]:
    """cursor 分页拉消息（DESC 拉一页 → reverse → ASC 返回）。

    返回 {items: [MessageItem dict], has_more, next_cursor}。
    每个 item 含 image_asset_ids / image_thumbs（前端懒加载缩略图用）。
    """
    page_size = max(1, min(100, page_size))
    before: Optional[datetime] = None
    before_id: Optional[int] = None
    if cursor:
        decoded = _decode_cursor(cursor)
        if decoded is not None:
            before, before_id = decoded

    from app.chat.history.repository import alist_messages_cursor as _repo_cursor
    rows, has_more = await _repo_cursor(
        enterprise_id=enterprise_id,
        user_id=user_id,
        thread_id=thread_id,
        before=before,
        before_id=before_id,
        limit=page_size,
    )

    # 反向排为 ASC（前端时间正序展示）
    rows.reverse()

    # 解析 raw_payload 拿 asset_ids；批量查 thumbs；过滤前端不展示的消息
    items: list[dict[str, Any]] = []
    all_asset_ids: set[str] = set()
    for m in rows:
        # 前端展示过滤：assistant.tool_calls 非空的（agent 工具调用决策，无文本
        # 给用户）跳过；tool role 已在 repository SQL WHERE 排除
        if not _frontend_visible(m):
            continue
        asset_ids = _extract_image_asset_ids_from_raw(m.raw_payload)
        items.append({
            "id": m.id,
            "message_uuid": m.message_uuid,
            "role": m.role,
            "content_text": m.content_text,
            "created_at": m.created_at,
            "image_asset_ids": asset_ids,
            "image_thumbs": {},                # 下面批量填
        })
        all_asset_ids.update(asset_ids)

    # 批量查 thumbs（避免 N+1）
    if all_asset_ids:
        thumb_map = await _abatch_get_thumb_urls(
            enterprise_id=enterprise_id,
            thread_id=thread_id,
            asset_ids=list(all_asset_ids),
        )
        for it in items:
            for aid in it["image_asset_ids"]:
                if aid in thumb_map:
                    it["image_thumbs"][aid] = thumb_map[aid]

    next_cursor = None
    if has_more and rows:
        # cursor 起点用过滤后 items 的最早一条（避免下一页 SQL 从被过滤的消息
        # 切分，导致已展示消息重复）；items 为空时退到 rows[0]（保下页不漏）
        if items:
            next_cursor = _encode_cursor(
                items[0]["created_at"], items[0]["id"],
            )
        else:
            next_cursor = _encode_cursor(rows[0].created_at, rows[0].id)

    return {"items": items, "has_more": has_more, "next_cursor": next_cursor}


def _extract_image_asset_ids_from_raw(raw_payload: Any) -> list[str]:
    """从 raw_payload（langchain message dict）解析 image_url 中的 asset://<id>。

    raw_payload 结构：{"content": [{"type": "image_url", "image_url": {"url": "asset://abc"}}, ...]}
    """
    if not isinstance(raw_payload, dict):
        return []
    content = raw_payload.get("content")
    if not isinstance(content, list):
        return []
    out: list[str] = []
    for p in content:
        if not isinstance(p, dict) or p.get("type") != "image_url":
            continue
        url = (p.get("image_url") or {}).get("url") or ""
        if isinstance(url, str) and url.startswith(_ASSET_URL_PREFIX):
            aid = url[len(_ASSET_URL_PREFIX):].strip()
            if aid and aid not in out:
                out.append(aid)
    return out


async def _abatch_get_thumb_urls(
    *, enterprise_id: int, thread_id: str, asset_ids: list[str],
) -> dict[str, str]:
    """批量查 asset → thumb_small_id，返 {asset_id: thumb_url}。

    单条 GET /assets/{thumb_id} 由前端调；本函数只返 URL 路径。
    """
    if not asset_ids:
        return {}
    try:
        from sqlalchemy import select
        from app.chat.history.models import ChatAsset
        from app.db.mysql.session import async_session_factory
        async with async_session_factory() as s:
            stmt = select(ChatAsset.id, ChatAsset.thumb_small).where(
                ChatAsset.enterprise_id == enterprise_id,
                ChatAsset.id.in_(asset_ids),
            )
            rows = (await s.execute(stmt)).all()
            return {
                r[0]: f"/v1/chat/sessions/{thread_id}/assets/{r[1]}"
                for r in rows if r[1]
            }
    except Exception as e:
        logger.warning("batch get thumbs failed: %s", e)
        return {}


# ============ aimport_session：Phase 7 迁移端点 ============
async def aimport_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: Optional[str],
    title: Optional[str],
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    """一次性导入（前端 localStorage → 后端）。

    每条消息：
    - 生成 message_uuid (uuid4)
    - 插入 chat_messages（content_text 截断）
    - 插入 keywords（jieba 分词）
    - 写 messages.jsonl（如启用）

    返 {thread_id, imported, failed, errors}。errors 最多 20 条。
    """
    import uuid as _uuid
    from datetime import datetime as _dt

    # 1. thread_id 缺省 → 用 user_id 拼接（兼容旧 SPA 单会话语义）
    if not thread_id:
        thread_id = f"user_id={user_id}"

    # 2. 写 session_index（title 优先用传入；否则用首条消息截断）
    head_title = title or (messages[0]["content"][:48] if messages else "Imported")
    try:
        from app.chat.history.legacy import _upsert_session_index
        await _upsert_session_index(
            thread_id=thread_id,
            enterprise_id=enterprise_id,
            user_id=user_id,
            user_msg=messages[0]["content"] if messages else "",
            assistant_msg=messages[1]["content"] if len(messages) > 1 else "",
        )
        # 显式 title 设置走 aupdate_session（_upsert_session_index 仅用首条 user_msg 自动生成）
        if title:
            try:
                from app.chat.history.repository import aupdate_session
                await aupdate_session(
                    enterprise_id=enterprise_id,
                    user_id=user_id,
                    thread_id=thread_id,
                    fields={"title": title, "title_edited": True},
                )
            except Exception as e:
                logger.warning("import: set title failed: %s", e)
    except Exception as e:
        logger.warning("import: upsert session_index failed: %s", e)

    text_max = _settings.chat_history_message_text_max_bytes
    imported = 0
    failed = 0
    errors: list[str] = []

    for idx, m in enumerate(messages):
        try:
            role = m.get("role", "user")
            if role not in ("user", "assistant"):
                role = "user"
            content = str(m.get("content", ""))[:text_max]
            ts = m.get("ts")
            created_at = (
                _dt.fromtimestamp(ts / 1000) if isinstance(ts, (int, float)) and ts > 0
                else None
            )

            message_uuid = _uuid.uuid4().hex

            # 插 chat_messages
            mid = await ainsert_message(
                enterprise_id=enterprise_id,
                user_id=user_id,
                thread_id=thread_id,
                message_uuid=message_uuid,
                role=role,
                content_text=content,
                created_at=created_at,
            )
            if mid is None:
                # 极小概率：uuid 冲突；跳过
                failed += 1
                if len(errors) < 20:
                    errors.append(f"msg[{idx}] dup uuid")
                continue

            # 插 keywords
            try:
                kws = tokenize(content)
                if kws:
                    await ainsert_keywords(
                        enterprise_id=enterprise_id,
                        message_id=mid,
                        keywords=kws,
                    )
            except Exception as e:
                logger.debug("import: keywords msg[%d] failed: %s", idx, e)

            # 写 jsonl（如启用）
            if _settings.chat_history_file_enabled:
                try:
                    raw = {
                        "role": role,
                        "content": content,
                        "id": message_uuid,
                        "ts": ts,
                    }
                    await file_store.aappend_message_jsonl(
                        enterprise_id, user_id, thread_id, raw,
                    )
                except Exception as e:
                    logger.debug("import: jsonl msg[%d] failed: %s", idx, e)

            imported += 1
        except Exception as e:
            failed += 1
            if len(errors) < 20:
                errors.append(f"msg[{idx}]: {type(e).__name__}: {str(e)[:80]}")
            continue

    return {
        "thread_id": thread_id,
        "imported": imported,
        "failed": failed,
        "errors": errors,
    }


# ============ aexport_session：单会话导出 ============
async def aexport_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    format: str,
) -> tuple[str, bytes | str]:
    """单会话导出（md/json），从 MySQL 读不依赖 Redis checkpoint。

    跨租户 → NotFoundError。
    """
    if format not in ("md", "json"):
        raise ValidationError(f"format must be 'md' or 'json', got {format!r}")

    session = await afetch_session(
        enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
    )
    if session is None:
        raise NotFoundError(f"session not found: thread_id={thread_id}")

    msgs, _ = await afetch_messages_by_thread(
        enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
        page=1, page_size=200,
    )
    if len(msgs) >= 200:
        # 兜底拉全部（极少见场景，会话消息 >200）
        msgs, _ = await afetch_messages_by_thread(
            enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
            page=1, page_size=10000,
        )

    # 前端展示过滤：导出内容不含 tool 信息（tool role / assistant.tool_calls）
    msgs = [m for m in msgs if _frontend_visible(m)]

    if format == "md":
        text = _messages_to_markdown(session, msgs)
        return f"chat-{thread_id}.md", text.encode("utf-8")
    else:
        payload = _messages_to_json(session, msgs)
        import json
        return f"chat-{thread_id}.json", json.dumps(
            payload, ensure_ascii=False, indent=2, default=str,
        ).encode("utf-8")


def _messages_to_markdown(session: ChatSession, msgs: list[ChatMessage]) -> str:
    """ChatMessage ORM 列表 → markdown（沿用原 messages_to_markdown 风格）。

    tool 信息不渲染（caller 已用 _frontend_visible 过滤，此处防御性跳过）。
    """
    title = session.title or "（无标题）"
    lines = [f"# {title}\n"]
    for m in msgs:
        if m.role == "user":
            lines.append(f"### 👤 用户\n\n{m.content_text}\n")
        elif m.role == "assistant":
            lines.append(f"### 🤖 助手\n\n{m.content_text}\n")
    return "\n".join(lines)


def _messages_to_json(session: ChatSession, msgs: list[ChatMessage]) -> dict[str, Any]:
    """ChatMessage ORM 列表 → JSON 友好 dict（不含 tool_calls / name 字段）。"""
    return {
        "thread_id": session.thread_id,
        "title": session.title,
        "created_at": session.created_at,
        "last_message_at": session.last_message_at,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content_text,
                "created_at": m.created_at,
            }
            for m in msgs
        ],
    }


# ============ aexport_all_sessions：批量导出 zip ============
async def aexport_all_sessions(
    *,
    enterprise_id: int,
    user_id: int,
) -> tuple[str, bytes, bool]:
    """打包该 user 全部会话 zip。

    返回 (filename, zip_bytes, truncated)。
    上限 chat_history_export_max_sessions；超限 truncated=True。
    """
    limit = _settings.chat_history_export_max_sessions
    groups = await afetch_all_session_message_data(
        enterprise_id=enterprise_id, user_id=user_id, limit_sessions=limit,
    )
    if not groups:
        raise NotFoundError(f"no sessions for user_id={user_id}")

    truncated = False
    # 二次查会话总数判 truncated
    _, sessions_total = await alist_sessions(
        enterprise_id=enterprise_id, user_id=user_id, page=1, page_size=1,
    )
    if sessions_total > limit:
        truncated = True

    # 拉所有相关 session 元数据
    sessions_map: dict[str, ChatSession] = {}
    sessions, _ = await alist_sessions(
        enterprise_id=enterprise_id, user_id=user_id,
        page=1, page_size=limit,
        include_archived=True,
    )
    sessions_map = {s.thread_id: s for s in sessions}

    # 流式构造 zip 到 BytesIO（小数据量场景够用；超大时改 chunked）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = {
            "user_id": user_id,
            "enterprise_id": enterprise_id,
            "exported_at": datetime.now().replace(tzinfo=None).isoformat(),
            "session_count": len(groups),
            "truncated": truncated,
            "sessions": [],
        }
        for tid, msgs in groups.items():
            # 前端展示过滤：导出内容不含 tool 信息（tool role / assistant.tool_calls）
            msgs = [m for m in msgs if _frontend_visible(m)]
            sess = sessions_map.get(tid)
            md_name = f"chat-{tid}.md"
            if sess is None:
                # 极少见：messages 有但 session 索引无（数据不一致）
                md_content = f"# {tid}\n\n(无元数据)\n\n" + "\n".join(
                    f"- {m.role}: {m.content_text[:100]}" for m in msgs
                )
            else:
                md_content = _messages_to_markdown(sess, msgs)
            zf.writestr(md_name, md_content)
            manifest["sessions"].append({
                "thread_id": tid,
                "title": sess.title if sess else None,
                "message_count": len(msgs),
                "file": md_name,
            })

        import json
        zf.writestr("manifest.json", json.dumps(
            manifest, ensure_ascii=False, indent=2, default=str,
        ))

    fname = f"chat-history-user{user_id}.zip"
    zip_bytes = buf.getvalue()
    from app.chat.history.metrics import inc_export_bytes
    inc_export_bytes(len(zip_bytes))
    return fname, zip_bytes, truncated


# ============ aupdate_session：PATCH ============
async def aupdate_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    title: Optional[str] = None,
    tags: Optional[list[str]] = None,
    pinned: Optional[bool] = None,
    archived: Optional[bool] = None,
) -> ChatSession:
    """更新会话元数据 + 同步 manifest。

    - title 不为空时同步 title_edited=True
    - 至少一个字段非 None，否则 ValidationError
    - 跨租户 → NotFoundError
    """
    fields: dict[str, Any] = {}
    if title is not None:
        if not title.strip() or len(title) > 200:
            raise ValidationError("title must be 1..200 chars")
        fields["title"] = title.strip()
        fields["title_edited"] = True
    if tags is not None:
        if len(tags) > 20 or any(not isinstance(t, str) or len(t) > 64 for t in tags):
            raise ValidationError("tags: max 20 items, each ≤64 chars")
        fields["tags"] = tags
    if pinned is not None:
        fields["pinned"] = bool(pinned)
    if archived is not None:
        fields["archived"] = bool(archived)

    if not fields:
        raise ValidationError("no fields to update")

    updated = await aupdate_session_repo(
        enterprise_id=enterprise_id, user_id=user_id,
        thread_id=thread_id, fields=fields,
    )
    if updated is None:
        raise NotFoundError(f"session not found: thread_id={thread_id}")

    # 同步 manifest（失败仅 WARN 不阻塞 PATCH 主路径）
    try:
        await file_store.awrite_manifest(
            enterprise_id, user_id, thread_id,
            manifest={
                "thread_id": thread_id,
                "title": updated.title,
                "tags": updated.tags,
                "pinned": updated.pinned,
                "archived": updated.archived,
                "title_edited": updated.title_edited,
                "message_count": updated.message_count,
                "last_message_at": updated.last_message_at.isoformat()
                                   if updated.last_message_at else None,
                "updated_at": datetime.now().replace(tzinfo=None).isoformat(),
            },
        )
    except Exception as e:
        logger.warning("update manifest failed (non-blocking): %s", e)

    return updated


# 内部别名（避免与 module-level aupdate_session / adelete_session 重名）
from app.chat.history.repository import (
    adelete_session as adelete_session_repo,
    aupdate_session as aupdate_session_repo,
)


# ============ adelete_session：DELETE ============
async def adelete_messages(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
    message_ids: list[int],
) -> int:
    """用户主动删除消息（前端多选删除）。

    编排顺序（各步独立异常分级，同 adelete_session 风格）：
    1. repo 四条件归属删除（keywords + messages 同事务）→ 失败上抛（HTTP 500）
    2. 重算 chat_sessions.message_count / last_message_at → 失败 WARN（计数漂移
       可由下次 upsert 自愈，不阻断）
    3. jsonl 过滤重写 + manifest 同步 → 失败 WARN（TTL 先例：允许文件与
       MySQL 短暂不一致，最终一致由目录级删除/TTL 兜底）

    幂等：不存在 / 非本人会话的 id 静默跳过，返回实际删除数。
    """
    # 1. 归属删除（失败上抛，由 routes 翻译 500）
    deleted_rows = await adelete_messages_repo(
        enterprise_id=enterprise_id,
        user_id=user_id,
        thread_id=thread_id,
        message_ids=message_ids,
    )
    deleted_uuids = {uuid for _, uuid in deleted_rows}
    count = len(deleted_rows)

    # 2. 重算会话索引计数（失败 WARN 不阻断）
    sess: ChatSession | None = None
    try:
        sess = await arecalc_session_stats(
            enterprise_id=enterprise_id,
            user_id=user_id,
            thread_id=thread_id,
        )
    except Exception as e:
        logger.warning(
            "recalc session stats failed tid=%s (count drift, non-blocking): %s",
            thread_id, e,
        )

    # 3. 文件同步（jsonl 重写 + manifest，失败 WARN 不阻断）
    if deleted_uuids:
        try:
            await file_store.aremove_messages_from_jsonl(
                enterprise_id, user_id, thread_id, deleted_uuids,
            )
        except CircuitOpenError as e:
            logger.info(
                "delete jsonl rewrite skipped (circuit open) tid=%s: %s",
                thread_id, e,
            )
        except Exception as e:
            logger.warning(
                "delete jsonl rewrite failed tid=%s (non-blocking): %s",
                thread_id, e,
            )
    if sess is not None:
        try:
            await file_store.awrite_manifest(
                enterprise_id, user_id, thread_id,
                manifest={
                    "thread_id": thread_id,
                    "title": sess.title,
                    "tags": sess.tags,
                    "pinned": sess.pinned,
                    "archived": sess.archived,
                    "title_edited": sess.title_edited,
                    "message_count": sess.message_count,
                    "last_message_at": sess.last_message_at.isoformat()
                                       if sess.last_message_at else None,
                    "updated_at": datetime.now().replace(tzinfo=None).isoformat(),
                },
            )
        except Exception as e:
            logger.warning(
                "delete manifest sync failed tid=%s (non-blocking): %s",
                thread_id, e,
            )

    return count


async def adelete_session(
    *,
    enterprise_id: int,
    user_id: int,
    thread_id: str,
) -> int:
    """删 3 表 + 删目录。返删除消息数。

    - 幂等：再删返 0
    - 跨租户返 0（与现有隔离策略一致，不抛 404）
    """
    # 1. 先删 messages + keywords（返消息数）
    try:
        msg_count = await adelete_session_message_data(
            enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
        )
    except Exception as e:
        logger.warning(
            "delete message data failed tid=%s (will continue to delete session+files): %s",
            thread_id, e,
        )
        msg_count = 0

    # 2. 删 chat_sessions（仅该表；messages/keywords 已由 adelete_session_message_data 清）
    try:
        await adelete_session_repo(
            enterprise_id=enterprise_id, user_id=user_id, thread_id=thread_id,
        )
    except Exception as e:
        logger.warning("delete session row failed tid=%s: %s", thread_id, e)

    # 3. 删文件目录
    try:
        file_count = await file_store.aremove_session_dir(
            enterprise_id, user_id, thread_id,
        )
        if msg_count == 0:
            msg_count = file_count                     # 文件计数兜底
    except Exception as e:
        logger.warning("remove session dir failed tid=%s: %s", thread_id, e)

    return msg_count


# ============ TTL 自动删除（月度过期回收）============
async def adelete_expired_messages(
    *,
    enterprise_id: int,
    batch_size: Optional[int] = None,
) -> dict[str, int]:
    """单租户 TTL 删除：删 created_at < now - chat_ttl_months 月的消息 + 级联资产。

    返 metrics dict：
        {"messages": N, "assets_deleted": M, "assets_kept": K, "sessions_deleted": L}

    异常隔离：内部 try/except 包住每一步；任一失败仅 WARN 不抛（caller 是 GC loop）。
    跨租户：所有 SQL WHERE 都带 enterprise_id（不可能误删其他租户）。
    """
    from datetime import timedelta
    from app.core.time import now_bj_naive
    from app.chat.history.repository import (
        adecrement_asset_ref,
        adelete_asset_row,
        adelete_empty_sessions,
        adelete_messages_by_ids,
        afetch_asset_by_id,
        alist_expired_messages,
    )
    from app.chat.history.models import ChatAsset
    from app.chat.history.storage import build_asset_key, get_storage_backend
    from app.chat.history import metrics as _m
    from sqlalchemy import select as _sel
    from app.db.mysql.session import async_session_factory

    months = _settings.chat_ttl_months
    if months <= 0:
        return {"messages": 0, "assets_deleted": 0,
                "assets_kept": 0, "sessions_deleted": 0}

    msg_batch = batch_size or _settings.chat_ttl_gc_batch_size
    cutoff = now_bj_naive() - timedelta(days=months * 30.44)

    # Step 1: 拉超龄消息
    try:
        expired = await alist_expired_messages(
            enterprise_id=enterprise_id, cutoff=cutoff, limit=msg_batch,
        )
    except Exception as e:
        logger.warning("ttl expired scan failed eid=%d: %s", enterprise_id, e)
        return {"messages": 0, "assets_deleted": 0,
                "assets_kept": 0, "sessions_deleted": 0}

    if not expired:
        return {"messages": 0, "assets_deleted": 0,
                "assets_kept": 0, "sessions_deleted": 0}

    msg_ids = [m.id for m in expired]
    msg_uuids = [m.message_uuid for m in expired]
    # user_id 用于资产清理（同消息批量内 user_id 可能跨会话但同租户同用户）
    # 直接取首条消息的 user_id；如未来支持跨用户场景需重构
    user_id = expired[0].user_id
    affected_threads = list({m.thread_id for m in expired})

    # Step 2: 级联资产 ref_count-- + ref_count=0 时硬删
    assets_deleted = 0
    assets_kept = 0
    try:
        async with async_session_factory() as s:
            stmt = _sel(ChatAsset).where(
                ChatAsset.enterprise_id == enterprise_id,
                ChatAsset.message_uuid.in_(msg_uuids),
            )
            assets = list((await s.execute(stmt)).scalars().all())

        for asset in assets:
            try:
                new_ref = await adecrement_asset_ref(
                    enterprise_id=enterprise_id, asset_id=asset.id,
                )
                if new_ref is None:
                    # 资产已被并发删（user DELETE 路径）→ 跳过
                    continue
                if new_ref > 0:
                    # 仍有引用（其他未超龄消息共享同图）→ 保留文件
                    assets_kept += 1
                    continue
                # ref_count==0 → 硬删：主文件 + 缩略图 + DB 行
                await _ahard_delete_asset(enterprise_id, asset)
                assets_deleted += 1
            except Exception as e:
                logger.warning(
                    "ttl asset cleanup failed eid=%d asset=%s: %s",
                    enterprise_id, asset.id[:8], e,
                )
    except Exception as e:
        logger.warning("ttl asset scan failed eid=%d: %s", enterprise_id, e)

    # Step 3+4: 删 keywords + messages
    try:
        n_deleted = await adelete_messages_by_ids(
            enterprise_id=enterprise_id, message_ids=msg_ids,
        )
    except Exception as e:
        logger.warning("ttl messages delete failed eid=%d: %s", enterprise_id, e)
        n_deleted = 0

    # metrics 上报（即使 n_deleted=0 也报，便于监控趋势）
    try:
        _m.inc_ttl_messages_deleted(enterprise_id, n_deleted)
        _m.inc_ttl_assets_deleted(enterprise_id, assets_deleted)
    except Exception:
        pass

    # Step 5: 可选清理空 session（默认 False，仅当配置开启时执行）
    sessions_deleted = 0
    if _settings.chat_ttl_delete_empty_session and affected_threads:
        try:
            sessions_deleted = await adelete_empty_sessions(
                enterprise_id=enterprise_id, thread_ids=affected_threads,
            )
            # 同步删文件目录（仅删 message_count=0 的，需再校验防新消息到）
            for tid in affected_threads:
                try:
                    await file_store.aremove_session_dir(
                        enterprise_id, user_id, tid,
                    )
                except Exception as e:
                    logger.warning(
                        "ttl session dir remove failed tid=%s: %s", tid, e,
                    )
        except Exception as e:
            logger.warning(
                "ttl empty sessions delete failed eid=%d: %s", enterprise_id, e,
            )

    logger.info(
        "ttl gc eid=%d messages=%d assets_deleted=%d assets_kept=%d "
        "sessions_deleted=%d",
        enterprise_id, n_deleted, assets_deleted, assets_kept, sessions_deleted,
    )
    return {
        "messages": n_deleted,
        "assets_deleted": assets_deleted,
        "assets_kept": assets_kept,
        "sessions_deleted": sessions_deleted,
    }


async def _ahard_delete_asset(enterprise_id: int, asset: ChatAsset) -> None:
    """ref_count 已归零时硬删：主文件 + 缩略图文件 + 缩略图 DB 行 + 主 DB 行。

    与 assets_service.adelete_asset 末尾清理逻辑等价，但不重算 ref_count
    （caller 已通过 adecrement_asset_ref 减到 0）。
    """
    from app.chat.history.storage import build_asset_key, get_storage_backend
    from app.chat.history.repository import adelete_asset_row, afetch_asset_by_id
    # 删文件系统的主图
    backend = get_storage_backend()
    main_key = build_asset_key(
        enterprise_id, asset.user_id, asset.sha256, asset.id,
    )
    try:
        await backend.delete(main_key)
    except Exception as e:
        logger.warning("ttl asset file delete %s: %s", asset.id[:8], e)

    # 联动删缩略图（缩略图是独立 chat_assets 行，ref_count 通常=1）
    for thumb_id in (asset.thumb_small, asset.thumb_large):
        if not thumb_id:
            continue
        try:
            thumb = await afetch_asset_by_id(
                enterprise_id=enterprise_id, asset_id=thumb_id,
            )
            if thumb is None:
                continue
            thumb_key = build_asset_key(
                enterprise_id, thumb.user_id, thumb.sha256, thumb.id,
            )
            # 删文件系统的缩略图
            await backend.delete(thumb_key)
            # 删mysql中缩略图
            await adelete_asset_row(enterprise_id=enterprise_id, asset_id=thumb_id)
        except Exception as e:
            logger.warning("ttl thumb %s delete: %s", thumb_id[:8], e)
    # 最后删mysql中的主图
    await adelete_asset_row(enterprise_id=enterprise_id, asset_id=asset.id)
