"""route_to_maritime / route_to_maritime_consult @tool —— 主控侧海防双工具。

- route_to_maritime：触发一轮完整研判（算子 + 门禁 + 海防智能体 + 推卡）
- route_to_maritime_consult：把值班员问题转发给海防智能体，凭历史研判记忆作答
"""

from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.subagent.maritime.agent import consult_maritime_agent
from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.subagent.maritime.service import ainvoke_maritime

logger = logging.getLogger(__name__)


@tool
async def route_to_maritime() -> str:
    """多目标海防研判：对时间窗内全部目标并行执行意图识别与威胁评估（确定性算子），
    经推送门禁判定后由海防智能体生成分析、装配研判卡片推送到指控大屏。

    适用场景：值班员需要**最新研判**（「当前海上态势」「研判一下所有目标」）时调用。
    注意：系统已按航迹自动研判推卡，结论以 [海防研判 HH:MM:SS] 记录出现在你的
    对话历史，可直接引用；就**历史态势/研判结论追问**（「T-17 最近什么情况」
    「刚才为什么升级」）请改用 route_to_maritime_consult（凭记忆作答，快）。

    返回：研判矩阵摘要 + 海防智能体分析要点（markdown）或 ⚠️ 失败说明。
    """
    logger.info("route_to_maritime called")
    try:
        result = await ainvoke_maritime()
    except MaritimeError as e:
        logger.warning("maritime failed: code=%s detail=%s", e.error_code, e.detail)
        return f"⚠️ 海防研判失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in route_to_maritime")
        return f"⚠️ 海防研判失败 [M_UNKNOWN]：{type(e).__name__}: {e}"

    matrix = result["matrix"]
    if not matrix:
        return "时间窗内无目标航迹，无需研判"

    lines = []
    for tid, m in sorted(matrix.items(), key=lambda kv: -kv[1].get("threat_score", 0)):
        status = "" if m.get("status") == "ok" else "（研判降级）"
        lines.append(
            f"- {tid}（{m.get('flag', 'unknown')}）：{m.get('intent', '未知')}"
            f"（置信 {m.get('confidence', 0):.2f}）/ 威胁 {m.get('threat_score', 0)} 分"
            f"（{m.get('threat_level')}）{status}"
        )
    card = result.get("card")
    if card:
        synth = card.get("synthesis") or {}
        head = (
            f"研判结论：{card.get('headline', '')}\n"
            f"全域态势指数 {synth.get('global_index', 0)}/100：{synth.get('text', '')}\n"
            f"关注顺序：{' > '.join(synth.get('focus_order') or []) or '无'}\n"
            f"推送通道：{card.get('priority')}（{result.get('gate_reason', '')}）\n"
        )
    else:
        head = "本轮门禁静默（无显著变化且未到心跳），卡片未推送\n"

    logger.info("route_to_maritime done: targets=%d elapsed=%.1fs",
                len(matrix), result.get("elapsed", 0))
    return head + "\n目标研判矩阵：\n" + "\n".join(lines)


@tool
async def route_to_maritime_consult(question: str) -> str:
    """海防态势咨询：把值班员的问题转发给海防研判智能体，凭其历史研判记忆作答
    （跨轮研判趋势/重复事件，不重跑算子，快）。

    适用场景：就**历史态势/研判结论**追问——「T-17 最近什么情况」「刚才为什么
    升级 P0」「哪个目标有持续越界趋势」；需要**最新研判**时用 route_to_maritime。

    Args:
        question: 值班员的问题原文（保留目标编号等细节，不要改写）。

    返回：海防智能体基于历史研判记忆的回答，或 ⚠️ 失败说明。
    """
    logger.info("route_to_maritime_consult called: %s", question[:80])
    try:
        answer = await consult_maritime_agent(question)
    except MaritimeError as e:
        logger.warning("consult failed: code=%s detail=%s", e.error_code, e.detail)
        return f"⚠️ 海防咨询失败 [{e.error_code}]：{e.user_msg}（{e.detail or '无详情'}）"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.exception("unexpected error in route_to_maritime_consult")
        return f"⚠️ 海防咨询失败 [M_UNKNOWN]：{type(e).__name__}: {e}"
    logger.info("route_to_maritime_consult done: %d chars", len(answer))
    return answer
