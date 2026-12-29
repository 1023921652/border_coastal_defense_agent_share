"""把 OpenAI 请求映射到 LangChain Agent 调用。

两种路径：
1. OpenWebUI task 请求（生成 follow_ups / tags / 标题等）→ 绕过 agent，
   直接 deepseek_llm.ainvoke / astream，不写 Redis checkpoint。
2. 普通对话 → 走 agent，且只取最后一条消息（OpenWebUI 会把全量历史
   一起发，但 agent 的 checkpoint 已经维护了历史，重复传会污染 + 重复计费）。

请求级 tenant 上下文：
- 入口接收 AuthContext（CurrentUser），通过 with_tenant_context 包裹 agent 调用
- contextvar 在同一 asyncio task 内自动透传到 @tool / repository
- 同时注入 config["configurable"]，作为子代理跨 task 时的兜底重建通道
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import openai
from fastapi import HTTPException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.agent.llm.token_usage import usage_scope
from app.agent.tool._shared.exceptions import TenantContextMissingError
from app.auth.deps import AuthContext
from app.chat.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ChoiceMessage,
)
from app.core.config import settings
from app.core.tenant import with_tenant_context
from app.chat.tool_labels import label_for
from app.trace import context as trace_context
from app.trace import recorder

logger = logging.getLogger(__name__)

# 后台持久化 task 跟踪集合（防 GC 中断；task 完成后自动移除）
# 仅 stream_chat fire-and-forget 使用；非阻塞写 MySQL + 文件
_bg_persist_tasks: set[asyncio.Task] = set()

# thinking 流式总量硬截断（字符）：防超长输出灌爆前端折叠区
THINKING_MAX_CHARS = 8192


def _track_bg_task(task: asyncio.Task) -> None:
    """注册到全局集合，防 task 被 Python GC 提前回收。完成时自动 discard。"""
    _bg_persist_tasks.add(task)
    task.add_done_callback(_bg_persist_tasks.discard)


async def _deferred_persist(
    *, agent, thread_id: str, ctx: AuthContext,
    user_text: str, assistant_text: str,
    user_asset_urls: list[str] | None = None,
) -> None:
    """stream_chat 后台持久化：会话索引 + chat_messages 双写。

    永不抛异常（4 层 try/except 兜底）；失败仅 WARN 日志 + 入 Redis 重试队列
    （key chat_persist:retry:<thread_id>，list 类型，TTL 24h，最多 50 条防膨胀）。
    重试 consumer 由 Phase 8 GC task 消费。contextvar（tenant_id / user_id / scopes）
    由 create_task 自动拷贝。

    user_asset_urls：原始请求最后一条 user 消息中的 asset:// URLs，用于在
    持久化前还原 checkpoint 中被替换为 base64 的 data URL（保留 raw_payload 的
    asset:// 引用，前端历史回放才能解出 image_asset_ids）。
    """
    persist_ok = True

    # 1. 写会话索引（title / snippet / keywords）
    try:
        from app.chat.history import _upsert_session_index
        await _upsert_session_index(
            thread_id=thread_id,
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            user_msg=user_text,
            assistant_msg=assistant_text,
        )
    except Exception as e:
        logger.warning("deferred upsert_session_index failed: %s", e)
        persist_ok = False

    # 2. 拉 checkpoint 全量 messages → 双写 chat_messages + jsonl/manifest
    try:
        agent_state = await agent.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        final_messages = list(
            (agent_state.values.get("messages")
             if agent_state and agent_state.values else []) or []
        )
    except Exception as e:
        logger.warning("deferred aget_state failed: %s", e)
        # aget_state 失败无法补救（拿不到 final_messages），不入重试队列
        return

    if not final_messages:
        return

    # 还原 asset://（流式路径 checkpoint 存的是 base64 data URL）
    try:
        if user_asset_urls:
            _restore_asset_urls_in_final_messages(
                final_messages, user_asset_urls,
            )
    except Exception as e:
        logger.warning("deferred restore asset urls failed: %s", e)

    try:
        from app.chat.history.service import apersist_messages
        await apersist_messages(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            messages=final_messages,
        )
    except Exception as e:
        logger.warning("deferred apersist_messages failed: %s", e)
        persist_ok = False

    # 3. 资产-消息绑定（Phase 2）：扫 raw_payload 的 image_url 匹配 asset://<id>
    # 将上传时未绑定的资产（message_uuid IS NULL）绑定到对应 message_uuid
    try:
        await _bind_assets_to_messages(
            enterprise_id=ctx.tenant_id,
            thread_id=thread_id,
            messages=final_messages,
        )
    except Exception as e:
        # 绑定失败不影响主流程（孤儿资产由 24h GC 清理）
        logger.warning("deferred asset bind failed tid=%s: %s", thread_id, e)

    # 失败兜底：入 Redis 重试队列，由 lifespan 的 retry consumer 后续重试
    # 队列按 thread_id 隔离；最多保留 50 条/thread，超出丢最早的（防爆）
    if not persist_ok:
        try:
            import json as _json
            import time as _time
            from app.db.redis.clients import str_redis_client as _rds

            key = f"chat_persist:retry:{thread_id}"
            payload = _json.dumps({
                "enterprise_id": ctx.tenant_id,
                "user_id": ctx.user_id,
                "thread_id": thread_id,
                "user_text": user_text[:2000],     # 防 Redis 单 value 过大
                "assistant_text": assistant_text[:5000],
                "failed_at": _time.time(),
            }, ensure_ascii=False)
            async with _rds.pipeline(transaction=False) as pipe:
                pipe.lpush(key, payload)
                pipe.ltrim(key, 0, 49)             # 仅保留最新 50 条
                pipe.expire(key, 24 * 3600)        # TTL 24h
                await pipe.execute()
            logger.info("deferred persist enqueued to retry queue tid=%s", thread_id)
        except Exception as e:
            # Redis 也挂了：彻底放弃（WARN 即可，不能阻塞主流程）
            logger.warning("enqueue retry failed (redis down?) tid=%s: %s", thread_id, e)


async def _bind_assets_to_messages(
    *, enterprise_id: int, thread_id: str, messages: list,
) -> int:
    """扫 messages 中的 image_url（asset://<id>），把对应 chat_assets 行的
    message_uuid 从 NULL 绑定到当前 message.id（hex）。

    返绑定资产数。无图/已绑定/资产不存在都跳过。
    """
    import re
    from app.chat.history import repository as asset_repo

    pattern = re.compile(r"^asset://([A-Za-z0-9_-]{10,40})$")
    bound_total = 0

    for msg in messages:
        # msg.id 优先用 langchain message.id（hex）；fallback uuid4
        msg_uuid = getattr(msg, "id", None) or ""
        if not isinstance(msg_uuid, str) or not msg_uuid:
            continue

        content = getattr(msg, "content", None)
        if not isinstance(content, list):
            continue

        asset_ids: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") != "image_url":
                continue
            url = (part.get("image_url") or {}).get("url", "")
            m = pattern.match(str(url))
            if m:
                asset_ids.append(m.group(1))

        if not asset_ids:
            continue

        try:
            n = await asset_repo.aupdate_asset_message_uuid(
                enterprise_id=enterprise_id,
                asset_ids=asset_ids,
                message_uuid=msg_uuid,
            )
            bound_total += n
        except Exception as e:
            logger.warning(
                "asset bind failed tid=%s msg=%s: %s",
                thread_id, msg_uuid[:8], e,
            )

    if bound_total:
        logger.info(
            "asset bind tid=%s: %d assets bound", thread_id, bound_total,
        )
    return bound_total

# ==========================================
# OpenWebUI task 请求识别
# ==========================================
_OPENWEBUI_TASK_MARKERS = (
    "### Task:",
    "<chat_history>",
)


def is_openwebui_task(messages) -> bool:
    """识别 OpenWebUI 的辅助请求（follow_ups / tags / 标题生成等）。

    特征：最后一条消息 content 包含 "### Task:" 或 "<chat_history>"。
    这些请求是 OpenWebUI 自动发起的辅助任务，不应进 agent、不应写 checkpoint。

    诊断日志：每次调用都打印 matched marker 与 content 前 200 字，
    便于排查 markers 是否覆盖 OpenWebUI 实际 prompt（不同版本/不同 task 模板）。

    多模态兼容：last.content 可能是 list[dict]（含 image_url 等），先经
    content_to_text 归一化再做 marker 匹配，避免 list 无法做 `in` / 切片。
    """
    if not messages:
        return False
    last = messages[-1]
    content_text = content_to_text(last.content)
    matched = next(
        (m for m in _OPENWEBUI_TASK_MARKERS if m in content_text),
        None,
    )
    logger.info(
        "task detect: matched=%s role=%s stream_likely=%s content_preview=%r",
        matched or "none",
        last.role,
        "unknown",
        content_text[:200],
    )
    return matched is not None


def _take_last(openai_msgs) -> list:
    """只保留最后一条消息（无论 role）。

    - 普通对话：OpenWebUI 全量历史与 checkpoint 重复，只传新消息给 agent
    - task 请求：task prompt 自带 chat_history 嵌入，前面消息多余
    """
    if not openai_msgs:
        return []
    return [openai_msgs[-1]]


# ==========================================
# 公共工具
# ==========================================
_ROLE_MAP: dict[str, type[BaseMessage]] = {
    "system": SystemMessage,
    "user": HumanMessage,
    "assistant": AIMessage,
}


def content_to_text(content) -> str:
    """把 OpenAI 多模态 content（str | list[dict]）归一化为纯文本。

    list 形态时只拼接 type=text 的 part，丢弃 image_url / audio 等多模态 part。

    使用场景：
    - 日志 / 诊断（不能把 base64 图片打到日志里）
    - thread_id fingerprint（取首条 user 消息文本做 sha1）
    - system / assistant 消息（LangChain 这两类消息 content 期望 str）
    - OpenWebUI task marker 识别
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text", ""))
    return "".join(parts)


