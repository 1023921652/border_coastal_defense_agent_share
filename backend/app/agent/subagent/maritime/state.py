"""海防研判 StateGraph 的 State 定义。

仓库首个手写 LangGraph 图（非 create_agent LLM agent）：
- 意图/威胁两节点经 Send 并行执行，多目标同时写同名 key
- **dict 字段必须显式 reducer**（merge_dicts）：裸 dict 在并行写时是
  last-write-wins，会互相覆盖只剩一个目标的结果
- 图不配 checkpointer（无状态，每轮全量解算），reducer 无需可 pickle
"""

from __future__ import annotations

from typing import Annotated, TypedDict


def merge_dicts(left: dict | None, right: dict | None) -> dict:
    """官方 dict 合并 reducer：并行 Send 节点的结果按键合并。"""
    if left is None:
        left = {}
    if right is None:
        right = {}
    return {**left, **right}


class MaritimeState(TypedDict):
    """全图共享状态。

    targets        prepare 填充：[{target_id, track_window, latest}]，后续节点只读
    intent_results {target_id: 算子输出 dict}（Send 并行合并）
    threat_results {target_id: 算子输出 dict}（Send 并行合并）
    matrix         gate 前构建的研判矩阵 {target_id: {flag,intent,confidence,...}}（gate 填充）
    gate_passed    门禁是否放行
    priority       放行优先级 P0/P1/P2（skip 时为空串）
    gate_reason    命中原因（人话，进卡片 reason 字段）
    synthesis      assemble 填充：综合算子输出（失败为规则降级版）
    card_targets   assemble 填充：卡片 targets 数组（研判结论 + 最新位置）
    agent_result   analyze_node 填充：海防智能体输出（失败/降级为 None）
    analysis_md    analyze_node 填充：分析 markdown（降级为模板拼装版，仍回写主控）
    card           analyze_node 装配产物研判卡片（gate 未放行为 None）
    """

    targets: list[dict]
    intent_results: Annotated[dict, merge_dicts]
    threat_results: Annotated[dict, merge_dicts]
    matrix: dict
    gate_passed: bool
    priority: str
    gate_reason: str
    synthesis: dict
    card_targets: list
    agent_result: dict | None
    analysis_md: str | None
    card: dict | None
