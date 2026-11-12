"""方案生成智能体（coa agent）——常驻记忆型单实例，纯结构化指令输出版。

- thread=coa-auto（无冒号铁律）+ checkpointer namespace "coa_agent"：
  历次处置方案沉淀在同一 thread，同类目标处置沿革可参考（参谋席记忆）
- 工具：generate_coa（确定性方案算子，返回结构化底稿 JSON，必调）
- 模型禁 thinking（get_llm_no_thinking）：结构化指令输出无需长思考，token_plan 下提速
- 调用期动态数据（战术库 + 知识库）经 user 消息注入（system_prompt 静态，
  单例懒加载不重建；效果等同系统提示词注入）
- 输出解析：LLM 最终输出 JSON（CoaStructuredOutput 契约，targets-only 任务
  下发载荷）→ 剥围栏→loads→正则提块→model_validate（maritime
  _parse_card_text 范式）→ **代码归一管线** _normalize_structured（soft_kill
  单条归一/tactic id 校验回填/展示串回填/actions 与 layer_name 兜底/违规
  全局键剥离）。解析或归一失败**整包拒绝** raise CoaAgentError——coa_agent
  只输出结构化指令，无 md 文本保底，宁重试不可产出无战术关联的指令
- 记忆滑窗：按完整轮删最老消息（实现精简自 maritime/agent.py::_prune_memory，
  轮边界语义与其一致：Human 起、下一 Human 前，覆盖 tool_call 轮）
- 降级铁律：invoke_coa_agent 失败（构建/LLM/超时/空输出/解析/归一）抛
  CoaAgentError，由 service 层转 ⚠️ 文案与 error 帧（generate_and_dispatch
  永不抛）
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, Optional

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, RemoveMessage

from app.agent.checkpointer import get_subagent_checkpointer
from app.agent.llm import get_llm_no_thinking
from app.agent.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    OrphanToolCallSanitizerMiddleware,
    ToolErrorMiddleware,
)
from app.agent.subagent._shared import propagate_tenant_context_from_config
from app.agent.subagent.coa_agent.exceptions import CoaAgentError
from app.agent.subagent.coa_agent.prompts import COA_AGENT_SYSTEM_PROMPT
from app.agent.subagent.coa_agent.schemas import (
    MAX_TACTICS_PER_TARGET,
    CoaStructuredOutput,
    SoftKillOut,
    TargetPlanOut,
)
from app.agent.subagent.coa_agent.tactics import format_tactics_md
from app.agent.subagent.coa_agent.tools import generate_coa
from app.c2.knowledge import get_tactics
from app.core.config import settings
from app.trace import recorder

logger = logging.getLogger(__name__)

# thread_id 无冒号（chat history 文件持久化拿它当文件名，Windows 非法）
COA_AGENT_THREAD_ID = "coa-auto"

_agent = None
_build_lock = asyncio.Lock()


async def _build_coa_agent():
    checkpointer = await get_subagent_checkpointer("coa_agent")
    agent = create_agent(
        model=get_llm_no_thinking(),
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
        # 16 = model+tool 每轮 2 步 × 8 轮余量：LLM 偶发重调 generate_coa 或
        # 多轮思考不再把整次生成炸成 error 帧（实测 8 会误伤正常流程）
        "recursion_limit": 16,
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
    CoaStructuredOutput.model_validate；任何失败返 None（调用方整包拒绝）。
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
    except Exception:  # noqa: BLE001 —— 契约校验失败同解析失败整包拒绝
        return None


# 拦截层中文名（layer_name 缺省回填；与 service._knowledge_md 层名一致）
_LAYER_NAMES = {0: "软杀伤先导", 1: "第1层·远程", 2: "第2层·中程", 3: "第3层·末端"}

# LLM 违规输出时剥离的全局键（旧契约残留 / 底稿全局段，targets-only 载荷不含）
_STRIP_GLOBAL_KEYS = ("overview", "summary", "timeline", "resource_usage", "target_plans")


def _normalize_structured(parsed: CoaStructuredOutput) -> Optional[CoaStructuredOutput]:
    """代码归一管线（原 prompt 指令代码化；override 校验链路复用同一语义）。

    1) LLM 旧习惯键兼容：extra 里的 target_plans 映射为 targets
    2) soft_kill 单条对象 → soft_kills 多条数组归一
    3) tactic id 校验回填：无效 id 按战术标题精确匹配回填 → 仍无效剔除 + WARN；
       **列入处置的目标（非 monitor_only 且 skip_reason 为空）0 有效战术 →
       整包返 None**（宁重试不可产出无战术关联的指令；仅监视/我方平台
       skip 目标无处置行动，tactic_ids 允许空）
    4) tactics 展示串按 tactic_ids 回填标题（"+"连接），不信任 LLM 自填值
    5) actions 完整性：缺 action_id 补 A{idx+1}
    6) intercept_layers 的 layer_name 缺省回填
    7) 剥离违规全局键（targets-only 载荷铁律）
    """
    lib = get_tactics()
    id_to_tactic: Dict[str, dict] = {t["tactic_id"]: t for t in lib}
    title_to_id: Dict[str, str] = {t["title"]: t["tactic_id"] for t in lib}

    # 1) 旧习惯键兼容：LLM 输出 target_plans 而非 targets
    extra = parsed.model_extra or {}
    if not parsed.targets and isinstance(extra.get("target_plans"), list):
        try:
            parsed.targets = [
                TargetPlanOut.model_validate(x) for x in extra["target_plans"]
            ]
        except Exception:  # noqa: BLE001 —— 单条坏行不阻断，交由战术校验兜底
            logger.warning("[coa-agent] target_plans 旧键映射部分失败（忽略）")

    for tp in parsed.targets:
        # 2) soft_kill 单条 → soft_kills 数组
        if not tp.soft_kills:
            single = getattr(tp, "soft_kill", None)
            if isinstance(single, dict):
                try:
                    tp.soft_kills = [SoftKillOut.model_validate(single)]
                except Exception:  # noqa: BLE001
                    logger.warning("[coa-agent] soft_kill 单条归一失败 tid=%s", tp.tid)

        # 3) tactic id 校验回填
        valid: list[str] = []
        for raw in tp.tactic_ids:
            v = (raw or "").strip()
            if v in id_to_tactic:
                valid.append(v)
            elif v in title_to_id:
                valid.append(title_to_id[v])
        if not valid:
            # 兜底：LLM 把标题写进 tactics 自由文本（旧契约习惯）
            text = tp.tactics or ""
            valid = [
                title_to_id[title]
                for title in title_to_id
                if title in text
            ]
        # 强制战术关联的仅「列入处置」目标——底稿会把仅监视/我方平台
        # （skip_reason 非空）/monitor_only 目标一并下发，这些目标无处置
        # 行动，tactic_ids 允许为空（对它们整包拒绝是误伤）
        requires_tactic = not (tp.monitor_only or (tp.skip_reason or "").strip())
        if not valid and requires_tactic:
            logger.warning(
                "[coa-agent] 目标 %s 无有效战术关联（id 均不在战术库）——整包拒绝", tp.tid
            )
            return None
        tp.tactic_ids = valid[:MAX_TACTICS_PER_TARGET]
        # 4) 展示串回填（单一真相源：由 id 派生，防 id 与标题漂移）
        tp.tactics = (
            "+".join(id_to_tactic[i]["title"] for i in tp.tactic_ids)
            if tp.tactic_ids
            else ""
        )

        # 5) actions 完整性
        for idx, a in enumerate(tp.actions):
            if not a.action_id:
                a.action_id = f"A{idx + 1}"

        # 6) layer_name 缺省回填
        for item in tp.intercept_layers:
            if not item.layer_name and item.layer in _LAYER_NAMES:
                item.layer_name = _LAYER_NAMES[item.layer]

    # 7) 剥离违规全局键（含 1) 已消费的 target_plans 旧键）
    if parsed.model_extra:
        for k in _STRIP_GLOBAL_KEYS:
            parsed.model_extra.pop(k, None)

    return parsed


async def invoke_coa_agent(situation_md: str, knowledge_md: str = "") -> dict:
    """态势摘要 → 结构化处置指令 dict（targets-only 任务下发载荷）。

    user 消息组装：战术库（静态）+ 知识库（实时参数，弹药量需最新）+ 态势摘要。
    解析或归一失败 raise CoaAgentError（无 md 保底，service 层转 error 帧）；
    其他失败（构建/LLM/超时/空输出）同样抛 CoaAgentError；成功后走记忆滑窗。
    L1 树「处置方案·方案生成智能体」节点 span：成功/失败单出口记录
    （record 永不抛；失败 record 后原样 re-raise，service error 帧语义零改动）。
    """
    # 战术格式化
    parts = [format_tactics_md()]
    if knowledge_md:
        parts.append(knowledge_md)
    parts.append(situation_md)
    user_content = "\n\n".join(parts)
    t0 = time.perf_counter()

    async def _run() -> dict:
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
            logger.warning("[coa-agent] 结构化输出解析失败（整包拒绝）")
            raise CoaAgentError("structured output parse failed")
        normalized = _normalize_structured(parsed)
        if normalized is None:
            raise CoaAgentError("structured output normalize failed: no valid tactic")
        return normalized.model_dump()

    structured: Optional[dict] = None
    err: Optional[str] = None
    try:
        structured = await _run()
    except CoaAgentError as e:
        err = str(e)
        raise
    finally:
        recorder.record_span(
            interface="coa_agent", name="方案生成智能体", agent="plan", stage_no=4,
            ok=structured is not None,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary=(situation_md.strip().splitlines() or [""])[0][:60] or None,
            output_summary=(
                f"{len(structured.get('targets') or [])} 目标指令" if structured else None
            ),
            request={"user_prompt": user_content},
            response=structured,
            error=err,
        )
    return structured
