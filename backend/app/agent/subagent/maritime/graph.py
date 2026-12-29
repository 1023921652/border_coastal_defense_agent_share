"""海防研判 StateGraph——确定性编排图（LLM 智能都在算子与海防智能体里，流程固定）。

```
START → prepare → scenario（想定上下文预取）→ [Send×N] intent → join → [Send×N] threat → assemble → analyze_node → END
```

- Send API（map-reduce）+ **显式 join 节点**：Send 节点的条件出边按实例求值
  （每个 intent 实例完成各触发一次路由，各自只见部分 state），链式 Send fanout
  会 N² 放大算子调用。普通节点会把并行写收敛为单实例再进下一 superstep——
  join 空节点先收敛全部意图结果，再 fanout threat，保证每目标只调一次
- intent/threat 节点收到的是 Send arg（私有输入），返回值经 merge_dicts
  reducer 合并进共享 state（并行写安全）
- 算子节点 wrapper：单目标失败 → {status: failed} 降级，不阻断整图
  （其余目标照常出矩阵，卡片标注「研判降级」）；Semaphore 限流防打爆 operator
- 想定（Scenario）由 backend 定义（tracks/scenario.py），operator 纯无状态
- assemble（态势生成）：构建研判矩阵 + assess-situation 算子 + 卡片 targets
- analyze_node（海防智能体）：全局威胁等级由态势综合算子 globalThreatLevel
  确定性承载（P0/P1/P2 映射已随 V1.0 契约退役，LLM 不参与分级）；
  海防智能体（LLM）凭 checkpoint 对话记忆（maritime-auto thread
  历史消息中的历轮矩阵与研判结论）与当轮态势对比产出四段研判文案
  （每轮必推；失败 → ai_assess=None 前端不打 AI 标签，card 必推）
  → 装配卡片 → publish（结论 md 随 graph 返回值透出，由 run_maritime_round
  工具返回主控变体历史）
- 图配 Redis checkpointer（namespace checkpoints:subagent:maritime-graph，
  **每轮唯一 thread_id** 快照）：仅调试回看 state 用——无会话语义，每轮仍
  空 state 全量解算（同 thread 会叠加旧 state，merge_dicts reducer 累积旧
  目标，绝对禁止复用）；saver 获取失败/禁用 → 无 checkpointer 照常跑
  （海防智能体自带独立 checkpointer，thread=maritime-auto，嵌套互不干扰）
"""

from __future__ import annotations

import asyncio
import logging
import time

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agent.checkpointer import get_subagent_checkpointer
from app.trace import recorder
from app.agent.subagent.situation_agent.agent import ainvoke_situation_agent
from app.agent.subagent.maritime.assembly import (
    assemble_and_publish,
    build_card_targets,
    build_matrix,
    fallback_synthesis,
)
from app.agent.subagent.maritime.state import MaritimeState
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tool._shared.operators import (
    af_assess_intent,
    af_assess_situation,
    af_evaluate_threat,
    research_targets_from_snap,
)
from app.c2.client import aget_scenario
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)

# Send 并行限流（跨节点共享：intent 与 threat 同一时刻总量受控）
_operator_sem = asyncio.Semaphore(settings.maritime_operator_concurrency)


# ============ prepare：快照目标列表入 state ============


async def prepare_node(state: MaritimeState) -> dict:
    """时间窗快照 → targets 列表（TargetSchema 组装 + 最新增量点；<2 点与友方跳过）。"""
    t0 = time.perf_counter()
    snap = await track_registry.snapshot()
    # 研判目标构造（共享单一真相源）：友方（iff=friendly）入窗参与态势
    # 显示（队列/海图尾迹）但不参与研判链——过滤集中共享函数防漏
    targets = research_targets_from_snap(snap)
    # 阶段Ⅰ 航迹接入 span：全量窗口快照入 payload（L1 树「航迹窗口」节点数据源；
    # 放 request 键——payload 降载顺序丢 attributes→response，request 保留最久）
    recorder.record_span(
        interface="tracks_window", name="航迹窗口快照", agent="research", stage_no=1,
        ok=True, duration_ms=(time.perf_counter() - t0) * 1000,
        input_summary="；".join(f"{tid}:{len(pts)}点" for tid, pts in snap.items()),
        output_summary=f"组装 {len(targets)} 个 TargetSchema",
        request={"snapshot": snap},
        attributes={"target_ids": [t["uuid"] for t in targets]},
    )
    return {"targets": targets, "intent_results": {}, "threat_results": {}}


def _fanout_intent(state: MaritimeState) -> list[Send]:
    return [Send("intent", {"target": t}) for t in state["targets"]]