def _content_has_multimodal(content) -> bool:
    """判断 content 是否含非 text 的多模态 part（如 image_url / input_audio）。

    仅 user 消息且本函数返回 True 时，才把 list 透传给 LangChain；其余情况
    一律走 content_to_text 归一化（避免 system/assistant 收到 list 引发 LLM 400）。
    """
    if not isinstance(content, list):
        return False
    return any(
        isinstance(item, dict) and item.get("type") not in (None, "text")
        for item in content
    )


def _gen_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"


def _openai_error_status(exc: openai.APIError) -> int:
    """openai.APIError → 合适的 HTTP status。5xx 统一降为 503（服务不可用）。"""
    status = getattr(exc, "status_code", None) or 500
    if status >= 500:
        return 503
    return int(status)


def _openai_error_detail(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _stream_error_chunk(chunk_id: str, created: int, model: str, first: bool, exc: Exception) -> str:
    """构造一个 SSE error chunk，让 OpenWebUI 在 UI 展示错误文本而非连接断开。"""
    err_text = f"[stream error] {_openai_error_detail(exc)}"
    delta = (
        {"role": "assistant", "content": err_text}
        if first
        else {"content": err_text}
    )
    return f"data: {_stream_payload(chunk_id, created, model, delta, None)}\n\n"


def _map_messages(openai_msgs) -> list[BaseMessage]:
    """OpenAI ChatMessage → LangChain BaseMessage。

    多模态处理：
    - user 消息含 image_url 等非 text part → 保留 list 结构透传给 LangChain
      HumanMessage（LangChain 接受同形态 list）。纯文本 provider（deepseek /
      bigmodel coding 端点均无 image_url 能力）快速失败抛中文 ValueError
      （流式走 SSE error chunk 兜底）——优于透传到远端后的模糊 400；
      多模态请切换 dashscope。
    - 其余情况（system / assistant，或 user 仅含 text）→ 用 content_to_text
      归一化为字符串。
    """
    _no_vision = settings.llm_provider.strip().lower() in {"deepseek", "bigmodel"}
    mapped: list[BaseMessage] = []
    for m in openai_msgs:
        cls = _ROLE_MAP.get(m.role)
        if cls is None:
            raise ValueError(f"Unsupported role: {m.role}")
        if cls is HumanMessage and _content_has_multimodal(m.content):
            if _no_vision:
                raise ValueError(
                    f"当前 LLM_PROVIDER={settings.llm_provider} 不支持图片等"
                    "多模态输入，请切换 dashscope（.env LLM_PROVIDER）"
                    "或移除图片后重试"
                )
            mapped.append(cls(content=m.content))
        else:
            mapped.append(cls(content=content_to_text(m.content) or ""))
    return mapped


async def _resolve_asset_urls_in_messages(
    openai_msgs, *, enterprise_id: int,
) -> None:
    """把 multimodal content 中的 asset://<id> 协议解析为 base64 data URL。

    LLM provider（dashscope/deepseek）不识别 asset:// 协议，需要可访问的
    http URL 或 data URL。本函数从后端 StorageBackend 读资产 bytes → 内联成
    base64 data URL，原地替换到 openai_msgs 的 content 里（in-place 修改）。

    失败策略：单个 asset 解析失败 → 该 part 改成纯文本占位「[图片加载失败]」，
    不阻塞 LLM 调用（让对话继续；资产本身仍持久化，不影响历史回放）。

    仅 user 消息含 multimodal list 时生效；其他形态跳过。
    """
    import base64 as _b64
    from app.chat.history import assets_service

    asset_pattern_prefix = "asset://"
    for m in openai_msgs:
        content = getattr(m, "content", None)
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") != "image_url":
                continue
            url = (part.get("image_url") or {}).get("url", "")
            if not isinstance(url, str) or not url.startswith(asset_pattern_prefix):
                continue
            asset_id = url[len(asset_pattern_prefix):].strip()
            try:
                content_obj = await assets_service.aget_asset(
                    enterprise_id=enterprise_id, asset_id=asset_id,
                )
                data_url = (
                    "data:" + content_obj.mime + ";base64," +
                    _b64.b64encode(content_obj.data).decode("ascii")
                )
                part["image_url"] = {"url": data_url}
            except Exception as e:
                logger.warning(
                    "resolve asset url failed id=%s: %s", asset_id[:8], e,
                )
                # 降级：把 part 改成文本占位（content 列表里 dict 仍合法）
                part.clear()
                part["type"] = "text"
                part["text"] = "[图片加载失败]"


def _extract_user_asset_urls(req_messages: list) -> list[str]:
    """从 OpenAI 请求消息列表提取最后一条 user 消息中的 asset://<id> URLs。

    用于持久化时把 checkpoint 中被 _resolve_asset_urls_in_messages 替换成的
    data URL 还原回 asset://（使 raw_payload 保留 asset:// 引用，前端可回放）。
    """
    out: list[str] = []
    for msg in reversed(req_messages):
        content = getattr(msg, "content", None)
        if not isinstance(content, list):
            break  # 最后一条非 multimodal → 无 asset
        # 找到 user multimodal 消息：抽出 asset:// URLs 后停
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") != "image_url":
                continue
            url = (part.get("image_url") or {}).get("url", "")
            if isinstance(url, str) and url.startswith("asset://"):
                out.append(url)
        break
    return out


def _restore_asset_urls_in_final_messages(
    final_messages: list, user_asset_urls: list[str],
) -> None:
    """把 final_messages 中最后一条 HumanMessage 的 data URL 还原为 asset://。

    背景：_resolve_asset_urls_in_messages 在 LLM 调用前把 asset:// 替换为
    base64 data URL；LangGraph checkpoint 存的就是 data URL 版本。如果不还原，
    raw_payload 里只有 data URL，前端 _extract_image_asset_ids_from_raw 解析
    不到 asset_id → 历史回放时图片不显示。

    策略：定位最后一条 HumanMessage（content list[dict] 形态），按 image_url
    part 出现顺序与 user_asset_urls 一一对应替换。若数量不一致则不替换（保守，
    避免错位）。in-place 修改 final_messages 中的 content。
    """
    if not user_asset_urls:
        return
    # 反向找最后一条 HumanMessage
    last_human = None
    for m in reversed(final_messages):
        if type(m).__name__ == "HumanMessage":
            last_human = m
            break
    if last_human is None:
        return
    content = getattr(last_human, "content", None)
    if not isinstance(content, list):
        return
    # 收集 content 里的 image_url parts 顺序
    img_parts = [
        p for p in content
        if isinstance(p, dict) and p.get("type") == "image_url"
    ]
    if len(img_parts) != len(user_asset_urls):
        # 数量不一致（LLM provider 可能改了 content 结构）：保守不替换
        return
    for part, asset_url in zip(img_parts, user_asset_urls):
        part["image_url"] = {"url": asset_url}


def _extract_content(chunk: Any) -> str:
    content = getattr(chunk, "content", chunk)
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return "".join(parts)
    return str(content)


def _build_response(req: ChatCompletionRequest, content: str) -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id=_gen_id(),
        created=int(time.time()),
        model=req.model,
        choices=[
            Choice(
                index=0,
                message=ChoiceMessage(role="assistant", content=content),
                finish_reason="stop",
            )
        ],
    )


