"""文书与报告生成智能体异常体系（沿用 6 文件范式）。"""

from __future__ import annotations

from app.agent.tool._shared.exceptions import ToolSharedError


class ReportAgentError(ToolSharedError):
    """文书与报告生成智能体错误基类（LLM 调用失败/空输出等）。"""

    error_code = "C_REPORT_ERROR"
    user_msg = "任务简报生成失败"
