"""model 调用防护中间件（项目层薄封装官方类，固化工业默认参数）。

官方实现：langchain/agents/middleware/model_retry.py 与 model_call_limit.py
（langchain 1.3.11）。薄封装理由：统一项目默认值（on_failure="error"、
retry_on 收紧为 provider 异常）、隔离 langchain 升级 API 漂移、
6 处装配点（main + 5 个 LLM subagent）参数单一来源。

装配顺序（middleware 列表 first=outermost，factory._chain_model_call_handlers）：
ModelRetryMiddleware 固定放列表**最后** = wrap_model_call 洋葱最内层——只包真正的
provider 调用（bind_tools + ainvoke），外层项目中间件（Orphan 清洗 / 偏好注入）
的业务异常不会被误重试；ModelCallLimitMiddleware 用 before/after_model 独立 node
（不参与 model 洋葱），放 ToolErrorMiddleware 之后（before_model 链首位，超限
jump end 优先于偏好总结水位逻辑执行）。

已知限制（接受，记录于 CLAUDE.md「Agent 中间件」段）：
1. 流式中途失败重试时已发出的 token 无法撤回，第二次回答完整再流（重复内容）；
   连接期失败（首 token 前）占多数，重试无害
2. limit "end" 注入的消息不经 chat model → 无 stream 事件，前端表现为回答静默截止
3. 重试退避默认 1s/2s/4s（±25% jitter）期间 SSE 静默
4. subagent 各自 recursion_limit（25/15/12/20）比 run_limit=50 更先触发，
   limit 对 subagent 是防 recursion_limit 配置漂移的冗余兜底
"""
from __future__ import annotations

from typing import Any, Optional

import openai
from langchain.agents.middleware.model_call_limit import (
    ModelCallLimitMiddleware as _BaseCallLimit,
)
from langchain.agents.middleware.model_retry import (
    ModelRetryMiddleware as _BaseRetry,
)


class ModelRetryMiddleware(_BaseRetry):
    """model 调用重试：max_retries=3，只重试 provider 异常，耗尽冒泡（on_failure="error"）。

    on_failure 固化为 "error"：流式下官方默认 "continue" 返回的错误 AIMessage 不经
    chat model callback → 无 stream 事件，前端只看到半截回答 + 正常 [DONE]，且
    checkpoint（错误 AIMessage）与 chat_history（半截文本）双写不一致。"error" 走
    chat service 现有 except openai.APIError → SSE error chunk + 正常收尾。

    retry_on 默认收紧为 (openai.APIError,)：层级覆盖 RateLimitError / 超时 / 连接 /
    5xx（APIError ← APIConnectionError ← APITimeoutError；APIStatusError ←
    RateLimitError 等），三个 provider（dashscope / deepseek / token_plan）全走
    openai SDK；业务 bug 立即冒泡不浪费退避时间。

    退避保持官方默认（1s/2s/4s ±25% jitter，cap 60s）；测试传 initial_delay=0.0 加速。
    """

    def __init__(self, *, max_retries: int = 3, **kwargs: Any) -> None:
        kwargs.setdefault("retry_on", (openai.APIError,))
        kwargs.setdefault("on_failure", "error")
        super().__init__(max_retries=max_retries, **kwargs)


class ModelCallLimitMiddleware(_BaseCallLimit):
    """单 run model 调用上限：run_limit=50，超限注入提示消息并正常 END（exit_behavior="end"）。

    run 语义：UntrackedValue channel，每 invoke/astream 归零、不写 checkpoint
    （thread_limit 才是跨 run 累计，默认不用）。"end" 收尾 = 注入
    AIMessage("Model call limits exceeded...") + jump_to="end"（EphemeralValue）
    → graph 正常 END（非异常）；state 扩展 ModelCallLimitState 由 create_agent
    自动合并，与 CustomAgentState 无字段冲突。
    """

    def __init__(
        self,
        *,
        run_limit: int = 50,
        exit_behavior: str = "end",
        thread_limit: Optional[int] = None,
    ) -> None:
        super().__init__(
            thread_limit=thread_limit,
            run_limit=run_limit,
            exit_behavior=exit_behavior,
        )