def _stream_payload(chunk_id: str, created: int, model: str, delta: dict, finish_reason) -> str:
    body = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return json.dumps(body, ensure_ascii=False)


def _stream_payload_with_tool_status(
    chunk_id: str, created: int, model: str, status: dict, first: bool,
    include_thinking_clear: bool = False,
) -> str:
    """带自定义 tool_status 字段的 chunk。

    用途：把 LangGraph astream_events 的 on_tool_start/end/error 事件翻译成
    业务文案后，作为 OpenAI chunk 的自定义字段推给前端。OpenWebUI 等
    OpenAI 兼容客户端会忽略未知字段，前端 sse.ts 无需改解析逻辑。

    字段位置：tool_status 放进 delta（增量字段集合）里，与前端
    onStreamChunk 读 delta.tool_status 的路径对齐——之前误放在 choice
    层级（与 delta 同级），导致前端永远匹配不到。
    delta 设计：first 时带 role=assistant 以符合 OpenAI 协议（首个 chunk
    必须含 role）；其余仅含空 content，避免污染正文 token 流。

    include_thinking_clear：thinking 协议下 on_tool_start 帧附带
    thinking=""（清零信号，前端把当前思考段落归档分段，为下一轮思考腾出缓冲）。
    """
    delta: dict = {"content": "", "tool_status": status}
    if include_thinking_clear:
        delta["thinking"] = ""
    if first:
        delta["role"] = "assistant"
    body = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": None,
            }
        ],
    }
    return json.dumps(body, ensure_ascii=False)


