"""海防智能体（maritime analyst）——图内 analyze 节点的 LLM agent。

与主控同方式创建（create_agent），但作为海防研判 StateGraph 的一个节点执行：
- 独立 checkpointer（subagent:maritime namespace，thread=maritime-auto），
  跨轮记忆研判历史 → 分析可体现趋势（"T-17 连续三轮威胁攀升"）与重复事件
- tools=[]（当前无工具，未来挂海防业务工具时在此扩展）
- 只负责 card 的**分析文案层**（headline / synthesis_text / reason_polish）；
  score/level/position 等数据字段由算子确定性生成，prompt 铁律禁止编造

记忆滑窗：thread 消息数超 maritime_analyst_memory_max_messages 时，
aupdate_state + RemoveMessage 成对删最老 Human/AI 轮对（失败仅 WARN，
记忆多留几条无害）。consult 咨询与自动研判共用同一 thread——共享记忆。

降级铁律：ainvoke_analyst 任何异常 → 返回 None（不抛），调用方走模板降级，
card 必推。consult_analyst 失败抛 MaritimeError 由 @tool 层转 ⚠️。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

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
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.core.config import settings
from app.core.time import now_bj_aware

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
ANALYST_THREAD_ID = "maritime-auto"

# 矩阵摘要最多列出的目标数（防 N 大撑爆 prompt / 回写消息）
_MATRIX_MAX_LINES = 8

ANALYST_SYSTEM_PROMPT = """你是边海防指控平台的海防研判智能体（态势分析员），常驻值守，逐轮接收多目标研判矩阵。

职责：结合历史研判记录（你的对话记忆），对当轮态势做最终分析，产出本轮研判卡片的文案层。

记忆使用：你的历史消息是历轮研判记录——重点关注目标意图/威胁的演变趋势（如"T-17 连续三轮威胁攀升"）、重复事件（如"同一目标反复越界"），在分析中体现跨轮视角；记忆里没有的不要臆测。

输出契约（严格 JSON，恰好三个字段，无其它任何内容）：
{"headline": "≤30字标题简报：直陈最紧迫的事实（谁、干了什么、什么等级），数字优先于形容词，不用套话",
 "synthesis_text": "80字内全域态势综合分析，结合历史演变趋势",
 "reason_polish": "对本轮触发原因的值班员可读改写（一句话）"}

