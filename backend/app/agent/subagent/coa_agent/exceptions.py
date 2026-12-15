"""方案生成智能体异常体系（沿用 6 文件范式）。"""

from __future__ import annotations

from app.agent.tool._shared.exceptions import ToolSharedError


class CoaAgentError(ToolSharedError):
    """方案生成智能体错误基类（LLM 调用失败/空输出等）。"""

    error_code = "C_COA_ERROR"
    user_msg = "处置方案生成失败"


class PlanAgentError(CoaAgentError):
    """方案生成智能体（LLM 路径）失败：构建/LLM/超时/结构化校验拒。

    service 层捕获后回退纯算子链（用户裁定：方案必达，指挥端永远有方案）。
    """

    error_code = "C_PLAN_AGENT_ERROR"
    user_msg = "方案生成智能体失败（已回退算子方案）"