def _ui_action_payload(tool_name: str, args: dict) -> dict:
    """ui_* 工具名 + 入参 → 前端 ui_action 帧 payload（需求二十三）。

    契约（与 app/agent/tool/frontend/tools.py、前端 chat store 的
    _execUiAction 白名单三方同步，改动须同步三处）：
    - ui_open_panel → {"action": "open_panel", "view": args.view}
    - 其余 ui_* → 去前缀即 action 名（close_panel / toggle_maximize /
      minimize_panel / toggle_sidebar），无参
    """
    action = tool_name.removeprefix("ui_")
    payload: dict = {"action": action}
    if action == "open_panel":
        view = args.get("view")
        if isinstance(view, str):
            payload["view"] = view
    return payload


# ==========================================
# 主控咨询轮 trace（L1 链路追踪数据源）
# ==========================================
def _record_consult_root(
    trace_id: str | None,
    thread_id: str,
    user_text: str,
    assistant_text: str,
    *,
    ok: bool,
    error: Exception | None,
    duration_ms: float,
) -> None:
    """主控咨询轮次根 span（flat 对话面平铺：详情顶层 HumanMessage/AIMessage/
    thread_id，键序命中 _DETAIL_KEY_ORDER 对话面叙事）。

    trace_id 显式传参（照 activator finally 范式——记录时 contextvar 可能已
    reset / generator 已进收尾帧）；record_span 纯内存永不抛（既有保证）。
    中间过程工具 span 由 ToolTraceMiddleware 自动埋（contextvar 透传落同
    trace），工具内部算子 span 经 operators._audit 同样自动挂本轮。
    """
    recorder.record_span(
        interface="supervisor_consult",
        name="主控咨询轮次",
        agent="supervisor",
        stage_no=1,
        trace_id=trace_id,
        ok=ok,
        duration_ms=duration_ms,
        input_summary=user_text,
        output_summary=assistant_text,
        error=str(error) if error else None,
        flat={
            "HumanMessage": user_text or "",
            "AIMessage": assistant_text or "",
            "thread_id": thread_id,
        },
    )


