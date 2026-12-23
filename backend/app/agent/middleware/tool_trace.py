"""主控智能体工具调用 span 埋点中间件（L1 链路追踪·主控咨询轮数据源）。

awrap_tool_call 拦截主 agent 全部工具调用（route_to_* / time / ui_* / op_coa /
MCP 动态名），照抄 operators._acall 的 _audit 范式 record_span：interface=工具
名、agent="supervisor"、stage_no=1（Ⅰ 主控阶段叙事）。trace_id 不传自动取
contextvar（consult 轮=supervisor-consult trace；调度变体=supervisor-activation
trace，合一红利）——工具内部算子 httpx 调用（如 refresh_maritime_assessment →
三算子）经 _audit 自动落同一 trace，链路天然贯通。

装配位置铁律：必须在 ToolErrorMiddleware **之后**（awrap_tool_call 洋葱
ToolError 在外层）——工具异常先被本层记 ok=False 后 re-raise，再由外层
ToolError 兜底转降级 ToolMessage；若放 ToolError 外层则只见降级后的正常
返回、永远记不出失败。只实现 awrap（项目全 async，main agent 无 sync 调用
路径——同偏好三件套仅 async 钩子的策略）。
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest

from app.trace import recorder

if TYPE_CHECKING:
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

logger = logging.getLogger(__name__)

# 工具名 → 中文叙事名（前端 OPERATOR_LABELS 镜像源，改名双端同步）；
# MCP 工具名动态不枚举，miss 回退「工具调用 {名}」落 L1「链路支撑」桶
_TOOL_TITLES: dict[str, str] = {
    "route_to_maritime_consult": "海防咨询智能体",
    "route_to_coa": "生成处置方案",
    "route_to_rag_search": "检索知识库",
    "route_to_weather": "查询气象",
    "op_coa": "处置方案算子直调",
    "get_current_time": "查询当前时间",
    "ui_open_panel": "打开面板",
    "ui_close_panel": "关闭面板",
    "ui_toggle_maximize": "切换面板最大化",
    "ui_minimize_panel": "最小化面板",
    "ui_toggle_sidebar": "切换侧边栏",
}


def _tool_name(request: ToolCallRequest) -> str:
    """工具名提取（照抄 ToolErrorMiddleware._tool_name：tool 优先、call 兜底）。"""
    if request.tool is not None:
        return request.tool.name
    return request.tool_call.get("name") or ""


def _record(
    tool_name: str,
    args: dict,
    *,
    ok: bool,
    duration_ms: float,
    output_text: str | None = None,
    error: Exception | None = None,
) -> None:
    """span 埋点（record_span 纯内存永不抛——既有保证；input/output_summary
    超长由 recorder _truncate 384 截断兜底；失败路径 output_text=None →
    output_summary=None，结果上下文由 error 承载）。"""
    recorder.record_span(
        interface=tool_name,
        name=_TOOL_TITLES.get(tool_name, f"工具调用 {tool_name}"),
        agent="supervisor",
        stage_no=1,
        ok=ok,
        duration_ms=duration_ms,
        input_summary=f"args={args}",
        output_summary=output_text,
        request=args,
        response={"output": output_text} if output_text is not None else None,
        error=str(error) if error else None,
    )


class ToolTraceMiddleware(AgentMiddleware):
    """主 agent 工具调用 → trace span（L1 链路追踪 consult 轮数据源）。"""

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], "Awaitable[ToolMessage | Command[Any]]"],
    ) -> "ToolMessage | Command[Any]":
        tool_name = _tool_name(request)
        args = dict(request.tool_call.get("args") or {})
        t0 = time.perf_counter()
        try:
            result = await handler(request)
        except Exception as e:
            # 先记真实异常再 re-raise：外层 ToolError 兜底转降级 ToolMessage
            # 的语义不变（reraise 白名单异常同样先留痕后穿透）
            _record(
                tool_name, args,
                ok=False, duration_ms=(time.perf_counter() - t0) * 1000, error=e,
            )
            raise
        # 兼容 ToolMessage（.content）与裸 str（chat/service 流式循环同款范式）
        output_text = str(getattr(result, "content", result))
        _record(
            tool_name, args,
            ok=True, duration_ms=(time.perf_counter() - t0) * 1000,
            output_text=output_text,
        )
        return result
