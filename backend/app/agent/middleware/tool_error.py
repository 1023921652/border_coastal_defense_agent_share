"""工具异常降级中间件：把 wrap_tool_call 内层异常转成 ToolMessage(status="error")。

背景：create_agent 的 ToolNode 默认 handle_tool_errors 只把 ToolInvocationError
（参数校验错）转成错误 ToolMessage，其余工具异常一律 re-raise 打断整个 graph
（langgraph/prebuilt/tool_node.py::_default_handle_tool_errors）。项目里 MCP 工具
（app/agent/mcp/client.py 的 _CallLogger 只 print 后 re-raise）完全无降级，一旦
抛异常用户看到的是整条流式回答中断（[stream error]）而非降级回答。

语义：
- 工具异常 → on_error 回调产出文案 → 包成 ToolMessage(status="error") 返回，
  agent 循环继续，LLM 看到错误信息后自行调整参数或如实告知用户
- reraise 元组内的异常原样穿透（打断 graph）：
  * TenantContextMissingError：项目铁律（@tool 不吞、走 500，见 _shared/exceptions.py）
  * ToolInvocationError：保留 langgraph 内置「参数错自纠错文案」UX
- GraphBubbleUp（interrupt 协议，Exception 子类）与 asyncio.CancelledError
  （BaseException）恒穿透，不可配置——前者是 langgraph 中断协议，后者是任务取消

装配位置：middleware 列表第一位（langchain factory._chain_tool_call_wrappers
语义 first = outermost），main agent + 5 个 LLM subagent 统一最外层。
"""
from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional, Tuple, Type, Union

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt.tool_node import ToolInvocationError

from app.agent.tool._shared.exceptions import TenantContextMissingError

if TYPE_CHECKING:
    from langgraph.types import Command

logger = logging.getLogger(__name__)

OnError = Callable[["ToolErrorContext"], Union[str, "Awaitable[str]"]]

# 默认穿透白名单：tenant 上下文缺失（系统 bug 走 500）+ 参数校验错（留内置自纠错 UX）
_DEFAULT_RERAISE: Tuple[Type[Exception], ...] = (
    TenantContextMissingError,
    ToolInvocationError,
)

# str(error) 截断长度：防超长 traceback 灌爆 LLM 上下文
_DEFAULT_MSG_MAX_ERR = 200


@dataclass(frozen=True, slots=True)
class ToolErrorContext:
    """工具异常快照（不可变，安全交给用户回调）。

    error 保留原始异常对象，回调可 isinstance 分支做差异化文案。
    """

    tool_name: str
    tool_args: dict
    tool_call_id: str
    error: Exception

    @property
    def error_type(self) -> str:
        return type(self.error).__name__


def _default_on_error(ctx: ToolErrorContext) -> str:
    """内置降级文案：对齐项目「⚠️」约定 + 主 agent 工作准则 4（错误字符串如实转告）。"""
    err_text = str(ctx.error)[:_DEFAULT_MSG_MAX_ERR]
    return (
        f"⚠️ 工具 {ctx.tool_name} 执行失败"
        f"（{ctx.error_type}: {err_text}）。"
        f"该错误不可通过原样重试解决，请勿以相同参数重复调用；"
        f"可改用其他工具或参数，或如实告知用户该项信息暂时不可用。"
    )


class ToolErrorMiddleware(AgentMiddleware):
    """工具异常 → on_error 文案 → ToolMessage(status="error")，agent 不打断。"""

    def __init__(
        self,
        *,
        on_error: Optional[OnError] = None,
        reraise: Union[Type[Exception], Tuple[Type[Exception], ...]] = _DEFAULT_RERAISE,
    ) -> None:
        super().__init__()
        self._on_error = on_error
        # 单类归一为 tuple（照抄官方 ToolRetryMiddleware 参数归一风格）
        self._reraise: Tuple[Type[Exception], ...] = (
            (reraise,) if isinstance(reraise, type) else tuple(reraise)
        )

    # ==========================================
    # 共用辅助
    # ==========================================
    @staticmethod
    def _tool_name(request: ToolCallRequest) -> str:
        if request.tool is not None:
            return request.tool.name
        return request.tool_call["name"]

    def _make_ctx(self, request: ToolCallRequest, exc: Exception) -> ToolErrorContext:
        return ToolErrorContext(
            tool_name=self._tool_name(request),
            tool_args=dict(request.tool_call.get("args") or {}),
            tool_call_id=request.tool_call["id"],
            error=exc,
        )

    def _sync_fallback(self, ctx: ToolErrorContext) -> str:
        """sync 路径求值 on_error：async 回调无法安全求值 → close 后降级默认文案。

        on_error 自身异常同样降级（错误处理的错误绝不打断主流程）。
        """
        if self._on_error is None:
            return _default_on_error(ctx)
        try:
            result = self._on_error(ctx)
        except Exception:
            logger.exception(
                "on_error callback failed (tool=%s), fallback to default message",
                ctx.tool_name,
            )
            return _default_on_error(ctx)
        if inspect.iscoroutine(result):
            # sync 路径无法 await：显式 close 防 "coroutine was never awaited" 警告
            result.close()
            logger.warning(
                "on_error is async but tool ran in sync path (tool=%s), "
                "fallback to default message",
                ctx.tool_name,
            )
            return _default_on_error(ctx)
        return str(result)

    async def _aresolve_on_error(self, ctx: ToolErrorContext) -> str:
        """async 路径求值 on_error：sync/async 回调双兼容；回调自身异常降级默认文案。"""
        if self._on_error is None:
            return _default_on_error(ctx)
        try:
            result = self._on_error(ctx)
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except Exception:
            logger.exception(
                "on_error callback failed (tool=%s), fallback to default message",
                ctx.tool_name,
            )
            return _default_on_error(ctx)

    def _build_error_message(self, content: str, ctx: ToolErrorContext) -> ToolMessage:
        return ToolMessage(
            content=content,
            name=ctx.tool_name,
            tool_call_id=ctx.tool_call_id,
            status="error",
        )

    # ==========================================
    # sync 钩子（防御性兜底；项目全 async，正常不走）
    # ==========================================
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], "Union[ToolMessage, Command[Any]]"],
    ) -> "Union[ToolMessage, Command[Any]]":
        try:
            return handler(request)
        except GraphBubbleUp:
            # interrupt 协议放行：Exception 子类，必须显式前置（langgraph 同款处理）
            raise
        except Exception as exc:
            # CancelledError 是 BaseException，天然不进这里
            if isinstance(exc, self._reraise):
                raise
            ctx = self._make_ctx(request, exc)
            logger.exception(
                "tool %s failed (degraded to error ToolMessage)", ctx.tool_name
            )
            return self._build_error_message(self._sync_fallback(ctx), ctx)

    # ==========================================
    # async 钩子（生产主路径）
    # ==========================================
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[
            [ToolCallRequest], "Awaitable[Union[ToolMessage, Command[Any]]]"
        ],
    ) -> "Union[ToolMessage, Command[Any]]":
        try:
            return await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            if isinstance(exc, self._reraise):
                raise
            ctx = self._make_ctx(request, exc)
            logger.exception(
                "tool %s failed (degraded to error ToolMessage)", ctx.tool_name
            )
            content = await self._aresolve_on_error(ctx)
            return self._build_error_message(content, ctx)
