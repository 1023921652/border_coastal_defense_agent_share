"""海防研判 StateGraph——确定性编排图（LLM 智能都在算子里，流程固定）。

```
START → prepare → [Send×N] intent → join → [Send×N] threat → gate → assemble → END
                                                                └→ END（skip，静默）
```

- Send API（map-reduce）+ **显式 join 节点**：Send 节点的条件出边按实例求值
  （每个 intent 实例完成各触发一次路由，各自只见部分 state），链式 Send fanout
  会 N² 放大算子调用。普通节点会把并行写收敛为单实例再进下一 superstep——
  join 空节点先收敛全部意图结果，再 fanout threat，保证每目标只调一次
- intent/threat 节点收到的是 Send arg（私有输入），返回值经 merge_dicts
  reducer 合并进共享 state（并行写安全）
- 算子节点 wrapper：单目标失败 → {status: failed} 降级，不阻断整图
  （其余目标照常出矩阵，卡片标注「研判降级」）；Semaphore 限流防打爆 operator
- 图不配 checkpointer：每轮全量解算，无会话语义
"""

from __future__ import annotations

import asyncio
import logging

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agent.subagent.maritime.assembly import assemble_card
from app.agent.subagent.maritime.gate import GateDecision, TargetSnapshot, evaluate
from app.agent.subagent.maritime.state import MaritimeState
from app.agent.tool._shared.exceptions import OperatorError
from app.agent.tool._shared.operators import af_intent, af_threat
from app.agent.tracks.window import track_registry
from app.core.config import settings

logger = logging.getLogger(__name__)

# Send 并行限流（跨节点共享：intent 与 threat 同一时刻总量受控）
_operator_sem = asyncio.Semaphore(settings.maritime_operator_concurrency)


# ============ prepare：快照目标列表入 state ============


async def prepare_node(state: MaritimeState) -> dict:
    """时间窗快照 → targets 列表（含各目标 track_window 与最新点摘要）。"""
    snap = await track_registry.snapshot()
    targets = [
        {
            "target_id": tid,
            "track_window": pts,
            "latest": pts[-1],
        }
        for tid, pts in snap.items()
        if pts
    ]
    return {"targets": targets, "intent_results": {}, "threat_results": {}}


def _fanout_intent(state: MaritimeState) -> list[Send]:
    return [Send("intent", {"target": t}) for t in state["targets"]]


# ============ intent / threat 算子节点（Send 私有输入） ============


async def intent_node(payload: dict) -> dict:
    t = payload["target"]
    tid = t["target_id"]
    async with _operator_sem:
        try:
            result = await af_intent(tid, t["track_window"])
            return {"intent_results": {tid: result}}
        except OperatorError as e:
            logger.warning("[maritime] %s 意图算子降级：%s", tid, e)
            return {"intent_results": {tid: {"intent": "未知", "confidence": 0.0,
                                             "triggers": [], "status": "failed"}}}


def _fanout_threat(state: MaritimeState) -> list[Send]:
    # join 节点收敛后 state 已含全部意图结果
    sends = []
    for t in state["targets"]:
        tid = t["target_id"]
        sends.append(Send("threat", {
            "target": t,
            "intent_result": state["intent_results"].get(tid) or {},
        }))
    return sends


async def threat_node(payload: dict) -> dict:
    t = payload["target"]
    tid = t["target_id"]
    intent = payload["intent_result"]
    async with _operator_sem:
        try:
            result = await af_threat(tid, t["track_window"], intent)
            result["_intent"] = intent  # 装配节点要用（避免二次查询）
            return {"threat_results": {tid: result}}
        except OperatorError as e:
            logger.warning("[maritime] %s 威胁算子降级：%s", tid, e)
            return {"threat_results": {tid: {"threat_score": 0, "threat_level": "low",
                                             "factors": [], "status": "failed",
                                             "_intent": intent}}}


# ============ join：收敛意图并行写（空节点，见模块 docstring） ============


async def join_intent_node(state: MaritimeState) -> dict:
    """no-op：普通节点把同 superstep 的并行写收敛为单实例，barrier 语义。"""
    return {}


# ============ gate：推送门禁 ============


def _build_matrix(state: MaritimeState) -> dict[str, TargetSnapshot]:
    """意图 + 威胁结果 → gate 输入矩阵。"""
    matrix: dict[str, TargetSnapshot] = {}
    for t in state["targets"]:
        tid = t["target_id"]
        threat = state["threat_results"].get(tid) or {}
        intent = threat.get("_intent") or state["intent_results"].get(tid) or {}
        latest = t["latest"]
        status = "failed" if (threat.get("status") == "failed" or intent.get("status") == "failed") else "ok"
        matrix[tid] = TargetSnapshot(
            target_id=tid,
            flag=latest.get("flag", "unknown"),
            intent=intent.get("intent", "未知"),
            confidence=float(intent.get("confidence") or 0.0),
            threat_score=int(threat.get("threat_score") or 0),
            threat_level=threat.get("threat_level", "low"),
            anomaly_tags=latest.get("anomaly_tags", []),
            status=status,
        )
    return matrix


async def gate_node(state: MaritimeState) -> dict:
    matrix = _build_matrix(state)
    decision: GateDecision = evaluate(matrix)
    if decision.passed:
        logger.info("[maritime] gate 放行 %s：%s", decision.priority, decision.reason)
    return {
        "matrix": {tid: vars(s) for tid, s in matrix.items()},
        "gate_passed": decision.passed,
        "priority": decision.priority,
        "gate_reason": decision.reason,
    }


def _route_after_gate(state: MaritimeState) -> str:
    return "assemble" if state.get("gate_passed") else END


# ============ assemble：态势装配与推送 ============


async def assemble_node(state: MaritimeState) -> dict:
    matrix = state.get("matrix") or {}
    card = await assemble_card(
        matrix=matrix,
        priority=state.get("priority", "P2"),
        reason=state.get("gate_reason", ""),
        targets_meta={t["target_id"]: t for t in state["targets"]},
    )
    return {"card": card}


# ============ 图构建 ============


def build_maritime_graph():
    g = StateGraph(MaritimeState)
    g.add_node("prepare", prepare_node)
    g.add_node("intent", intent_node)
    g.add_node("join", join_intent_node)
    g.add_node("threat", threat_node)
    g.add_node("gate", gate_node)
    g.add_node("assemble", assemble_node)

    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", _fanout_intent, ["intent"])
    g.add_edge("intent", "join")
    g.add_conditional_edges("join", _fanout_threat, ["threat"])
    g.add_edge("threat", "gate")
    g.add_conditional_edges("gate", _route_after_gate, ["assemble", END])
    g.add_edge("assemble", END)
    return g.compile()


# 模块级编译单例（图不可变，编译一次）
maritime_app = build_maritime_graph()
