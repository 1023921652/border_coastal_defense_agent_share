"""海防研判轮 @tool —— 主控调度变体的定时研判入口（唯一挂载工具）。

ainvoke_maritime 封装为主控工具：定时激活的 HumanMessage 要求调用本工具，
工具 await 研判全程（算子 + 态势分析智能体文案 + 推卡 + bridge 回写）后
返回极简确认——主控无需再输出内容（收尾轮空转最小化，节拍时延最低、
态势推送次数最大化）。

铁律：永不抛（@tool 语义，MaritimeError/未知异常全吞返文案）；仅挂调度
变体（build_scheduled_agent 显式装配），值班员对话实例不挂——前端结构性
隔离，不可误触发完整研判轮；研判咨询走 route_to_maritime_consult。
"""
from __future__ import annotations

import logging
import time

from langchain_core.tools import tool

logger = logging.getLogger(__name__)


@tool
async def run_maritime_round() -> str:
    """执行一轮完整海防研判（全时间窗目标：意图/威胁算子 + 态势综合 + AI 文案 +
    态势卡推送指控 + 主控记忆回写）。用于系统定时研判节拍；执行完成后态势卡
    已自动推送，无需复述结果，直接结束当前轮次即可。
    """
    # 延迟 import 断环（route_to_coa 范式）：tool → service → graph → situation_agent
    from app.agent.subagent.maritime.exceptions import MaritimeError
    from app.agent.subagent.maritime.service import ainvoke_maritime

    started = time.monotonic()
    try:
        result = await ainvoke_maritime()
        syn = (result.get("card") or {}).get("synthesis") or {}
        return (
            f"✅ 本轮海防研判完成：目标 {len(result.get('matrix') or {})} 个，"
            f"全域威胁等级「{syn.get('globalLevelLabel') or '-'}」，态势卡已推送"
            f"（{time.monotonic() - started:.1f}s）。无需输出任何总结。"
        )
    except MaritimeError as e:
        if e.error_code == "M_NO_DATA":  # 窗口空是常态
            return "ℹ️ 本轮无研判数据（航迹窗口为空），态势卡未更新。无需处理，直接结束。"
        logger.warning(
            "[maritime-round-tool] 研判失败 code=%s detail=%s",
            e.error_code, e.detail,
        )
        return f"⚠️ 本轮研判失败（{e.error_code}），下一拍自然重试。无需输出总结。"
    except Exception as e:  # noqa: BLE001 —— @tool 永不抛
        logger.warning("[maritime-round-tool] 研判异常", exc_info=True)
        return f"⚠️ 本轮研判异常（{type(e).__name__}），下一拍自然重试。无需输出总结。"
