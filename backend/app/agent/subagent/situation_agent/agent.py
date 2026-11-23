"""态势分析智能体（situation agent）——研判链 AI 文案层（原海防分析实例整体迁入）。

独立记忆：checkpointer=get_subagent_checkpointer("situation") + thread
"situation-auto"（无冒号铁律）——历轮研判矩阵与结论自累积，四段文案的
【轮间变化】【前兆预警】【预警抖动】三段对比取材自用。

consult 记忆注入（用户裁定）：每轮研判成功后把 (当轮材料 HumanMessage,
结论 AIMessage) 对注入海防咨询智能体记忆（maritime namespace +
maritime-auto thread，aupdate_state bridge 回写同范式）——消息格式与旧
分析实例直接写入的完全一致（[当轮研判 ts] 矩阵 + 结论 JSON），存量 Redis
记忆无缝衔接；降级轮不注入（防坏输出污染 consult 记忆）。

降级铁律：ainvoke_situation_agent 任何异常（构建/LLM/超时/校验失败）→
返回 None（不抛），调用方走模板降级，card 必推。tools=[] 确定性快路径；
只产 card 的**文案层**（headline 标题 + synthesis_text 综合分析），
score/level/position 等数据字段由算子确定性生成，prompt 铁律禁止编造。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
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
    model_node_name,
    prune_thread_memory,
    propagate_tenant_context_from_config,
)
from app.agent.subagent.situation_agent.prompts import SITUATION_AGENT_SYSTEM_PROMPT
from app.agent.subagent.situation_agent.schemas import AnalysisCardText
from app.core.config import settings
from app.core.time import now_bj_aware
from app.trace import recorder

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
SITUATION_AGENT_THREAD_ID = "situation-auto"

# 矩阵摘要最多列出的目标数（防 N 大撑爆 prompt / 回写消息）
_MATRIX_MAX_LINES = 200

# 注入 consult 的墙钟上限（aupdate_state 常规毫秒级；防 Redis 抖动拖慢研判轮）
_CONSULT_WRITEBACK_TIMEOUT_SEC = 10.0

# 进程级单例 + 共享构建锁（照抄 rag_search/agent.py 双检范式）
_agent = None
_build_lock = asyncio.Lock()


async def get_situation_agent():
    """单例：pydantic 契约（schema 进 prompt + 输出校验），专供 analyze_node。
    构建失败 raise → ainvoke_situation_agent 捕获走模板降级。"""
    global _agent
    if _agent is not None:
        return _agent
    async with _build_lock:
        if _agent is not None:
            return _agent
        try:
            checkpointer = await get_subagent_checkpointer("situation")
            _agent = create_agent(
                model=get_llm_no_thinking(),
                tools=[],
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="situation_agent",
                system_prompt=SITUATION_AGENT_SYSTEM_PROMPT,
            )
            logger.info(
                "[situation-agent] situation_agent built (checkpointer=%s)",
                "enabled" if checkpointer is not None else "none",
            )
        except Exception:
            logger.exception("[situation-agent] 构建失败（本轮降级，下次重建）")
            raise
    return _agent


def reset_situation_agent() -> None:
    """测试用：重置单例。"""
    global _agent
    _agent = None


def _agent_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。"""
    return {
        "configurable": {
            "thread_id": SITUATION_AGENT_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 8,
    }


def _matrix_lines(matrix: dict) -> str:
    lines = []
    # sorted是从小到大排序
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threatIndex", 0.0))[:_MATRIX_MAX_LINES]:
        status = "" if m.get("status") == "ok" else "（研判降级）"
        amb = "（意图待定）" if m.get("ambiguous") else ""
        lines.append(
            f"- {tid}（{m.get('iff', 'unknown')}）{m.get('typeLabel')}："
            f"{m.get('intentLabel')}{amb}（置信 {float(m.get('confidence') or 0):.2f}）/ "
            f"威胁指数 {m.get('threatIndex', 0.0):.2f}（{m.get('threatLevelLabel')}）/ "
            f"@{m.get('zone')} {m.get('maneuver')} CPA {m.get('cpa', 0.0):.0f}m "
            f"TCPA {m.get('tcpa', 0.0):.0f}s{status}"
        )
    hidden = len(matrix) - min(len(matrix), _MATRIX_MAX_LINES)
    if hidden > 0:
        lines.append(f"（仅列前 {_MATRIX_MAX_LINES}，余 {hidden} 略）")
    return "\n".join(lines)


def _build_analysis_md(parsed: dict, matrix: dict, synthesis: dict) -> str:
    """由结构化字段 + 矩阵代码拼装 markdown（不让 LLM 输出双格式，拼装面小）。
    标题即 AI headline（与卡片一致）；降级路径 _fallback_analysis_md 用模板标题，
    两路径结构对齐，回写主控记忆格式统一。"""
    lines = [
        f"**{parsed.get('headline', '')}**",
        "",
        parsed.get("synthesis_text", ""),
        "",
        f"全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
        f"处置顺序：" + " > ".join(synthesis.get("priorityOrder") or []),
        "",
        "目标研判矩阵：",
    ]
    lines.extend(_matrix_lines(matrix).splitlines())
    return "\n".join(lines)


def _parse_card_text(text: str) -> AnalysisCardText | None:
    """LLM 文本 → AnalysisCardText（pydantic 校验）；失败返 None（模板降级）。
    防御：剥 markdown 围栏 → json.loads → 正则回退提取首个 {...} →
    model_validate（空 headline 等违反 schema 一律拒绝）。"""
    if not text:
        return None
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
        return None
    try:
        return AnalysisCardText.model_validate(obj)
    except ValidationError:
        return None


async def _writeback_to_consult(user_text: str, ai_text: str) -> None:
    """研判结论注入海防咨询智能体记忆（用户裁定，bridge 回写主控同范式）。

    消息对 (当轮材料 Human, LLM 原始结论 AI) 经 consult 实例 aupdate_state
    写入 maritime-auto thread——写入格式与旧分析实例直接 ainvoke 留下的完全
    一致，存量记忆无缝衔接；消息无 tool_calls → 路由 END 干净态。注入后
    滑窗裁剪 maritime-auto。consult 引用走函数内延迟 import 断耦合
    （maritime.agent 顶层不得回指本包，防 graph→本包→maritime.agent→
    tool.maritime→assembly 链上成环）。任何失败仅 WARN——研判已成功、
    card 已推，注入只是 consult 记忆增强，绝不反向阻塞研判返回。
    """
    try:
        # 延迟 import：MARITIME_AGENT_THREAD_ID 单一真相源在 consult 包
        from app.agent.subagent.maritime.agent import (
            MARITIME_AGENT_THREAD_ID,
            get_maritime_consult_agent,
        )

        consult = await get_maritime_consult_agent()
        config = {
            "configurable": {
                "thread_id": MARITIME_AGENT_THREAD_ID,
                "tenant_id": settings.tracks_system_tenant_id,
                "user_id": settings.tracks_system_user_id,
                "scopes": [],
            },
            "recursion_limit": 8,
        }
        await asyncio.wait_for(
            consult.aupdate_state(
                config,
                {"messages": [
                    HumanMessage(content=user_text),
                    AIMessage(content=ai_text),
                ]},
                as_node=model_node_name(consult),
            ),
            timeout=_CONSULT_WRITEBACK_TIMEOUT_SEC,
        )
        await prune_thread_memory(consult, MARITIME_AGENT_THREAD_ID)
        logger.info("[situation-agent] 研判结论已注入 consult 记忆（%s）",
                    MARITIME_AGENT_THREAD_ID)
    except Exception:  # noqa: BLE001 —— 注入是记忆增强，失败绝不阻断研判
        logger.warning("[situation-agent] 注入 consult 记忆失败（研判不受影响）",
                       exc_info=True)


async def ainvoke_situation_agent(
    matrix: dict,
    synthesis: dict,
) -> dict | None:
    """当轮分析：矩阵 + 综合算子结果 → {headline, synthesis_text, analysis_md}。

    智能体只产 headline 标题与四段结构 AI 研判文案（全局威胁等级由态势综合
    算子 globalThreatLevel 确定性承载）。【轮间变化】【前兆预警】【预警抖动】
    三段由智能体凭自身 checkpoint 对话记忆（situation-auto thread 历史消息
    中的历轮矩阵与研判结论）与当轮态势对比产出；记忆中无历史（首轮/Redis
    故障无 checkpointer）时按 prompt 铁律只输出【全局态势】段，自然降级。
    成功轮额外把 (user 原文, LLM 原始输出) 对注入 consult 记忆（见
    _writeback_to_consult）。任何异常（构建/LLM/超时/结构化失败）→ None
    （不抛），调用方 headline 走模板降级、aiAssess 置 None，card 必推。
    """
    ts = now_bj_aware().strftime("%H:%M:%S")
    user = (
        f"[当轮研判 {ts}]\n"
        f"态势算子：全局威胁等级「{synthesis.get('globalLevelLabel', '低')}」，"
        f"{synthesis.get('mainAttackText', '')}\n"
        f"目标研判矩阵：\n{_matrix_lines(matrix)}\n"
        "请结合历史推送态势输出本轮标题与四段结构分析 JSON。"
    )
    t0 = time.perf_counter()

    def _record(ok: bool, response: dict | None = None, error: str | None = None) -> None:
        """L1 树「Ⅲ 态势分析智能体」节点 span（name 与 STAGE_LABELS 阶段名
        对齐；record 永不抛，与本函数「任何异常返 None」降级铁律正交）。"""
        recorder.record_span(
            interface="situation_agent", name="态势分析智能体", agent="research",
            stage_no=3, ok=ok,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"矩阵 {len(matrix)} 目标",
            output_summary=response.get("headline") if response else None,
            request={"user_prompt": user},
            response=response, error=error,
        )

    try:
        agent = await get_situation_agent()
        config = _agent_config()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_agent_timeout_sec,
            )
    except Exception as e:  # noqa: BLE001 —— 降级铁律：任何异常返 None 不抛
        logger.warning("[situation-agent] 分析降级（无 AI 文案，模板兜底）", exc_info=True)
        _record(False, error=f"invoke failed: {type(e).__name__}: {e}")
        return None

    raw_ai_text = last_ai_text(final)
    sr = _parse_card_text(raw_ai_text)
    if sr is None:
        logger.warning("[situation-agent] 输出未过 AnalysisCardText 校验，降级（无 AI 文案，模板兜底）")
        _record(False, error="输出未过 AnalysisCardText 校验（模板降级）")
        return None
    parsed = {
        "headline": sr.headline.strip()[:60],
        # 四段预算 200 字 + 4 个段标签与换行余量（防极端长文拖慢推送链）
        "synthesis_text": sr.synthesis_text.strip()[:240],
    }
    parsed["analysis_md"] = _build_analysis_md(parsed, matrix, synthesis)
    _record(True, response={"headline": parsed["headline"],
                            "synthesis_text": parsed["synthesis_text"]})
    # consult 记忆增强（失败仅 WARN）+ 自身记忆滑窗
    await _writeback_to_consult(user, raw_ai_text)
    await prune_thread_memory(agent, SITUATION_AGENT_THREAD_ID)
    return parsed