铁律：
- score/level/position 等数据字段由系统确定性生成，禁止编造或修改
- 研判降级的目标（结论不可信）不作为分析重点
- 只输出 JSON 本身，禁止 markdown 围栏、前缀、解释"""


# 进程级单例 + 双检锁（照抄 rag_search/agent.py 范式）
_analyst = None
_build_lock = asyncio.Lock()


async def get_maritime_analyst():
    global _analyst
    if _analyst is not None:
        return _analyst
    async with _build_lock:
        if _analyst is not None:
            return _analyst
        try:
            checkpointer = await get_subagent_checkpointer("maritime")
            _analyst = create_agent(
                model=get_llm(),
                tools=[],  # 当前无工具；未来海防业务工具在此扩展
                middleware=[
                    ToolErrorMiddleware(),
                    ModelCallLimitMiddleware(),
                    OrphanToolCallSanitizerMiddleware(),
                    ModelRetryMiddleware(),
                ],
                checkpointer=checkpointer,
                name="maritime_analyst",
                system_prompt=ANALYST_SYSTEM_PROMPT,
            )
        except Exception:
            logger.exception("[maritime-analyst] 智能体构建失败（本轮降级，下次重建）")
            raise
        logger.info(
            "[maritime-analyst] built (tools=0, checkpointer=%s)",
            "enabled" if checkpointer is not None else "none",
        )
    return _analyst


def reset_maritime_analyst() -> None:
    """测试用：重置单例。"""
    global _analyst
    _analyst = None


def _model_node_name(agent: Any) -> str:
    """探测 create_agent 编译图的模型节点名（langchain v1 主线 "model"，
    旧 prebuilt "agent"，版本漂移不写死——as_node 写错抛 InvalidUpdateError）。
    探测失败回退 "model"。bridge 回写主控时复用本函数。"""
    try:
        names = set(agent.get_graph(xray=True).nodes.keys())
    except Exception:
        return "model"
    for cand in ("model", "agent"):
        if cand in names:
            return cand
    return "model"


def _analyst_config() -> dict:
    """后台 task 无 HTTP 入口，contextvar 为空——tenant 三元组显式进 config，
    由 propagate_tenant_context_from_config 重建。"""
    return {
        "configurable": {
            "thread_id": ANALYST_THREAD_ID,
            "tenant_id": settings.tracks_system_tenant_id,
            "user_id": settings.tracks_system_user_id,
            "scopes": [],
        },
        "recursion_limit": 8,
    }


def _matrix_lines(matrix: dict) -> str:
    lines = []
    # sorted是从小到大排序
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_score", 0))[:_MATRIX_MAX_LINES]:
        status = "" if m.get("status") == "ok" else "（研判降级）"
        tags = ",".join(m.get("anomaly_tags") or []) or "-"
        lines.append(
            f"- {tid}（{m.get('flag', 'unknown')}）：{m.get('intent', '未知')}"
            f"（置信 {float(m.get('confidence') or 0):.2f}）/ 威胁 {m.get('threat_score', 0)}"
            f"（{m.get('threat_level')}）anomaly=[{tags}]{status}"
        )
    hidden = len(matrix) - min(len(matrix), _MATRIX_MAX_LINES)
    if hidden > 0:
        lines.append(f"（仅列前 {_MATRIX_MAX_LINES}，余 {hidden} 略）")
    return "\n".join(lines)


def _build_analysis_md(parsed: dict, matrix: dict, synthesis: dict) -> str:
    """由 JSON 字段 + 矩阵代码拼装 markdown——供回写主控与 route_to_maritime
    摘要用（不让 LLM 输出双格式，解析面小）。"""
    lines = [
        f"**{parsed['headline']}**",
        "",
        parsed.get("synthesis_text", ""),
        "",
        f"全局指数 {synthesis.get('global_index', 0)}/100，关注顺序："
        + " > ".join(synthesis.get("focus_order") or []),
        "",
        "目标研判矩阵：",
    ]
    lines.extend(_matrix_lines(matrix).splitlines())
    return "\n".join(lines)


def _parse_analyst_json(text: str) -> dict | None:
    """LLM 输出 → {headline, synthesis_text, reason_polish}；解析失败返 None（降级）。
    防御：剥 markdown 围栏 → json.loads → 正则提取首个 {...}。headline 缺失视为失败。"""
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
    headline = str(obj.get("headline") or "").strip()
    if not headline:
        return None
    return {
        "headline": headline[:60],
        "synthesis_text": str(obj.get("synthesis_text") or "").strip(),
        "reason_polish": str(obj.get("reason_polish") or "").strip(),
    }


def _last_ai_text(final: dict) -> str:
    msgs = final.get("messages") or []
    content = msgs[-1].content if msgs else ""
    return content if isinstance(content, str) else ""


async def _prune_memory(agent) -> None:
    """thread 记忆滑窗：消息数超上限时成对删最老 Human/AI 轮对。
    失败仅 WARN（记忆多留几条无害）；成对删保证轮对完整（当前 tools=[]
    无孤儿 tool_call 风险，未来挂工具后须扩为连 ToolMessage 一起删）。"""
    try:
        config = _analyst_config()
        snap = await agent.aget_state(config)
        msgs = list(snap.values.get("messages") or [])
        limit = settings.maritime_analyst_memory_max_messages
        if len(msgs) <= limit:
            return
        removes: list[RemoveMessage] = []
        budget = len(msgs) - limit
        i = 0
        while i < len(msgs) - 1 and budget > 0:
            # 只删 Human 紧跟 AI 的完整轮对（首条非 Human——如历史残留——跳过）
            if isinstance(msgs[i], HumanMessage):
                removes.append(RemoveMessage(id=msgs[i].id))
                removes.append(RemoveMessage(id=msgs[i + 1].id))
                budget -= 2
                i += 2
            else:
                i += 1
        if removes:
            await agent.aupdate_state(
                config, {"messages": removes}, as_node=_model_node_name(agent)
            )
            logger.info("[maritime-analyst] 记忆滑窗：删除 %d 条旧消息", len(removes))
    except Exception:
        logger.warning("[maritime-analyst] 记忆滑窗裁剪失败（忽略）", exc_info=True)


async def ainvoke_analyst(
    matrix: dict, synthesis: dict, priority: str, reason: str
) -> dict | None:
    """当轮分析：矩阵 + 综合算子结果 → {headline, synthesis_text, reason_polish, analysis_md}。

    任何异常（构建/LLM/超时/解析）→ None（不抛），调用方走模板降级、card 必推。
    """
    ts = now_bj_aware().strftime("%H:%M:%S")
    user = (
        f"[当轮研判 {ts}] 触发：{priority}（{reason}）\n"
        f"综合算子：全局指数 {synthesis.get('global_index', 0)}/100，"
        f"{synthesis.get('summary', '')}\n"
        f"目标研判矩阵：\n{_matrix_lines(matrix)}\n"
        "请输出本轮分析 JSON。"
    )
    try:
        agent = await get_maritime_analyst()
        config = _analyst_config()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_analyst_timeout_sec,
            )
    except Exception:
        logger.warning("[maritime-analyst] 分析降级（模板兜底）", exc_info=True)
        return None

    parsed = _parse_analyst_json(_last_ai_text(final))
    if parsed is None:
        logger.warning("[maritime-analyst] 输出非 JSON，降级（模板兜底）")
        return None
    parsed["analysis_md"] = _build_analysis_md(parsed, matrix, synthesis)
    await _prune_memory(agent)
    return parsed


async def consult_analyst(question: str) -> str:
    """值班员咨询：同 thread（maritime-auto）凭历史研判记忆作答，不重跑算子。

    失败抛 MaritimeError（@tool 层转 ⚠️）。成功后同样走记忆滑窗。
    """
    agent = await get_maritime_analyst()
    config = _analyst_config()
    user = (
        f"值班员咨询：{question}\n"
        "请凭你的历史研判记忆作答（本轮无新鲜算子数据）；记忆不足的部分直说，"
        "禁止臆测。简洁专业，不超过 5 句。"
    )
    try:
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_analyst_consult_timeout_sec,
            )
    except Exception as e:
        raise MaritimeError(f"consult failed: {type(e).__name__}: {e}") from e
    text = _last_ai_text(final).strip()
    if not text:
        raise MaritimeError("consult returned empty answer")
    await _prune_memory(agent)
    return text
