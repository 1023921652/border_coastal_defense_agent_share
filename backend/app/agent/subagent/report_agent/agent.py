"""文书与报告生成智能体（report agent）——一次性无记忆单实例。

与 coa_agent 的差异（任务终结链路语义决定）：
- **无 checkpointer**：每份简报的完整上下文（执行日志 + 处置指令）已随
  调用注入单条 HumanMessage，无跨次记忆诉求，不占 checkpoint 存储
- **无工具**：纯文书生成，无算子/知识库调用（材料由 service 层备齐）
- 模型禁 thinking（get_llm_no_thinking）：token_plan 下提速，缓解 120s 超时压力
- 输出纯 markdown 文本（无结构化 JSON 契约——指挥端直读渲染）
- 降级铁律：ainvoke_report_agent 失败（构建/LLM/超时/空输出）抛
  ReportAgentError，由 service 层转 error 帧（generate_and_dispatch 永不抛）
"""
from __future__ import annotations

import asyncio
import logging

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage

from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.report_agent.exceptions import ReportAgentError
from app.agent.subagent.report_agent.prompts import (
    REPORT_AGENT_NAME,
    REPORT_AGENT_SYSTEM_PROMPT,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

_agent = None
_build_lock = asyncio.Lock()


async def _build_report_agent():
    agent = create_agent(
        model=get_llm_no_thinking(),
        tools=[],
        middleware=[
            ToolErrorMiddleware(),
            ModelCallLimitMiddleware(),
            OrphanToolCallSanitizerMiddleware(),
            ModelRetryMiddleware(),
        ],
        name=REPORT_AGENT_NAME,
        system_prompt=REPORT_AGENT_SYSTEM_PROMPT,
    )
    logger.info("[report-agent] report_agent built (one-shot, no checkpointer)")
    return agent


async def get_report_agent():
    """懒加载双检锁单例。构建失败 raise → service 层转 error 帧。"""
    global _agent
    if _agent is not None:
        return _agent
    async with _build_lock:
        if _agent is not None:
            return _agent
        try:
            _agent = await _build_report_agent()
        except Exception:
            logger.exception("[report-agent] 构建失败（本次转 error 帧，下次重建）")
            raise
    return _agent


def reset_report_agent() -> None:
    """测试用：重置单例。"""
    global _agent
    _agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建（无 checkpointer，thread_id
    仅作 trace 标识，无持久化语义）。"""
    return {
        "configurable": {
            "thread_id": "report-once",
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 4,
    }


async def ainvoke_report_agent(
    situation_md: str,
    structured_md: str | None,
    override_md: str | None,
    tracks_md: str,
) -> str:
    """关联态势卡 + 双版处置方案并列 + 目标历史航迹 → 任务简报 markdown。

    单条 HumanMessage 四段注入（接口文档 V1.0 6.3：指控任务终结时以任务
    id 取回的全部三样材料并列——复盘须能对比系统初稿与指挥员定稿差异）：
    - situation_md：态势卡序列化（service 层 `_situation_card_md`，含
      headline/targets 表/综合研判）
    - structured_md：系统生成初稿（coa_agent/render.format_plan 序列化，
      缺失传 None → 注入「（无系统方案记录）」）
    - override_md：指挥员修改定稿（同上序列化，缺失传 None → 注入
      「（方案未经指挥员修改，以系统生成版为定稿）」）
    - tracks_md：航迹材料（service 层经 c2.aget_target_history 取材序列化）
    LLM 纯文本输出直返；失败（构建/LLM/超时/空输出）抛 ReportAgentError。
    """
    structured_section = (
        structured_md if structured_md is not None else "（无系统方案记录）"
    )
    override_section = (
        override_md
        if override_md is not None
        else "（方案未经指挥员修改，以系统生成版为定稿）"
    )
    user_content = (
        f"【关联态势卡】\n{situation_md}\n\n"
        f"【处置方案（系统生成初稿）】\n{structured_section}\n\n"
        f"【处置方案（指挥员修改定稿）】\n{override_section}\n\n"
        f"【目标历史航迹】\n{tracks_md}"
    )
    try:
        agent = await get_report_agent()
        config = _agent_config()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user_content)]}, config=config
                ),
                timeout=settings.report_agent_timeout_sec,
            )
    except Exception as e:
        raise ReportAgentError(
            f"invoke failed: {type(e).__name__}: {e}", cause=e
        ) from e
    msgs = final.get("messages") or []
    content = msgs[-1].content if msgs else ""
    text = content if isinstance(content, str) else ""
    text = text.strip()
    if not text:
        raise ReportAgentError("invoke returned empty answer")
    return text