# ==========================================
# 非流式入口
# ==========================================
async def nonstream_chat(
    agent,
    llm,
    req: ChatCompletionRequest,
    thread_id: str,
    ctx: AuthContext,
) -> ChatCompletionResponse:
    """非流式入口：usage_scope + 主控咨询 trace 上下文（轮次根 span 收尾记）。"""
    t0 = time.monotonic()
    trace_id = trace_context.new_trace_id("supervisor-consult")
    token = trace_context.set_trace(trace_id)
    try:
        async with usage_scope(user_id=ctx.user_id, tenant_id=ctx.tenant_id):
            resp = await _nonstream_chat_inner(agent, llm, req, thread_id, ctx)
    except Exception as e:
        _record_consult_root(
            trace_id, thread_id,
            content_to_text(req.messages[-1].content) if req.messages else "",
            "", ok=False, error=e,
            duration_ms=(time.monotonic() - t0) * 1000,
        )
        raise
    finally:
        # finally 先于 return 前的根 span 记录执行——成功路径记录时 contextvar
        # 已 reset，故根 span 一律显式传 trace_id
        trace_context.reset_trace(token)
    user_text = content_to_text(req.messages[-1].content) if req.messages else ""
    assistant_text = (
        resp.choices[0].message.content if resp.choices else None
    ) or ""
    _record_consult_root(
        trace_id, thread_id, user_text, assistant_text,
        ok=True, error=None,
        duration_ms=(time.monotonic() - t0) * 1000,
    )
    return resp


