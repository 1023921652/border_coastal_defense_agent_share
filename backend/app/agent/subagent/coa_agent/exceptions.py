"""方案生成智能体异常体系（沿用 6 文件范式）。"""

from __future__ import annotations

from app.agent.tool._shared.exceptions import ToolSharedError


class CoaAgentError(ToolSharedError):
    """方案生成智能体错误基类（LLM 调用失败/空输出等）。"""

    error_code = "C_COA_ERROR"
    user_msg = "处置方案生成失败"
