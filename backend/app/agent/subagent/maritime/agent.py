"""海防智能体（maritime agent）——双实例共享记忆，输出契约按调用模式隔离。

- **分析实例**（get_maritime_analysis_agent）：图内 analyze_node 节点专用。
  结构化输出 = AnalysisCardText（pydantic）为契约单一真相源：字段规范由
  schema 自动生成嵌入 prompt，输出经 model_validate 校验，失败模板降级。
  **不用 ToolStrategy**：其内部强制 tool_choice="required"，当前 token_plan
  私有端点在该模式下挂死（实测 >150s 无响应）。tools=[] 确定性快路径；
  只产 card 的**文案层**（headline 标题 + synthesis_text 综合分析），
  score/level/position 等数据字段由算子确定性生成，prompt 铁律禁止编造
- **咨询实例**（get_maritime_consult_agent）：值班员自然语言问答（consult
  工具），无结构化契约；tools=[] 预留——未来海防业务工具挂此实例
- 两实例共享同一 checkpointer（subagent:maritime）+ 同一 thread
  （maritime-auto）→ 记忆互通（consult 凭研判历史作答）；system_prompt
  静态注入不进 checkpoint，契约互不污染

记忆滑窗（分析/consult 成功后触发）：thread 消息数超
maritime_agent_memory_max_messages 时按**完整轮**删最老消息（轮边界 =
Human 起、下一 Human 前；覆盖纯文本轮与未来挂工具后的 tool_call 轮；
失败仅 WARN，记忆多留几条无害）。

降级铁律：ainvoke_maritime_agent 任何异常（构建/LLM/超时/校验失败）→
返回 None（不抛），调用方走模板降级，card 必推。consult_maritime_agent
失败抛 MaritimeError 由 @tool 层转 ⚠️。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, RemoveMessage
from pydantic import BaseModel, Field, ValidationError

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.tool.maritime import refresh_maritime_assessment
from app.core.config import settings
from app.trace import recorder
from app.core.time import now_bj_aware

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
MARITIME_AGENT_THREAD_ID = "maritime-auto"

# 矩阵摘要最多列出的目标数（防 N 大撑爆 prompt / 回写消息）
_MATRIX_MAX_LINES = 200


class AnalysisCardText(BaseModel):
    """本轮研判卡片 AI 产出（analyze_node 结构化输出 schema，字段规范即输出契约）。
    全局威胁等级由态势综合算子 globalThreatLevel 确定性承载（P0/P1/P2 已退役），
    智能体只产标题与综合分析两个文案字段。"""

    headline: str = Field(
        min_length=1,
        max_length=60,
        description="30字内研判卡标题：当轮最主要威胁概括（目标名+威胁等级+关键指数），数字取自矩阵",
    )

    synthesis_text: str = Field(
        min_length=1,
        description=(
            "四段研判文案（段标签开头、换行分隔，总≤200字）："
            "【全局态势】≤70字全域态势综合研判（结合历史趋势），每轮必出；"
            "【轮间变化】≤60字轮间变化（新出现/消失目标、等级跃变、意图转变），无显著变化不写本段"
            "【前兆预警】≤40字演变前兆预警（预计下N拍升级）趋势不明朗不写本段，"
            "【预警抖动】≤30字结论稳定性（结论抖动时提示勿随单轮结论反复调整部署）"
            "——后三段基于对话记忆中历轮研判与当轮态势对比有依据时输出；"
            "记忆中无历史研判（首轮/重启）或无显著变化时不写该段"
        ),
    )


def _analysis_schema_json() -> str:
    """由 AnalysisCardText 生成嵌入 prompt 的输出契约（schema 单一真相源，
    prompt 与校验永不漂移）。"""
    return json.dumps(AnalysisCardText.model_json_schema(), ensure_ascii=False)


MARITIME_ANALYSIS_SYSTEM_PROMPT = f"""你是边海防指控平台的海防智能体（态势分析员），常驻值守，逐轮接收多目标研判矩阵。

职责：结合历史研判记录（你的对话记忆），对当轮态势做全域综合分析，产出本轮研判卡片的标题（headline）与四段结构 AI 研判文案（synthesis_text）。