async def _nonstream_chat_inner(
    agent,
    llm,
    req: ChatCompletionRequest,
    thread_id: str,
    ctx: AuthContext,
) -> ChatCompletionResponse:
    # if is_openwebui_task(req.messages):
    #     # task 请求：自包含 prompt，不写 checkpoint，不需要 tenant context
    #     lc_msgs = _map_messages(_take_last(req.messages))
    #     try:
    #         result = await llm.ainvoke(lc_msgs)
    #     except openai.APIError as e:
    #         logger.warning("task nonstream LLM error: %s", _openai_error_detail(e))
    #         raise HTTPException(
    #             status_code=_openai_error_status(e),
    #             detail=_openai_error_detail(e),
    #         )
    #     content = _extract_content(result)
    #     logger.info(
    #         "task nonstream response: n_lc_msgs=%d content_preview=%r",
    #         len(lc_msgs),
    #         content[:500],
    #     )
    #     return _build_response(req, content)

    # 普通对话：只传最后一条新消息，让 agent 用 checkpoint 里的历史
    # 先快照原始 asset:// URLs（_resolve 会 in-place 改成 data URL，之后提不到了）
    user_asset_urls_snapshot = _extract_user_asset_urls(req.messages)
    await _resolve_asset_urls_in_messages(
        _take_last(req.messages), enterprise_id=ctx.tenant_id,
    )
    try:
        lc_msgs = _map_messages(_take_last(req.messages))
    except ValueError as e:
        # 多模态守卫（deepseek 无 image_url 能力）等入参层拒绝：400 带中文
        # 明细，优于裸 ValueError 冒泡成模糊 500
        raise HTTPException(status_code=400, detail=str(e))
    agent_config = {
        "configurable": {
            "thread_id": thread_id,
            "user_id": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "scopes": list(ctx.scopes),
            "roles": list(ctx.roles),
        },
    }
    try:
        async with with_tenant_context(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            scopes=list(ctx.scopes),
        ):
            result = await agent.ainvoke({"messages": lc_msgs}, config=agent_config)
    except TenantContextMissingError as e:
        # 系统级 bug：with_tenant_context 已包裹仍抛 → 上下文丢失
        logger.exception(
            "[nonstream] tenant ctx missing after wrap (system bug): %s", e
        )
        raise HTTPException(
            status_code=500,
            detail="internal context error",
        )
    except openai.APIError as e:
        logger.warning("agent nonstream LLM error: %s", _openai_error_detail(e))
        raise HTTPException(
            status_code=_openai_error_status(e),
            detail=_openai_error_detail(e),
        )
    final_messages: list[BaseMessage] = result.get("messages", [])
    final: BaseMessage = final_messages[-1] if final_messages else AIMessage(content="")
    assistant_text = _extract_content(final)
    user_text = content_to_text(req.messages[-1].content) if req.messages else ""

    # 还原 final_messages 最后一条 user 消息的 asset://（被 _resolve 替换成了
    # base64，需还原回 asset:// 才能在 raw_payload 中保留图片引用）
    _restore_asset_urls_in_final_messages(
        final_messages, user_asset_urls_snapshot,
    )

    # 异步写会话索引（非阻塞；失败仅 WARN）
    try:
        from app.chat.history import _upsert_session_index
        await _upsert_session_index(
            thread_id=thread_id,
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            user_msg=user_text,
            assistant_msg=assistant_text,
        )
    except Exception:
        pass

    # 双写 chat_messages + keywords + jsonl/manifest（非阻塞；永不抛）
    try:
        from app.chat.history.service import apersist_messages
        await apersist_messages(
            enterprise_id=ctx.tenant_id,
            user_id=ctx.user_id,
            thread_id=thread_id,
            messages=final_messages,
        )
    except Exception as e:
        logger.warning("apersist_messages non-blocking error: %s", e)

    return _build_response(req, assistant_text)


# ==========================================
# 流式入口
# ==========================================
async def stream_chat(
    agent,
    llm,
    req: ChatCompletionRequest,
    thread_id: str,
    ctx: AuthContext,
) -> AsyncIterator[str]:
    """流式分流。

    tenant 上下文：用 with_tenant_context 包裹 agent.astream_events；
    contextvar 跨 yield 自动透传到 repository。

    LLM 调用异常（openai.APIError / 其它未预期异常）在流式中段抛出时，
    响应已经 200 + headers 发出，无法改 HTTP status。改用一个 SSE error chunk
    告知客户端错误内容，再正常 stop + [DONE] 收尾，避免连接被 RST。
    OpenWebUI 会把 [stream error] ... 作为 assistant 消息文本渲染。

    TenantContextMissingError 视为系统级 bug：发 SSE error chunk + [DONE]。

    token 用量：外层 usage_scope 覆盖整个 generator 生命周期；客户端断开
    （aclose）时 finally 照记部分 usage（真实消耗）。

    主控咨询 trace：入口 set 一次，同 task 全部 await 链（agent 工具 →
    工具内部算子 httpx）自动透传——轮根 span 在 inner 尾部记（LLM 错误
    路径也必经），此处只管上下文生命周期（aclose 断开路径同样清理）。
    """
    trace_id = trace_context.new_trace_id("supervisor-consult")
    token = trace_context.set_trace(trace_id)
    try:
        async with usage_scope(user_id=ctx.user_id, tenant_id=ctx.tenant_id):
            async for chunk in _stream_chat_inner(agent, llm, req, thread_id, ctx):
                yield chunk
    finally:
        trace_context.reset_trace(token)


