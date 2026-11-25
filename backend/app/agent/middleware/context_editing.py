"""上下文编辑中间件（项目层薄封装官方类，固化工业默认参数）。

官方实现：langchain/agents/middleware/context_editing.py（langchain 1.3.11）。
薄封装理由：统一项目默认值（trigger=20_000 / keep=3 / clear_tool_inputs=True）、
隔离 langchain 升级 API 漂移、main agent 装配点参数单一来源。

语义：wrap_model_call 层对**本次 model call 的消息副本**（deepcopy + override）
应用编辑，不写回 state/checkpoint——checkpoint 与 chat_history 持久化保持原文，
用户偏好总结读到的也是未编辑消息；每次调用重新清一遍（幂等无害）。
token 计数走 count_tokens_approximately（字符串级近似，粗粒度阈值可容忍）。

装配位置（main agent 7 元素序，first=outermost）：ModelRetryMiddleware 之前
（ModelRetry 固定列表最后 = 洋葱最内层铁律不变）；Orphan 清洗（before_model）
先于本层执行，配对 AIMessage 匹配更可靠。

已知限制（接受，记录于 CLAUDE.md「Agent 中间件」段）：
1. 官方 wrap_model_call 无条件 deepcopy 全量消息（未超阈值也拷贝）——
   长会话毫秒级成本，profiling 后再议
2. 编辑只省 provider token，不缩 checkpoint / Redis 体积
"""
from __future__ import annotations

from typing import Literal, Sequence

from langchain.agents.middleware.context_editing import (
    ClearToolUsesEdit,
    ContextEditingMiddleware as _BaseContextEditingMiddleware,
)


class ContextEditingMiddleware(_BaseContextEditingMiddleware):
    """main agent 上下文编辑：超 20k token 清除旧 tool 结果（保留最近 3 个）。

    触发后把 keep 之外的 ToolMessage content 替换为 placeholder（不删消息、
    不破坏 AIMessage(tool_calls)↔ToolMessage 配对），clear_tool_inputs=True
    时配对 AIMessage 的 tool_call args 清空为 {}——工具输入参数往往是长 JSON，
    与结果一并回收。exclude_tools 空即全部工具参与清除。
    """

    def __init__(
        self,
        *,
        trigger: int = 800000,
        keep: int = 30,
        clear_tool_inputs: bool = True,
        exclude_tools: Sequence[str] = (),
        placeholder: str = "[cleared]",
        token_count_method: Literal["approximate", "model"] = "approximate",
    ) -> None:
        super().__init__(
            edits=[
                ClearToolUsesEdit(
                    trigger=trigger,
                    keep=keep,
                    clear_tool_inputs=clear_tool_inputs,
                    exclude_tools=exclude_tools,
                    placeholder=placeholder,
                )
            ],
            token_count_method=token_count_method,
        )