记忆使用：你的历史消息（checkpoint 恢复的对话记忆）是历轮研判记录——每轮含当轮目标研判矩阵与研判结论 JSON——以及值班员咨询问答。这些历轮材料是【轮间变化】【前兆预警】【预警抖动】三段的**对比基准**：将当轮矩阵与记忆中最近几轮对比得出轮间变化（新出现/消失目标、威胁等级跃变、意图转变）；据记忆中威胁指数/等级的连续演变趋势做外推预警；据记忆中历轮定级结论判定翻转抖动。记忆里没有的不要臆测。

输出契约（严格 JSON，恰好两个字段，字段规范见下述 schema，无其它任何内容）：
{_analysis_schema_json()}

synthesis_text 四段结构（每段以段标签开头、换行分隔）：
- 【全局态势】每轮必出，≤70字：结合历史态势与当轮矩阵的综合研判
- 【轮间变化】≤60字：对比记忆中最近几轮研判（目标集合/威胁等级/意图/定级），写新出现或消失目标、等级跃变、意图转变；无显著变化不写本段
- 【前兆预警】≤40字：据记忆中威胁指数/等级连续演变趋势外推的升级预警（如"预计≤N拍升级"）；趋势不明朗不写本段
- 【预警抖动】≤30字：记忆中全局等级结论翻转（如 重要→一般→重要 往复）时输出，必须提示"结论抖动，建议维持现有部署，勿随单轮结论反复调整"；无翻转不写本段
- 四段合计≤200字（超长会被系统截断）

铁律：
- 全局威胁等级（低/一般/重要/严重）由态势综合算子确定性输出，你无需输出等级
- headline 与 synthesis_text 中出现的数字（指数/等级/编号）必须取自当轮矩阵，禁止编造
-【轮间变化】【前兆预警】【预警抖动】三段只能基于对话记忆中的历轮研判与当轮矩阵对比得出，记忆中没有的禁止编造；记忆中无历史研判记录时（首轮/记忆清空后）只输出【全局态势】段
- score/level/position 等数据字段由系统确定性生成，禁止编造或修改
- 研判降级的目标（结论不可信）不作为分析重点
- 只输出 JSON 本身，禁止 markdown 围栏、前缀、解释"""

MARITIME_CONSULT_SYSTEM_PROMPT = """你是边海防指控平台的海防智能体（值班咨询员），为值班员解答海防态势相关问题。

记忆使用：你的历史消息是历轮自动研判记录（含目标意图/威胁/等级、触发原因与研判卡片文案）与过往咨询问答——凭这些跨轮记忆作答，重点是目标威胁演变趋势、重复异常事件、历史研判结论。

工具使用：refresh_maritime_assessment 可获取**当前最新**多目标研判快照（重跑三算子）。
- 问题涉当前实时态势（「现在什么情况」「最新威胁」），或记忆可能过时/不足时，先调它再综合作答
- 涉及历史趋势/演变的问题直接凭记忆作答即可，不必重跑

