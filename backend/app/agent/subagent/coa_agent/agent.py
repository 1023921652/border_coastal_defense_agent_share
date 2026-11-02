"""方案生成智能体（coa agent）——常驻记忆型单实例，结构化输出版。

- thread=coa-auto（无冒号铁律）+ checkpointer namespace "coa_agent"：
  历次处置方案沉淀在同一 thread，同类目标处置沿革可参考（参谋席记忆）
- 工具：generate_coa（确定性方案算子，返回结构化底稿 JSON，必调）
- 调用期动态数据（战术库 + 知识库）经 user 消息注入（system_prompt 静态，
  单例懒加载不重建；效果等同系统提示词注入）
- 输出解析：LLM 最终输出 JSON（CoaStructuredOutput 契约）→ 剥围栏→loads→
  正则提块→model_validate（maritime _parse_card_text 范式）；解析失败降级
  返回 (原始文本, None)——md 保底叙述，前端降级 md-only
- 记忆滑窗：按完整轮删最老消息（实现精简自 maritime/agent.py::_prune_memory，
  轮边界语义与其一致：Human 起、下一 Human 前，覆盖 tool_call 轮）
- 降级铁律：invoke_coa_agent 失败（构建/LLM/超时/空输出）抛 CoaAgentError，
  由 service 层转 ⚠️ 文案与 error 帧（generate_and_dispatch 永不抛）
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional, Tuple

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, RemoveMessage

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.subagent.coa_agent.prompts import COA_AGENT_SYSTEM_PROMPT
from app.agent.subagent.coa_agent.schemas import CoaStructuredOutput
from app.agent.subagent.coa_agent.tactics import format_tactics_md
from app.agent.subagent.coa_agent.tools import generate_coa
from app.core.config import settings

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
COA_AGENT_THREAD_ID = "coa-auto"

_agent = None
_build_lock = asyncio.Lock()


async def _build_coa_agent():
    checkpointer = await get_subagent_checkpointer("coa_agent")
    agent = create_agent(
        model=get_llm(),
        tools=[generate_coa],
        middleware=[
            ToolErrorMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ModelRetryMiddleware(),
        ],
        checkpointer=checkpointer,
        name="coa_agent",
        system_prompt=COA_AGENT_SYSTEM_PROMPT,
    )
    logger.info(
        "[coa-agent] coa_agent built (checkpointer=%s)",
        "enabled" if checkpointer is not None else "none",
    )
    return agent


async def get_coa_agent():
    """懒加载双检锁单例。构建失败 raise → service 层转 ⚠️。"""
    global _agent
    if _agent is not None:
        return _agent
    async with _build_lock:
        if _agent is not None:
            return _agent
        try:
            _agent = await _build_coa_agent()
        except Exception:
            logger.exception("[coa-agent] 构建失败（本次转 ⚠️，下次重建）")
            raise
    return _agent


def reset_coa_agent() -> None:
    """测试用：重置单例。"""
    global _agent
    _agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。"""
    return {
        "configurable": {
            "thread_id": COA_AGENT_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 8,
    }


def _model_node_name(agent: Any) -> str:
    """探测 create_agent 编译图的模型节点名（langchain v1 主线 "model"，旧版
    "agent"）；探测失败回退 "model"。（语义同 maritime/agent.py）"""
    try:
        names = set(agent.get_graph(xray=True).nodes.keys())
    except Exception:
        return "model"
    for cand in ("model", "agent"):
        if cand in names:
            return cand
    return "model"


def _last_ai_text(final: dict) -> str:
    msgs = final.get("messages") or []
    content = msgs[-1].content if msgs else ""
    return content if isinstance(content, str) else ""


async def _prune_memory(agent) -> None:
    """thread 记忆滑窗：按完整轮删最老消息（精简自 maritime/agent.py，轮边界
    语义一致——拆开删会留孤儿 tool_call 炸后续调用）。失败仅 WARN。"""
    try:
        config = _agent_config()
        snap = await agent.aget_state(config)
        msgs = list(snap.values.get("messages") or [])
        limit = settings.coa_agent_memory_max_messages
        if len(msgs) <= limit:
            return
        removes: list[RemoveMessage] = []
        budget = len(msgs) - limit
        i = 0
        while i < len(msgs) and budget > 0:
            if isinstance(msgs[i], HumanMessage):
                j = i + 1
                while j < len(msgs) and not isinstance(msgs[j], HumanMessage):
                    j += 1
                turn = msgs[i:j]
                removes.extend(RemoveMessage(id=m.id) for m in turn if m.id)
                budget -= len(turn)
                i = j
            else:
                i += 1
        if removes:
            await agent.aupdate_state(
                config, {"messages": removes}, as_node=_model_node_name(agent)
            )
            logger.info("[coa-agent] 记忆滑窗：删除 %d 条旧消息", len(removes))
    except Exception:
        logger.warning("[coa-agent] 记忆滑窗裁剪失败（忽略）", exc_info=True)


_FENCE_RE = re.compile(r"```(?:json)?\s*(.+?)```", re.DOTALL)
_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_structured(text: str) -> Optional[CoaStructuredOutput]:
    """LLM 输出 → 契约对象（maritime _parse_card_text 范式降级链）。

    剥围栏 → json.loads → 失败后正则提取首个大括号块再 loads →
    CoaStructuredOutput.model_validate；任何失败返 None（调用方降级 md-only）。
    """
    stripped = text.strip()
    m = _FENCE_RE.search(stripped)
    candidate = m.group(1).strip() if m else stripped
    try:
        obj = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        m2 = _OBJ_RE.search(stripped)
        if not m2:
            return None
        try:
            obj = json.loads(m2.group(0))
        except (json.JSONDecodeError, ValueError):
            return None
    if not isinstance(obj, dict):
        return None
    try:
        return CoaStructuredOutput.model_validate(obj)
    except Exception:  # noqa: BLE001 —— 契约校验失败同解析失败降级
        return None


async def invoke_coa_agent(
    situation_md: str, knowledge_md: str = ""
) -> Tuple[str, Optional[dict]]:
    """态势摘要 → (方案综述 md, 结构化方案 dict | None)。

    user 消息组装：战术库（静态）+ 知识库（实时参数，弹药量需最新）+ 态势摘要。
    结构化解析失败降级 (原始文本, None)——md 保底叙述，前端 md-only；
    失败（构建/LLM/超时/空输出）抛 CoaAgentError；成功后走记忆滑窗。
    """
    # 战术格式化
    parts = [format_tactics_md()]
    if knowledge_md:
        parts.append(knowledge_md)
    parts.append(situation_md)
    user_content = "\n\n".join(parts)
    try:
        agent = await get_coa_agent()
        config = _agent_config()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user_content)]}, config=config
                ),
                timeout=settings.coa_agent_timeout_sec,
            )
    except Exception as e:
        raise CoaAgentError(f"invoke failed: {type(e).__name__}: {e}", cause=e) from e
    text = _last_ai_text(final).strip()
    if not text:
        raise CoaAgentError("invoke returned empty answer")
    # thread 记忆滑窗：按完整轮删最老消息
    await _prune_memory(agent)
    parsed = _parse_structured(text)
    if parsed is None:
        logger.warning("[coa-agent] 结构化输出解析失败（降级 md-only）")
        return text, None
    return parsed.overview or text, parsed.model_dump()
