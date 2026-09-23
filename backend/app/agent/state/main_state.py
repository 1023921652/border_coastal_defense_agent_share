"""Agent 全局状态 schema。

CustomAgentState 是 langgraph agent 的 state_schema（TypedDict），定义 graph 节点间传递的字段。

请求级用户上下文（tenant_id / user_id / scopes / roles）**不通过 state 传递**：
- 主路径：contextvar（`app/core/tenant.py::with_tenant_context` 包裹 agent.ainvoke）
- 兜底：`config["configurable"]`（子代理跨 task 时由 propagate_tenant_context_from_config 重建 contextvar）

state 里保留这 4 个字段是**调试/审计**用途（langgraph devtools 可见），不作为隔离主通道。
字段缺失（NotRequired）表示 task 请求路径（直走 LLM 不进 agent），不应触发 repository。
"""
from typing import List, Optional

from langchain.agents import AgentState
from typing_extensions import NotRequired, TypedDict


class CustomAgentState(AgentState):
    """Agent 状态 schema（TypedDict）。langgraph 在 graph 节点间传递此结构的副本。

    请求级用户上下文字段（仅用于调试/审计，隔离主通道是 contextvar）：
    - user_id: 当前请求用户 ID（None 表示 task 请求，未注入用户上下文）
    - tenant_id: 当前请求企业 ID
    - scopes: 当前请求持有的权限 scope 列表
    - roles: 当前请求的角色名列表

    偏好学习水位字段（app/agent/middleware/preference_summarization 消费，
    随 Redis checkpoint 持久化）：
    - pref_last_summarized_count: 上次总结时已处理的用户消息数（None = 从未
      总结）。每满 user_prefs_summarize_threshold 条新用户消息触发一次增量
      总结；裁剪后重对齐到保留后缀的 HumanMessage 数（防计数漂移）。
    """

    user_id: NotRequired[Optional[int]]
    tenant_id: NotRequired[Optional[int]]
    scopes: NotRequired[List[str]]
    roles: NotRequired[List[str]]
    pref_last_summarized_count: NotRequired[Optional[int]]