async def scenario_node(state: MaritimeState) -> dict:
    """想定上下文预取（海防研判graph第（1）子任务，意图研判的前提）。

    aget_scenario 是进程级永久缓存——命中零成本，但每轮恒打一条叙事
    span：轮 2+ 无真实 HTTP 也要保证 W1「想定上下文拉取」子任务与 L1
    树对应行有数据（结构稳定）。client 设计永不抛（失败回退本地兜底），
    try/except 仅防御性兜底，不打断研判图。
    """
    t0 = time.perf_counter()
    try:
        scenario = await aget_scenario() or {}
        recorder.record_span(
            interface="scenario_context", name="想定上下文拉取",
            agent="research", stage_no=2, ok=True,
            duration_ms=(time.perf_counter() - t0) * 1000,
            input_summary="预取海防想定（c2 / 本地兜底）",
            output_summary=str(scenario.get("name") or "海防想定"),
            # 完整想定原文（name/border/zones/assets 全量；aget_scenario
            # 已 deepcopy，存引用安全）
            response=scenario,
        )
    except Exception as e:  # pragma: no cover - client 永不抛的防御分支
        logger.warning("[maritime] 想定上下文预取异常：%s", e)
        recorder.record_span(
            interface="scenario_context", name="想定上下文拉取",
            agent="research", stage_no=2, ok=False,
            duration_ms=(time.perf_counter() - t0) * 1000,
            output_summary="预取异常", error=str(e),
        )
    return {}


# ============ intent / threat 算子节点（Send 私有输入） ============


async def intent_node(payload: dict) -> dict:
    t = payload["target"]
    tid = t["uuid"]
    async with _operator_sem:
        try:
            result = await af_assess_intent(t["schema"], await aget_scenario())
            return {"intent_results": {tid: result}}
        except OperatorError as e:
            logger.warning("[maritime] %s 意图算子降级：%s", tid, e)
            return {"intent_results": {tid: {"status": "failed"}}}


def _fanout_threat(state: MaritimeState) -> list[Send]:
    # join 节点收敛后 state 已含全部意图结果
    sends = []
    for t in state["targets"]:
        tid = t["uuid"]
        intent = state["intent_results"].get(tid) or {}
        sends.append(Send("threat", {
            "target": t,
            # 意图失败的目标透传空——威胁算子内部自算，不浪费一轮
            "intent_result": intent.get("intent") if intent.get("status") != "failed" else None,
        }))
    return sends


async def threat_node(payload: dict) -> dict:
    t = payload["target"]
    tid = t["uuid"]
    intent = payload.get("intent_result")
    async with _operator_sem:
        try:
            result = await af_evaluate_threat(
                t["schema"], await aget_scenario(), intent
            )
            return {"threat_results": {tid: result}}
        except OperatorError as e:
            logger.warning("[maritime] %s 威胁算子降级：%s", tid, e)
            return {"threat_results": {tid: {"status": "failed"}}}


# ============ join：收敛意图并行写（空节点，见模块 docstring） ============


async def join_intent_node(state: MaritimeState) -> dict:
    """no-op：普通节点把同 superstep 的并行写收敛为单实例，barrier 语义。"""
    return {}


# ============ assemble：态势生成（矩阵 + 态势算子 + 卡片 targets） ============


def _record_activate(matrix: dict) -> None:
    """激活态势分析智能体叙事 span（海防研判graph第（4）子任务；W1 三层
    任务层级与 L1 树「激活态势分析智能体」行的数据源）。

    参数=移交态势装配的目标清单与研判成败概要（单目标降级路径 degraded
    非空，如实入档）。瞬时叙事动作 duration_ms=0.0（W1 行尾真实耗时）；
    record_span 纯内存永不抛，研判链零影响。
    """
    ok_tids = [t for t, s in matrix.items() if s.get("status") == "ok"]
    fail_tids = [t for t in matrix if t not in ok_tids]
    recorder.record_span(
        interface="activate_situation_agent", name="激活态势分析智能体",
        agent="research", stage_no=2, duration_ms=0.0,
        input_summary=f"移交 {len(ok_tids)}/{len(matrix)} 目标",
        output_summary="激活态势分析智能体",
        request={"assessed_targets": sorted(ok_tids),
                 "degraded_targets": sorted(fail_tids)},
    )