作答铁律：
- 用自然语言直接作答，禁止输出 JSON、markdown 围栏或任何结构化格式包装
- 涉及 score/level/position 等数据时以工具结果或记忆中的研判记录为准，禁止编造；两者都没有的直说"暂无记录"，禁止臆测
- 简洁专业，一般不超过 5 句；引用目标编号（如 T-17），数字优先于形容词"""


# 进程级双单例 + 共享构建锁（照抄 rag_search/agent.py 双检范式）
_analysis_agent = None
_consult_agent = None
_build_lock = asyncio.Lock()


async def _build_maritime_agent(
    system_prompt: str, name: str, tools=(), model=None
):
    """共享工厂：两实例同 checkpointer namespace + 同 thread → 记忆互通；
    system_prompt 各自静态绑定、互不污染。"""
    checkpointer = await get_subagent_checkpointer("maritime")
    agent = create_agent(
        model=model or get_llm_no_thinking(),
        tools=list(tools),  # 分析实例保持确定性快路径；咨询实例挂最新态势工具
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


async def get_maritime_analysis_agent():
    """分析实例：pydantic 契约（schema 进 prompt + 输出校验），专供
    analyze_node。构建失败 raise → ainvoke_maritime_agent 捕获走模板降级。"""
    global _analysis_agent
    if _analysis_agent is not None:
        return _analysis_agent
    async with _build_lock:
        if _analysis_agent is not None:
            return _analysis_agent
        try:
            _analysis_agent = await _build_maritime_agent(
                MARITIME_ANALYSIS_SYSTEM_PROMPT, "maritime_agent",
                model=get_llm_no_thinking(),
            )
        except Exception:
            logger.exception("[maritime-agent] 分析实例构建失败（本轮降级，下次重建）")
            raise
    return _analysis_agent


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
    """测试用：重置两个单例。"""
    global _analysis_agent, _consult_agent
    _analysis_agent = None
    _consult_agent = None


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


def _last_ai_text(final: dict) -> str:
    msgs = final.get("messages") or []
    content = msgs[-1].content if msgs else ""
    return content if isinstance(content, str) else ""


async def _prune_memory(agent) -> None:
    """thread 记忆滑窗：消息数超上限时按完整轮删最老消息。
    轮边界 = HumanMessage 起、下一 HumanMessage 前的全部 AI/Tool 消息
    （分析轮含 respond 工具对 AIMessage(tool_calls)+ToolMessage，必须整轮删
    防孤儿 tool_call 炸后续模型调用）。失败仅 WARN（记忆多留几条无害）。"""
    try:
        config = _agent_config()
        snap = await agent.aget_state(config)
        msgs = list(snap.values.get("messages") or [])
        limit = settings.maritime_agent_memory_max_messages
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
                # 首条非 Human（历史残留）跳过不删
                i += 1
        if removes:
            await agent.aupdate_state(
                config, {"messages": removes}, as_node=_model_node_name(agent)
            )
            logger.info("[maritime-agent] 记忆滑窗：删除 %d 条旧消息", len(removes))
    except Exception:
        logger.warning("[maritime-agent] 记忆滑窗裁剪失败（忽略）", exc_info=True)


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


async def ainvoke_maritime_agent(
    matrix: dict,
    synthesis: dict,
) -> dict | None:
    """当轮分析：矩阵 + 综合算子结果 → {headline, synthesis_text, analysis_md}。

    智能体只产 headline 标题与四段结构 AI 研判文案（全局威胁等级由态势综合
    算子 globalThreatLevel 确定性承载）。【轮间变化】【前兆预警】【预警抖动】
    三段由智能体凭 checkpoint 对话记忆（maritime-auto thread 历史消息中的
    历轮矩阵与研判结论）与当轮态势对比产出；记忆中无历史（首轮/Redis 故障
    无 checkpointer）时按 prompt 铁律只输出【全局态势】段，自然降级。
    任何异常（构建/LLM/超时/结构化失败）→ None（不抛），调用方 headline
    走模板降级、aiAssess 置 None，card 必推。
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
        """L1 树「Ⅲ 态势综合·态势综合智能体」节点 span（叙事名=海防分析
        智能体；record 永不抛，与本函数「任何异常返 None」降级铁律正交）。"""
        recorder.record_span(
            interface="maritime_agent", name="态势综合智能体", agent="research",
            stage_no=3, ok=ok,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=f"矩阵 {len(matrix)} 目标",
            output_summary=response.get("headline") if response else None,
            request={"user_prompt": user},
            response=response, error=error,
        )

    try:
        agent = await get_maritime_analysis_agent()
        config = _agent_config()
        async with propagate_tenant_context_from_config(config):
            final = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [HumanMessage(content=user)]}, config=config
                ),
                timeout=settings.maritime_agent_timeout_sec,
            )
    except Exception as e:  # noqa: BLE001 —— 降级铁律：任何异常返 None 不抛
        logger.warning("[maritime-agent] 分析降级（无 AI 文案，模板兜底）", exc_info=True)
        _record(False, error=f"invoke failed: {type(e).__name__}: {e}")
        return None

    sr = _parse_card_text(_last_ai_text(final))
    if sr is None:
        logger.warning("[maritime-agent] 输出未过 AnalysisCardText 校验，降级（无 AI 文案，模板兜底）")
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
    await _prune_memory(agent)
    return parsed


async def consult_maritime_agent(question: str) -> str:
    """值班员咨询：咨询实例自然语言作答，同 thread（maritime-auto）凭共享
    研判记忆回答，不重跑算子。失败抛 MaritimeError（@tool 层转 ⚠️）。
    成功后走记忆滑窗。"""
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
    text = _last_ai_text(final).strip()
    if not text:
        raise MaritimeError("consult returned empty answer")
    await _prune_memory(agent)
    return text
