"""研判结论回写主控（bridge）——card 推送后把「问答对」插入主控 checkpoint。

为什么是 aupdate_state 而非 nonstream_chat：零 LLM 成本（不跑主控模型），
把本轮研判以 HumanMessage+AIMessage 对的形式追加进 supervisor-auto thread，
主控零成本获得研判上下文；值班员随后在助手问「刚才 T-17 什么情况」，
主控凭这段记忆作答。

as_node 语义（关键）：写为**模型节点**（create_agent 编译图为 "model"，运行时
探测防版本漂移）+ 消息无 tool_calls → 条件边路由 END → next=() 干净态，
后续 nonstream_chat 正常续跑；写错节点名抛 InvalidUpdateError 或留 pending
 分支污染下一轮。

异常铁律：任何失败仅 WARN 返 False——card 已推，回写只是记忆增强，绝不阻断
（30s P2 心跳兜底刷新态势，记忆断一轮无害）。
"""
from __future__ import annotations

import asyncio
import logging

from langchain_core.messages import AIMessage, HumanMessage

from app.agent.subagent.maritime.agent import _model_node_name
from app.core.time import now_bj_aware

logger = logging.getLogger(__name__)

# 无冒号铁律：chat history 文件持久化拿 thread_id 当文件名，Windows 非法
SUPERVISOR_THREAD_ID = "supervisor-auto"

_WRITEBACK_TIMEOUT_SEC = 10.0
_MAX_MD_LEN = 4000          # analysis_md 截断（防 N 目标矩阵撑爆主控上下文）
_MAX_TARGETS_IN_DIGEST = 6  # 提问侧目标摘要行数上限


def _targets_digest(card: dict) -> str:
    """卡片 targets → 逐目标一行摘要（按推送序取前 N，与卡片排序一致）。"""
    lines = []
    for t in (card.get("targets") or [])[:_MAX_TARGETS_IN_DIGEST]:
        lines.append(
            f"- {t.get('tid')}（{t.get('iff', 'unknown')}）："
            f"{t.get('intent_label', '意图待定')}，威胁指数 "
            f"{float(t.get('threat_index') or 0):.2f}"
            f"（{t.get('threat_level_label', '低')}）"
        )
    hidden = len(card.get("targets") or []) - _MAX_TARGETS_IN_DIGEST
    if hidden > 0:
        lines.append(f"（仅列前 {_MAX_TARGETS_IN_DIGEST}，余 {hidden} 略）")
    return "\n".join(lines)


async def writeback_to_supervisor(card: dict, analysis_md: str) -> bool:
    """构建 [海防研判] 问答对并 aupdate_state 进主控 thread。

    消息形态：Human=本轮研判摘要（标注「系统自动研判记录」防主控误当值班员
    提问）；AI=海防智能体分析 markdown（截断保底）。成功返 True；主控未装配
    /任何异常返 False（仅 WARN）。
    """
    # 懒 import：activator ↔ maritime 无模块级耦合，也避免 import 顺序问题
    from app.agent.tracks.activator import get_auto_agent

    try:
        agent = get_auto_agent()
        if agent is None:
            logger.info("[maritime-bridge] 主控 agent 未就绪，本轮跳过回写")
            return False

        ts = now_bj_aware().strftime("%H:%M:%S")
        synthesis = card.get("synthesis") or {}
        question = (
            f"[海防研判 {ts}] {card.get('headline', '')}｜"
            f"全域威胁等级「{synthesis.get('global_level_label', '未知')}」｜"
            f"{card.get('reason', '')}\n"
            f"{_targets_digest(card)}\n"
            "（系统自动研判记录，非值班员提问，无需回复）"
        )
        answer = (analysis_md or "")[:_MAX_MD_LEN]
        await asyncio.wait_for(
            agent.aupdate_state(
                {"configurable": {"thread_id": SUPERVISOR_THREAD_ID}},
                {"messages": [
                    HumanMessage(content=question),
                    AIMessage(content=answer),
                ]},
                as_node=_model_node_name(agent),
            ),
            timeout=_WRITEBACK_TIMEOUT_SEC,
        )
        logger.info("[maritime-bridge] 研判结论已回写主控记忆（%s）", SUPERVISOR_THREAD_ID)
        return True
    except Exception:  # noqa: BLE001 —— 回写是记忆增强，失败绝不阻断推卡
        logger.warning("[maritime-bridge] 回写主控失败（card 已推，不影响）", exc_info=True)
        return False