async def assemble_node(state: MaritimeState) -> dict:
    """构建研判矩阵 + 态势算子（确定性规则，失败规则降级）+ 卡片 targets 数组。

    态势算子直调全量目标（预计算映射只传 ok 结果，failed 目标由算子内部
    重算——毫秒级，换取 synthesis 与 matrix 的等级口径一致）。
    """
    # 包含目标意图、威胁、运动特征的研判矩阵
    matrix = build_matrix(state["targets"], state["intent_results"], state["threat_results"])
    # 威胁全部收敛、态势装配开始前——叙事上正是海防研判graph激活态势分析智能体的时刻
    _record_activate(matrix)
    targets_meta = {t["uuid"]: t for t in state["targets"]}
    summaries: list[dict] = []
    try:
        schemas = [t["schema"] for t in state["targets"]]
        intents = {
            tid: r["intent"]
            for tid, r in state["intent_results"].items()
            if r.get("status") != "failed" and r.get("intent")
        }
        threats = {
            tid: r["threat"]
            for tid, r in state["threat_results"].items()
            if r.get("status") != "failed" and r.get("threat")
        }
        synthesis = await af_assess_situation(
            schemas, await aget_scenario(), intents, threats
        )
        summaries = synthesis.get("targetSummaries") or []
    except OperatorError as e:
        logger.warning("[maritime] 态势算子降级：%s", e)
        synthesis = fallback_synthesis(matrix)
    card_targets = build_card_targets(matrix, summaries, targets_meta)
    return {"matrix": matrix, "synthesis": synthesis, "card_targets": card_targets}


# ============ analyze_node：态势分析智能体（AI 文案 + 最终卡片 + 推送） ============


# ============ 逐目标威胁上跳自动推方案（接口文档 3.3.1「威胁上升自动推送」） ============

# 威胁等级序（operator THREAT_LEVEL_LABELS：low 低/moderate 一般/
# high 重要/severe 严重）——上跳判定基准
_LEVEL_ORDER = {"low": 0, "moderate": 1, "high": 2, "severe": 3}
# 首轮（目标无上轮记录）推送档位：重要/严重（用户裁定）
_AUTO_COA_FIRST_LEVELS = ("high", "severe")
# 逐目标上轮等级记忆（uuid → threatLevel；模块级跨轮，目标消失自然清除）
_prev_levels: dict[str, str] = {}
# 冷却窗起点（monotonic，不受系统时钟跳变）
_last_auto_coa_ts: float = 0.0
# 冷却 5min（多目标交替上跳防风暴阀；上跳检测天然防持续高威胁重推——
# 恒 high 不再触发，冷却是叠加兜底）
_AUTO_COA_COOLDOWN_SEC = 300.0
# fire-and-forget 任务集（防 GC）
_AUTO_COA_TASKS: set[asyncio.Task] = set()


def _on_auto_coa_done(task: asyncio.Task) -> None:
    _AUTO_COA_TASKS.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("[maritime] 逐目标威胁自动推方案任务异常", exc_info=task.exception())


def reset_auto_coa_state() -> None:
    """测试用：清零上轮等级记忆与冷却起点。"""
    global _last_auto_coa_ts
    _prev_levels.clear()
    _last_auto_coa_ts = 0.0


async def _maybe_auto_coa(matrix: dict) -> None:
    """逐目标威胁上跳 → fire-and-forget 推处置方案（失败 WARN 不重试不阻塞研判轮）。

    触发（用户裁定）：与上轮比较任一目标等级**上升**（任何档位上跳，
    含 low→moderate）；首轮（目标无上轮记录）threatLevel ∈ {high, severe}
    （重要/严重）。记忆恒推进（冷却挡推不回滚——冷却期内跃变丢失由
    下一次跃变兜底，防风暴优先；目标消失自然清除，重现按首轮判）。
    suggestions 传空串 → service 单点路由走快速路径（算子四字段 +
    planText LLM 总结）；触发目标**逐目标各成一组**（弹药额度独立核算、
    任务不合并——每目标威胁上跳是独立事件，各自独立响应；显式嵌套
    不传扁平，防与值班员 route_to_coa 单组语义混淆）。
    """
    global _last_auto_coa_ts
    now = time.monotonic()
    cur = {
        m["uuid"]: m.get("threatLevel") or "low"
        for m in matrix.values()
        if m.get("uuid")
    }
    fired = [
        uid
        for uid, lv in cur.items()
        if (
            uid not in _prev_levels
            and lv in _AUTO_COA_FIRST_LEVELS
        ) or (
            uid in _prev_levels
            and _LEVEL_ORDER.get(lv, -1) > _LEVEL_ORDER.get(_prev_levels[uid], -1)
        )
    ]
    # 记忆恒推进（全量替换：消失目标清除；无论本轮是否触发/冷却挡推）
    _prev_levels.clear()
    _prev_levels.update(cur)
    if not fired:
        return
    # if now - _last_auto_coa_ts < _AUTO_COA_COOLDOWN_SEC:
    #     return
    _last_auto_coa_ts = now
    logger.info(
        "[maritime] 目标威胁上跳/首轮达重要或严重，自动推方案 targets=%s", fired
    )
    # 延迟 import 断环：graph → coa service → 算子客户端（maritime 与 coa 互不依赖）
    from app.agent.subagent.coa_agent.service import generate_and_dispatch

    task = asyncio.create_task(
        generate_and_dispatch([[uid] for uid in fired], ""),
        name=f"coa-auto-{'-'.join(fired)}",
    )
    _AUTO_COA_TASKS.add(task)
    task.add_done_callback(_on_auto_coa_done)


