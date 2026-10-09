"""route_to_maritime @tool —— 主控调用海防研判子图的入口。"""

from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.agent.subagent.maritime.exceptions import MaritimeError
from app.agent.subagent.maritime.service import ainvoke_maritime

logger = logging.getLogger(__name__)


@tool
async def route_to_maritime() -> str:
    """多目标海防研判：对时间窗内全部目标并行执行意图识别与威胁评估（LLM 算子），
    经推送门禁判定后装配研判卡片推送到指控大屏。

    适用场景：
    - 收到 [态势事件] 系统消息（1Hz 增量航迹激活）→ 立即调用本工具
    - 值班员询问「当前海上态势 / 研判一下所有目标」→ 调用本工具

    返回：研判矩阵摘要（markdown，给主控 LLM 阅读）或 ⚠️ 失败说明。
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
            f"全域态势指数 {synth.get('global_index', 0)}/100：{synth.get('text', '')}\n"
            f"关注顺序：{' > '.join(synth.get('focus_order') or []) or '无'}\n"
            f"推送通道：{card.get('priority')}（{result.get('gate_reason', '')}）\n"
        )
    else:
        head = "本轮门禁静默（无显著变化且未到心跳），卡片未推送\n"

    logger.info("route_to_maritime done: targets=%d elapsed=%.1fs",
                len(matrix), result.get("elapsed", 0))
    return head + "\n目标研判矩阵：\n" + "\n".join(lines)