async def _stream_chat_inner(
    agent,
    llm,
    req: ChatCompletionRequest,
    thread_id: str,
    ctx: AuthContext,
) -> AsyncIterator[str]:
    t0 = time.monotonic()  # 轮次根 span 计时（外层 trace 上下文由 stream_chat set）
    chunk_id = _gen_id()
    created = int(time.time())
    model = req.model
    first = True
    # 累计 assistant 文本用于结束后写会话索引（_upsert_session_index）
    accumulated_parts: list[str] = []
    # 轮次错误快照（三个 except 分支置入；尾部根 span ok 判定用——流式异常
    # 均转 SSE error chunk 优雅收尾不 re-raise，err 是唯一失败证据）
    stream_err: Exception | None = None
    # thinking 协议状态（flag 关闭时完全回退旧行为：无 thinking 字段）
    thinking_on = settings.chat_thinking_stream_enabled
    thinking_sent = 0  # 已推 thinking 字符数（总量硬截断计数器）
    # 先快照原始 asset:// URLs（_resolve 会 in-place 改成 data URL，需在调用前提取）
    user_asset_urls_snapshot = _extract_user_asset_urls(req.messages)
    # 此处，如果openwebui的task（RAG任务）是流式的，也交给agent处理，title，tag，追加问题都不是流式的
    # if is_openwebui_task(req.messages):
    agent_config = {
        "configurable": {
            "thread_id": thread_id,
            "user_id": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "scopes": list(ctx.scopes),
            "roles": list(ctx.roles),
        },
    }
    try:
        if False:
            # task → 直接 LLM 流式（当前不触发；task 走非流式路径）
            lc_msgs = _map_messages(_take_last(req.messages))
            parts: list[str] = []
            async for chunk in llm.astream(lc_msgs):
                text = _extract_content(chunk)
                if not text:
                    continue
                parts.append(text)
                if first:
                    delta = {"role": "assistant", "content": text}
                    first = False
                else:
                    delta = {"content": text}
                yield f"data: {_stream_payload(chunk_id, created, model, delta, None)}\n\n"
            logger.info(
                "task stream response: n_lc_msgs=%d total_len=%d content_preview=%r",
                len(lc_msgs),
                sum(len(p) for p in parts),
                "".join(parts)[:500],
            )
        else:
            # 普通对话 → agent 流式
            await _resolve_asset_urls_in_messages(
                _take_last(req.messages), enterprise_id=ctx.tenant_id,
            )
            lc_msgs = _map_messages(_take_last(req.messages))
            async with with_tenant_context(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                scopes=list(ctx.scopes),
            ):
                # 前端 UI 控制带外帧（需求二十三）：run_id → ui_* 工具入参。
                # 循环局部变量，天然按请求隔离；on_tool_end 弹出后判断成败
                ui_runs: dict[str, dict] = {}
                async for ev in agent.astream_events(
                    {"messages": lc_msgs},
                    config=agent_config,
                    version="v2",
                ):
                    event_type = ev.get("event")
                    meta = ev.get("metadata") or {}
                    # 后台 LLM 实例硬防线：token_plan_bg_llm（tags=
                    # ["other_agent"]）的一切事件（含 on_chat_model_stream）
                    # 一律丢弃——无论 lc_agent_name 判定如何，后台调用的
                    # token 永进不了值班员 SSE 流（astream_events v2 事件
                    # 顶层 tags = runnable 实例 tags + config tags 合并）
                    if "other_agent" in (ev.get("tags") or ()):
                        continue
                    is_main = meta.get("lc_agent_name") == "main_agent"

                    # 工具调用状态：仅渲染主 agent 挂载的 route_to_*（过滤
                    # inner agent 的 query_target_by_id 等噪音，让用户看到
                    # 的永远是「业务大步骤」而非「数据库查询细节」）
                    if (
                        event_type in ("on_tool_start", "on_tool_end", "on_tool_error")
                        and is_main
                    ):
                        tool_name = ev.get("name") or "unknown"
                        # run_id 是 LangGraph 一次 tool 调用的唯一标识，
                        # start/end/error 共享同一 run_id——前端按此 key 跟踪
                        # 并行多 tool 的独立状态切换
                        run_id = ev.get("run_id") or ""
                        if event_type == "on_tool_start":
                            status = {
                                "name": tool_name,
                                "label": label_for(tool_name),
                                "state": "start",
                                "run_id": run_id,
                            }
                        elif event_type == "on_tool_end":
                            status = {
                                "name": tool_name,
                                "label": label_for(tool_name),
                                "state": "end",
                                "run_id": run_id,
                            }
                        else:  # on_tool_error
                            err = ev.get("data") or {}
                            detail = err.get("error") or err
                            status = {
                                "name": tool_name,
                                "label": label_for(tool_name),
                                "state": "error",
                                "detail": str(detail)[:200],
                                "run_id": run_id,
                            }
                        yield (
                            f"data: {_stream_payload_with_tool_status(
                                chunk_id, created, model, status, first,
                                include_thinking_clear=(
                                    thinking_on and event_type == "on_tool_start"
                                ),
                            )}\n\n"
                        )
                        first = False
                        # 前端 UI 控制带外帧（需求二十三）：ui_* 工具成功结束时
                        # 追加一帧 delta.ui_action，前端 chat store 据此真正执行
                        # 面板操作。成败契约 = 工具返回文案是否 ⚠️ 开头（前端只认
                        # 白名单 action；帧不进 accumulated_parts / 持久化）
                        if event_type == "on_tool_start" and tool_name.startswith("ui_"):
                            ui_runs[run_id] = (ev.get("data") or {}).get("input") or {}
                        elif run_id in ui_runs:
                            # on_tool_end（成功判断）/ on_tool_error（直接丢弃）
                            args = ui_runs.pop(run_id)
                            raw_output = (ev.get("data") or {}).get("output")
                            # 真实 agent graph 中 output 是 ToolMessage（工具返回文本在
                            # .content）；裸 Runnable astream_events 下是 str——兼容两态
                            output_text = getattr(raw_output, "content", raw_output)
                            if (
                                event_type == "on_tool_end"
                                and isinstance(output_text, str)
                                and not output_text.startswith("⚠️")
                            ):
                                yield (
                                    f"data: {_stream_payload(
                                        chunk_id, created, model,
                                        {'content': '',
                                         'ui_action': _ui_action_payload(tool_name, args)},
                                        None)}\n\n"
                                )
                        continue

                    # thinking 协议：main agent 单次 model 调用结束（中间轮/最终轮分界）。
                    # output.tool_calls 非空 = 中间轮（本轮发起工具调用）→ 清空累计，
                    # 持久化 assistant_text 只含最终轮；空 = 最终轮 → 推 thinking:null
                    # 搬家信号（前端把 thinking 缓冲搬为正文）。守卫 thinking_sent > 0：
                    # 整个流未推过任何 thinking 增量时不发空搬家信号（防心跳噪音）。
                    if event_type == "on_chat_model_end" and is_main and thinking_on:
                        out = (ev.get("data") or {}).get("output")
                        tool_calls = getattr(out, "tool_calls", None) or []
                        if tool_calls:
                            accumulated_parts.clear()
                        elif thinking_sent > 0:
                            yield f"data: {_stream_payload(
                                chunk_id, created, model, {'thinking': None}, None)}\n\n"
                        continue

                    if event_type != "on_chat_model_stream":
                        continue
                    if not is_main:
                        continue
                    chunk = ev.get("data", {}).get("chunk")
                    if chunk is None:
                        continue
                    text = _extract_content(chunk)
                    if not text:
                        continue
                    accumulated_parts.append(text)
                    if first:
                        delta = {"role": "assistant"}
                        first = False
                    else:
                        delta = {}
                    if thinking_on:
                        # 同帧双发 content + thinking（同文本）：content 供 OpenWebUI /
                        # voice TTS 等只读 content 的标准客户端（零改动兼容），thinking
                        # 供本项目前端（优先消费 thinking、忽略同帧 content 防双显）
                        delta["content"] = text
                        remaining = THINKING_MAX_CHARS - thinking_sent
                        if remaining > 0:
                            piece = text[:remaining]
                            thinking_sent += len(piece)
                            delta["thinking"] = piece
                    else:
                        delta["content"] = text
                    yield f"data: {_stream_payload(chunk_id, created, model, delta, None)}\n\n"
    except TenantContextMissingError as e:
        # 系统级 bug：with_tenant_context 已包裹仍抛 → 上下文丢失
        stream_err = RuntimeError("internal context error")
        logger.exception(
            "[stream] tenant ctx missing after wrap (system bug): %s", e
        )
        yield _stream_error_chunk(
            chunk_id, created, model, first,
            RuntimeError("internal context error"),
        )
    except openai.APIError as e:
        stream_err = e
        logger.warning("stream_chat LLM error: %s", _openai_error_detail(e))
        yield _stream_error_chunk(chunk_id, created, model, first, e)
    except Exception as e:
        # 兜底：LangChain 偶尔会把底层异常包成自定义类型，仍走优雅收尾
        stream_err = e
        logger.exception("stream_chat unexpected error")
        yield _stream_error_chunk(chunk_id, created, model, first, e)

    # 后台异步持久化（fire-and-forget）：不阻塞 [DONE] 发送
    # 把会话索引 + 双写 chat_messages 全部丢到独立 task，流尾立即 yield stop + DONE
    # contextvar 在 create_task 时自动拷贝，tenant_id 透传到 repository 无问题
    user_text = content_to_text(req.messages[-1].content) if req.messages else ""
    assistant_text = "".join(accumulated_parts)
    # 轮次根 span（此处成功/LLM 错误路径均必经——except 转优雅收尾不 re-raise；
    # aclose 客户端断开路径 GeneratorExit 直接冒出不落此行，属半途而废轮，
    # 已记的工具 span 落 trace、根 span 缺席 = L1 轮未完语义，自然成立）
    _record_consult_root(
        trace_context.current_trace(), thread_id, user_text, assistant_text,
        ok=stream_err is None, error=stream_err,
        duration_ms=(time.monotonic() - t0) * 1000,
    )
    _track_bg_task(asyncio.create_task(_deferred_persist(
        agent=agent, thread_id=thread_id, ctx=ctx,
        user_text=user_text, assistant_text=assistant_text,
        user_asset_urls=user_asset_urls_snapshot,
    )))

    # 终止块
    yield f"data: {_stream_payload(chunk_id, created, model, {}, 'stop')}\n\n"
    yield "data: [DONE]\n\n"