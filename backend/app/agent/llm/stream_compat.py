"""v3 流式协议兼容 shim：净化 tool_call_chunk 的空串 name/id。

背景（langchain-core 1.4.8 的 v3 事件桥缺陷）：
`astream_events(version="v3")` 会把 BaseChatModel 的流式 chunk 经
`_compat_bridge.achunks_to_events` 转成协议事件（message-start /
content-block-delta / message-finish），再由
`chat_model_stream` 的分片聚合逻辑合并回最终 AIMessage。两处合并
字段时都用 `is not None` 判断——而 langchain-openai 的流式 tool_call
后续 chunk 携带的是**空字符串** name/id（首 chunk 才有真值），空串
!= None，会把首 chunk 的 sticky name 覆盖成 ''。

后果链：聚合出的 AIMessage.tool_calls name 为空 → ToolNode 报
「'' is not a valid tool」→ ToolMessage 回错误 → model 重新调工具 →
graph 死循环直到 GraphRecursionError（v1 的 chunk `+` 合并对空串是
跳过的，所以 v2 astream_events 不受影响）。

修复：在 provider 的 `_stream` / `_astream` 出口把空串 name/id 从
tool_call_chunk 中剔除（字段缺失在两处合并逻辑里都是 sticky 的），
对 v1/v2 路径无影响（v1 本来就跳过空值）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, AsyncIterator, Iterator, List, Optional

if TYPE_CHECKING:
    from langchain_core.callbacks import (
        AsyncCallbackManagerForLLMRun,
        CallbackManagerForLLMRun,
    )
    from langchain_core.messages import BaseMessage

from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk


def sanitize_stream_chunk(chunk: ChatGenerationChunk) -> ChatGenerationChunk:
    """剔除 AIMessageChunk.tool_call_chunks 中的空串 name/id 字段。

    无 tool_call_chunk 或无空串字段时原样返回（流式热路径零开销）。
    """
    msg = chunk.message
    if not isinstance(msg, AIMessageChunk):
        return chunk
    tcc = msg.tool_call_chunks
    if not tcc:
        return chunk
    if not any(c.get("name") == "" or c.get("id") == "" for c in tcc):
        return chunk
    cleaned: list[dict] = []
    for c in tcc:
        d = dict(c)
        if d.get("name") == "":
            d.pop("name", None)
        if d.get("id") == "":
            d.pop("id", None)
        cleaned.append(d)
    new_msg = msg.model_copy(update={"tool_call_chunks": cleaned})
    return ChatGenerationChunk(message=new_msg, generation_info=chunk.generation_info)


class V3StreamSanitizerMixin:
    """混入 ChatOpenAI / ChatDeepSeek 等实现类，净化流式 tool_call chunk。

    仅覆写 `_stream` / `_astream` 的出口转发；同步与异步对称，
    保证 v3 事件桥（消费 `_astream`）与任何 sync 消费方行为一致。
    各 provider 模块自行组合子类，例如：

        class _V3CompatChatOpenAI(V3StreamSanitizerMixin, ChatOpenAI):
            pass
    """

    def _stream(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        for chunk in super()._stream(  # type: ignore[misc]
            messages, stop=stop, run_manager=run_manager, **kwargs
        ):
            yield sanitize_stream_chunk(chunk)

    async def _astream(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        async for chunk in super()._astream(  # type: ignore[misc]
            messages, stop=stop, run_manager=run_manager, **kwargs
        ):
            yield sanitize_stream_chunk(chunk)
