"""方案生成智能体（plan agent）——跨次方案推演记忆单实例。

记忆（situation_agent 同范式）：
- **checkpointer=get_subagent_checkpointer("plan") + thread "plan-auto"**：
  历轮八段材料与方案 JSON 自累积——同/相近目标集再次生成时保持装备分配
  与梯次策略连贯；工厂返 None（subagent_checkpointer_enabled=False /
  Redis 故障）→ 无状态照常跑（方案照出，无连贯性参考），单例照常缓存
- **成功轮滑窗**：prune_thread_memory 按完整轮删最老（limit=
  coa_agent_memory_max_messages=12 ≈ 6 轮 Human+AI 对）；失败轮不裁剪
- **无工具**：材料由 service 层备齐（含意图/威胁算子结果），纯决策生成
- 模型禁 thinking（get_llm_no_thinking）：token_plan 下提速，缓解墙钟压力
- **结构化输出**：AgentPlanOutput pydantic 契约（schema 嵌 prompt + 剥围栏
  + json.loads + model_validate 整包拒绝）；勿用 ToolStrategy（token_plan
  下 tool_choice=required 挂死）
- 降级铁律：ainvoke_plan_agent 失败（构建/LLM/超时/校验拒）抛
  PlanAgentError，由 service 层回退纯算子链（用户裁定：方案必达）
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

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
    propagate_tenant_context_from_config,
    prune_thread_memory,
)
from app.agent.subagent.coa_agent.exceptions import PlanAgentError
from app.agent.subagent.coa_agent.prompts import (
    PLAN_AGENT_NAME,
    PLAN_AGENT_SYSTEM_PROMPT,
    PLAN_TEXT_AGENT_NAME,
    PLAN_TEXT_SYSTEM_PROMPT,
)
from app.agent.subagent.coa_agent.schemas import AgentPlanOutput, PlanTextSummaries
from app.core.config import settings

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
PLAN_AGENT_THREAD_ID = "plan-auto"
PLAN_TEXT_THREAD_ID = "plan-text-once"

_agent = None
_build_lock = asyncio.Lock()

# 同 thread checkpoint 串行写锁：LangGraph 同 thread 并发 ainvoke 存在写
# 交错风险，LLM 路径仅人工触发（admin 带指令/约束 + 值班员对话；自动链
# 恒空串走算子不进 LLM）——低频场景排队代价可忽略，串行消除并发风险
_invoke_lock = asyncio.Lock()


async def _build_plan_agent():
    checkpointer = await get_subagent_checkpointer("plan")
    agent = create_agent(
        model=get_llm_no_thinking(),
        tools=[],
        middleware=[
            ToolErrorMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ModelRetryMiddleware(),
        ],
        checkpointer=checkpointer,
        name=PLAN_AGENT_NAME,
        system_prompt=PLAN_AGENT_SYSTEM_PROMPT,
    )
    logger.info(
        "[plan-agent] plan_agent built (structured, checkpointer=%s)",
        "enabled" if checkpointer is not None else "none",
    )
    return agent


async def get_plan_agent():
    """懒加载双检锁单例。构建失败 raise → service 层回退算子链。"""
    global _agent
    if _agent is not None:
        return _agent
    async with _build_lock:
        if _agent is not None:
            return _agent
        try:
            _agent = await _build_plan_agent()
        except Exception:
            logger.exception("[plan-agent] 构建失败（本次回退算子链，下次重建）")
            raise
    return _agent


def reset_plan_agent() -> None:
    """测试用：重置单例。"""
    global _agent
    _agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。thread_id=plan-auto 有
    checkpoint 持久化语义（无 checkpointer 时仅作 trace 标识）。"""
    return {
        "configurable": {
            "thread_id": PLAN_AGENT_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 4,
    }


def _parse_plan_output(text: str) -> AgentPlanOutput:
    """LLM 文本 → AgentPlanOutput（整包校验，失败抛 PlanAgentError）。

    防御链：剥 markdown 围栏 → json.loads → 正则回退提取首个 {...} →
    model_validate（缺键/越界/空 targetPlans 一律整包拒绝——残缺方案不
    部分采纳，直接回退算子链）。
    """
    if not text or not text.strip():
        raise PlanAgentError("invoke returned empty answer")
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    obj = None
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        m2 = re.search(r"\{.*\}", s, re.DOTALL)
        if m2:
            try:
                obj = json.loads(m2.group(0))
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        raise PlanAgentError("output is not a JSON object")
    try:
        return AgentPlanOutput.model_validate(obj)
    except ValidationError as e:
        raise PlanAgentError(f"output failed AgentPlanOutput validation: {e}") from e


async def ainvoke_plan_agent(material_md: str) -> AgentPlanOutput:
    """八段材料 md → AgentPlanOutput 结构化方案（失败抛 PlanAgentError）。

    超时复用 coa_agent_timeout_sec（墙钟 ≥ LLM 单请求超时 120s，包长
    JSON 输出；旧 LLM 链遗留配置语义完全契合，单一真相源不新增项）。
    全程持 _invoke_lock 串行（ainvoke / prune 均写 checkpoint，见模块
    docstring）；成功轮返回前滑窗裁剪记忆（失败轮不裁——超窗由下次
    成功轮兜底）。
    """
    try:
        agent = await get_plan_agent()
        config = _agent_config()
        async with _invoke_lock, propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=material_md)]}, config=config
                ),
                timeout=settings.coa_agent_timeout_sec,
            )
            parsed = _parse_plan_output(last_ai_text(final))
            await prune_thread_memory(
                agent, PLAN_AGENT_THREAD_ID,
                limit=settings.coa_agent_memory_max_messages,
            )
    except PlanAgentError:
        raise
    except Exception as e:  # noqa: BLE001 —— 统一转 PlanAgentError（service 回退算子）
        raise PlanAgentError(
            f"invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e
    return parsed


# ============ 快速路径 planText 总结（一次性实例，无记忆） ============

_plan_text_agent = None
_plan_text_build_lock = asyncio.Lock()


async def _build_plan_text_agent():
    """一次性总结实例：**无 checkpointer**（report_agent 范式）。

    快速路径含高频自动推送（逐目标威胁上跳触发），若共享 plan-auto
    thread 记忆会被总结轮冲刷——完整链的推演连贯性记忆必须隔离。
    """
    agent = create_agent(
        model=get_llm_no_thinking(),
        tools=[],
        middleware=[
            ToolErrorMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ModelRetryMiddleware(),
        ],
        name=PLAN_TEXT_AGENT_NAME,
        system_prompt=PLAN_TEXT_SYSTEM_PROMPT,
    )
    logger.info("[plan-text-agent] plan_text_agent built (one-shot, no memory)")
    return agent


async def get_plan_text_agent():
    """懒加载双检锁单例。构建失败 raise → service 层回退模板渲染。"""
    global _plan_text_agent
    if _plan_text_agent is not None:
        return _plan_text_agent
    async with _plan_text_build_lock:
        if _plan_text_agent is not None:
            return _plan_text_agent
        try:
            _plan_text_agent = await _build_plan_text_agent()
        except Exception:
            logger.exception("[plan-text-agent] 构建失败（本次回退模板渲染，下次重建）")
            raise
    return _plan_text_agent


def reset_plan_text_agent() -> None:
    """测试用：重置单例。"""
    global _plan_text_agent
    _plan_text_agent = None


def _parse_plan_text_output(text: str) -> PlanTextSummaries:
    """LLM 文本 → PlanTextSummaries（整包校验，失败抛 PlanAgentError）。

    防御链与 _parse_plan_output 同范式：剥围栏 → json.loads → 正则回退 →
    model_validate（key/planText 缺失或越界一律整包拒绝——service 层按
    逐任务粒度回退模板渲染，残缺不部分采纳）。
    """
    if not text or not text.strip():
        raise PlanAgentError("plan-text invoke returned empty answer")
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    obj = None
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        m2 = re.search(r"\{.*\}", s, re.DOTALL)
        if m2:
            try:
                obj = json.loads(m2.group(0))
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        raise PlanAgentError("plan-text output is not a JSON object")
    try:
        return PlanTextSummaries.model_validate(obj)
    except ValidationError as e:
        raise PlanAgentError(
            f"plan-text output failed PlanTextSummaries validation: {e}"
        ) from e


async def ainvoke_plan_texts(material_md: str) -> PlanTextSummaries:
    """任务清单+研判材料 md → 逐任务 planText 总结（失败抛 PlanAgentError）。

    限时 coa_plan_text_timeout_sec（远小于完整链墙钟——快速路径定位）；
    无 checkpointer 无记忆语义，不持 _invoke_lock（无并发写 checkpoint
    风险，自动推送多目标上跳可并行总结）。
    """
    config = {
        "configurable": {
            "thread_id": PLAN_TEXT_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 4,
    }
    try:
        agent = await get_plan_text_agent()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=material_md)]}, config=config
                ),
                timeout=settings.coa_plan_text_timeout_sec,
            )
            return _parse_plan_text_output(last_ai_text(final))
    except PlanAgentError:
        raise
    except Exception as e:  # noqa: BLE001 —— 统一转 PlanAgentError（service 回退模板）
        raise PlanAgentError(
            f"plan-text invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e