# 公开别名：直连循环（activator.run_maritime_direct_loop）import 用——
# 旧私有名、_prev_levels 记忆与触发逻辑全保留（降级目标 threatLevel=low
# 天然不触发误报）
maybe_auto_coa = _maybe_auto_coa


async def analyze_node(state: MaritimeState) -> dict:
    """态势分析智能体文案 → 装配卡片 → publish + 威胁跃变探测（结论 md 透出）。

    全局威胁等级由态势综合算子 globalThreatLevel 确定性承载（P0/P1/P2
    映射已随 V1.0 契约退役）。智能体凭自身 checkpoint 对话记忆（situation-auto
    thread 历轮矩阵与研判结论）与当轮态势对比产出四段研判文案
    （【全局态势】恒出，【轮间变化】【前兆预警】【预警抖动】有记忆依据
    才写；记忆中无历史时只出【全局态势】段自然降级）；成功轮把结论注入
    consult 记忆（maritime-auto）。
    失败 → agent_result=None → headline 模板降级 + ai_assess=None（前端
    不打 AI 标签），card 必推；自动推方案 fire-and-forget
    不阻塞本轮返回。
    """
    matrix = state.get("matrix") or {}
    synthesis = state.get("synthesis") or {}
    t0 = time.perf_counter()

    agent_result = await ainvoke_situation_agent(matrix, synthesis)
    card, analysis_md = await assemble_and_publish(
        matrix=matrix,
        card_targets=state.get("card_targets") or [],
        synthesis=synthesis,
        agent_result=agent_result,
    )
    await _maybe_auto_coa(matrix)
    # 阶段Ⅲ 态势综合·研判收尾 span：AI 文案降级态 + 推卡（算子调用另有 span）
    recorder.record_span(
        interface="maritime_analyze", name="态势综合·研判收尾", agent="research", stage_no=3,
        ok=True, duration_ms=(time.perf_counter() - t0) * 1000,
        input_summary=f"globalLevel={synthesis.get('globalThreatLevel') or '-'}",
        output_summary=(
            f"ai={'产出' if agent_result else '降级模板'}"
            f" sid={card.get('situationId') or '-'}"
        ),
        task_id=card.get("situationId"),
    )
    return {
        "agent_result": agent_result,
        "analysis_md": analysis_md,
        "card": card,
    }


# ============ 图构建 ============


def build_maritime_graph(checkpointer=None):
    g = StateGraph(MaritimeState)
    g.add_node("prepare", prepare_node)
    g.add_node("scenario", scenario_node)
    g.add_node("intent", intent_node)
    g.add_node("join", join_intent_node)
    g.add_node("threat", threat_node)
    g.add_node("assemble", assemble_node)
    g.add_node("analyze_node", analyze_node)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "scenario")
    g.add_conditional_edges("scenario", _fanout_intent, ["intent"])
    g.add_edge("intent", "join")
    g.add_conditional_edges("join", _fanout_threat, ["threat"])
    g.add_edge("threat", "assemble")
    g.add_edge("assemble", "analyze_node")
    g.add_edge("analyze_node", END)
    return g.compile(checkpointer=checkpointer)


# ============ 图实例（懒构建 + 调试用 Redis checkpointer） ============

_graph_instance = None


async def get_maritime_app():
    """图实例懒构建：带 Redis checkpointer（调试回看每轮 state）。

    - saver 获取成功 → 编译带 checkpointer 的图并缓存单例
    - saver None（Redis 故障 / subagent_checkpointer_enabled=False）→
      返回无 checkpointer 的图**不缓存**——Redis 恢复后下一轮自动带上
    每轮 ainvoke 由调用方（service）传唯一 thread_id（见模块 docstring）。
    """
    global _graph_instance
    if _graph_instance is not None:
        return _graph_instance
    saver = await get_subagent_checkpointer("maritime-graph")
    app = build_maritime_graph(checkpointer=saver)
    if saver is not None:
        _graph_instance = app
    return app


def reset_maritime_graph() -> None:
    """清空图实例缓存（pytest 隔离用；conftest 清 saver 缓存后须同步清）。"""
    global _graph_instance
    _graph_instance = None
