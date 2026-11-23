"""海防智能体（maritime consult agent）——值班员咨询实例。

研判链 AI 文案层已拆至 situation_agent 包（态势分析智能体，独立
checkpoint）；本模块只剩咨询实例：自然语言作答，挂内部工具
refresh_maritime_assessment（按时间窗最新航迹重跑三算子的只读快照）。

记忆来源（maritime-auto thread）：①咨询自身问答；②态势分析智能体每轮
研判成功后注入的 (当轮材料 Human, 结论 AI) 消息对（bridge 回写主控同
范式，格式与旧分析实例直接写入的一致）——consult 凭历轮研判记忆作答。
system_prompt 静态注入不进 checkpoint。

记忆滑窗（consult 成功后触发）：thread 消息数超
maritime_agent_memory_max_messages 时按**完整轮**删最老消息（_shared.
prune_thread_memory 同源实现；失败仅 WARN，记忆多留几条无害）。

降级铁律：consult_maritime_agent 失败抛 MaritimeError 由 @tool 层转 ⚠️。
"""
from __future__ import annotations

import asyncio
import logging

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import (
    last_ai_text,
    prune_thread_memory,
    propagate_tenant_context_from_config,
)
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.tool.maritime import refresh_maritime_assessment
from app.core.config import settings

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）。
# consult 记忆 thread：写入方=consult 自身问答 + situation_agent 每轮研判注入
MARITIME_AGENT_THREAD_ID = "maritime-auto"

MARITIME_CONSULT_SYSTEM_PROMPT = """你是边海防指控平台的海防智能体（值班咨询员），为值班员解答海防态势相关问题。

记忆使用：你的历史消息是历轮自动研判记录（含目标意图/威胁/等级、触发原因与研判卡片文案）与过往咨询问答——凭这些跨轮记忆作答，重点是目标威胁演变趋势、重复异常事件、历史研判结论。

工具使用：refresh_maritime_assessment 可获取**当前最新**多目标研判快照（重跑三算子）。
- 问题涉当前实时态势（「现在什么情况」「最新威胁」），或记忆可能过时/不足时，先调它再综合作答
- 涉及历史趋势/演变的问题直接凭记忆作答即可，不必重跑

作答铁律：
- 用自然语言直接作答，禁止输出 JSON、markdown 围栏或任何结构化格式包装
- 涉及 score/level/position 等数据时以工具结果或记忆中的研判记录为准，禁止编造；两者都没有的直说"暂无记录"，禁止臆测
- 简洁专业，一般不超过 5 句；引用目标编号（如 T-17），数字优先于形容词"""


# 进程级单例 + 共享构建锁（照抄 rag_search/agent.py 双检范式）
_consult_agent = None
_build_lock = asyncio.Lock()


async def _build_maritime_agent(
    system_prompt: str, name: str, tools=(), model=None
):
    """构建工厂：checkpointer namespace=subagent:maritime + thread=maritime-auto
    ——与 situation_agent 注入目标同源（consult 记忆互通的结构基础）。"""
    checkpointer = await get_subagent_checkpointer("maritime")
    agent = create_agent(
        model=model or get_llm_no_thinking(),
        tools=list(tools),  # 咨询实例挂最新态势工具
        middleware=[
            ToolErrorMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ModelRetryMiddleware(),
        ],
        checkpointer=checkpointer,
        name=name,
        system_prompt=system_prompt,
    )
    logger.info(
        "[maritime-agent] %s built (tools=%d, checkpointer=%s)",
        name,
        len(tools),
        "enabled" if checkpointer is not None else "none",
    )
    return agent


async def get_maritime_consult_agent():
    """咨询/多功能实例：自然语言作答 + 最新态势工具（refresh_maritime_assessment）。"""
    global _consult_agent
    if _consult_agent is not None:
        return _consult_agent
    async with _build_lock:
        if _consult_agent is not None:
            return _consult_agent
        try:
            _consult_agent = await _build_maritime_agent(
                MARITIME_CONSULT_SYSTEM_PROMPT, "maritime_consult_agent",
                tools=(refresh_maritime_assessment,),
            )
        except Exception:
            logger.exception("[maritime-agent] 咨询实例构建失败")
            raise
    return _consult_agent


def reset_maritime_agent() -> None:
    """测试用：重置咨询单例。"""
    global _consult_agent
    _consult_agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。"""
    return {
        "configurable": {
            "thread_id": MARITIME_AGENT_THREAD_ID,
            # 应该不起作用，会使用上下文中的租户和用户
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 8,
    }


async def consult_maritime_agent(question: str) -> str:
    """值班员咨询：咨询实例自然语言作答，同 thread（maritime-auto）凭历轮
    研判记忆（自身问答 + situation_agent 注入）回答，不重跑算子。失败抛
    MaritimeError（@tool 层转 ⚠️）。成功后走记忆滑窗。"""
    config = _agent_config()
    user = (f"值班员咨询：{question}\n")
    try:
        agent = await get_maritime_consult_agent()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_agent_consult_timeout_sec,
            )
    except Exception as e:
        raise MaritimeError(f"consult failed: {type(e).__name__}: {e}") from e
    text = last_ai_text(final).strip()
    if not text:
        raise MaritimeError("consult returned empty answer")
    await prune_thread_memory(agent, MARITIME_AGENT_THREAD_ID)
    return text
