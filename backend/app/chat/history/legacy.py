"""兼容层：保留旧 app/chat/history.py 的 helper 函数。

迁到本子包以保持 from app.chat.history import _upsert_session_index 等老调用点继续工作。
新代码请使用：
- aupsert_session_index（异步版，repository 层）
- apersist_messages（双写 MySQL+文件 + jieba 倒排）
- _messages_to_markdown / _messages_to_json（service 层，操作 ChatMessage ORM）
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.chat.models import ChatSession
from app.db.mysql.session import async_session_factory

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[^\s，。！？、；：「」『』（）()【】《》<>,.\!?\;:\"']+")

_ROLE_MAP: dict[str, str] = {
    "HumanMessage": "user",
    "AIMessage": "assistant",
    "ToolMessage": "tool",
    "FunctionMessage": "function",
    "SystemMessage": "system",
}

_KEYWORDS_MAX_CHARS = 500


def _merge_keywords(existing: str, incoming: str, max_chars: int = _KEYWORDS_MAX_CHARS) -> str:
    if not incoming and not existing:
        return ""
    merged: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for kw in f"{existing},{incoming}".split(","):
        kw = kw.strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        # (1 if merged else 0)这个把逗号统计进去
        extra = (1 if merged else 0) + len(kw)
        if used_chars + extra > max_chars:
            break
        merged.append(kw)
        used_chars += extra
    return ",".join(merged)


def _extract_keywords(text: str, max_n: int = 8) -> str:
    """旧版正则分词；新代码用 app.chat.history.tokenizer.tokenize。"""
    if not text:
        return ""
    head = text[:500]
    words = [w for w in _WORD_RE.findall(head) if len(w) >= 2]
    seen: set[str] = set()
    uniq: list[str] = []
    for w in words:
        if w not in seen:
            seen.add(w)
            uniq.append(w)
        if len(uniq) >= max_n:
            break
    return ",".join(uniq)


async def _upsert_session_index(
    thread_id: str,
    enterprise_id: int,
    user_id: int,
    user_msg: str,
    assistant_msg: str,
) -> None:
    """stream/nonstream chat 完成后异步写入 chat_sessions 索引。

    失败仅 WARN 不阻塞主聊天；并发靠 ux_chat_sessions_thread 唯一约束兜底。
    WHERE 必须带 user_id 过滤——否则两用户共享同 thread_id 时（OpenWebUI
    fingerprint 兜底场景撞值）会跨用户复用同一行，造成多租户隔离漏洞。
    """
    try:
        async with async_session_factory() as s:
            async with s.begin():
                stmt = select(ChatSession).where(
                    ChatSession.enterprise_id == enterprise_id,
                    ChatSession.user_id == user_id,
                    ChatSession.thread_id == thread_id,
                )
                existing = (await s.execute(stmt)).scalar_one_or_none()
                keywords = _extract_keywords(user_msg)
                # 标题在此处，后期可以让llm来生成标题
                title = (user_msg[:50].replace("\n", " ").strip()) or "（无标题）"
                now_naive = datetime.now().replace(tzinfo=None)
                if existing is None:
                    s.add(ChatSession(
                        thread_id=thread_id,
                        enterprise_id=enterprise_id,
                        user_id=user_id,
                        title=title,
                        message_count=1,
                        last_user_msg_snippet=user_msg[:200],
                        last_assistant_msg_snippet=assistant_msg[:200],
                        keywords=keywords,
                        created_at=now_naive,
                        last_message_at=now_naive,
                    ))
                else:
                    existing.message_count += 1
                    existing.last_user_msg_snippet = user_msg[:200]
                    existing.last_assistant_msg_snippet = assistant_msg[:200]
                    existing.keywords = _merge_keywords(existing.keywords or "", keywords)
                    existing.last_message_at = now_naive
    except Exception as e:
        logger.warning("upsert session index failed (non-blocking): %s", e)


def messages_to_markdown(messages: list[Any]) -> str:
    """LangChain BaseMessage 列表 → markdown（旧导出格式，保留兼容）。"""
    lines = ["# 会话历史导出\n"]
    for m in messages:
        cls_name = type(m).__name__
        content = getattr(m, "content", "") or ""
        if cls_name == "SystemMessage":
            continue
        elif cls_name == "HumanMessage":
            lines.append(f"### 👤 用户\n\n{content}\n")
        elif cls_name == "AIMessage":
            tool_calls = getattr(m, "tool_calls", None) or []
            lines.append(f"### 🤖 助手\n\n{content}\n")
            if tool_calls:
                tc_str = "\n".join(
                    f"- {tc.get('name', '?')}({tc.get('args', {})})" for tc in tool_calls
                )
                lines.append(
                    f"\n<details><summary>工具调用</summary>\n\n{tc_str}\n\n</details>\n"
                )
        elif cls_name == "ToolMessage":
            tc_name = getattr(m, "name", "tool")
            snippet = content[:2000]
            lines.append(
                f"<details><summary>📦 {tc_name} 返回</summary>\n\n"
                f"```\n{snippet}\n```\n\n</details>\n"
            )
    return "\n".join(lines)


def messages_to_dict(messages: list[Any]) -> list[dict[str, Any]]:
    """LangChain BaseMessage 列表 → JSON dict 列表（旧导出格式，保留兼容）。"""
    out: list[dict[str, Any]] = []
    for m in messages:
        cls_name = type(m).__name__
        if cls_name == "SystemMessage":
            continue
        out.append({
            "role": _ROLE_MAP.get(cls_name) or cls_name.replace("Message", "").lower(),
            "content": getattr(m, "content", "") or "",
            "tool_calls": getattr(m, "tool_calls", None) or [],
            "name": getattr(m, "name", None),
        })
    return out
