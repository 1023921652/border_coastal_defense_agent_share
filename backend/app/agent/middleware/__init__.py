"""Agent 中间件包：消息清洗 + 工具异常降级 + model 防护（重试 / 限额）+ 用户偏好学习 + 上下文编辑。

- OrphanToolCallSanitizerMiddleware：剔除孤儿 tool_calls（防 OpenAI 400）
- ToolErrorMiddleware：工具异常降级（on_error 文案 → ToolMessage(status="error")，agent 不打断）
- ToolTraceMiddleware：主 agent 工具调用 trace span 埋点（L1 链路追踪
  主控咨询轮数据源；须装在 ToolError 之后——异常先留痕再被外层兜底）
- ModelRetryMiddleware / ModelCallLimitMiddleware：model 调用重试与单 run 限额
  （官方类薄封装，装配顺序与已知限制见 model_guards.py 模块注释）
- PreferenceInjectionMiddleware：偏好档案注入 SystemMessage（幂等整体替换）
- PreferenceSummarizationMiddleware：水位触发后台偏好总结 + 裁剪 checkpoint
- ContextEditingMiddleware：超 token 阈值清除旧 tool 结果（官方类薄封装，
  请求副本语义与已知限制见 context_editing.py 模块注释）
"""
from app.agent.middleware.context import OrphanToolCallSanitizerMiddleware
from app.agent.middleware.context_editing import ContextEditingMiddleware
from app.agent.middleware.model_guards import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from app.agent.middleware.preference_injection import PreferenceInjectionMiddleware
from app.agent.middleware.preference_summarization import (
    PreferenceSummarizationMiddleware,
)
from app.agent.middleware.tool_error import ToolErrorMiddleware
from app.agent.middleware.tool_trace import ToolTraceMiddleware

__all__ = [
    "ContextEditingMiddleware",
    "ModelCallLimitMiddleware",
    "ModelRetryMiddleware",
    "OrphanToolCallSanitizerMiddleware",
    "PreferenceInjectionMiddleware",
    "PreferenceSummarizationMiddleware",
    "ToolErrorMiddleware",
    "ToolTraceMiddleware",
]
