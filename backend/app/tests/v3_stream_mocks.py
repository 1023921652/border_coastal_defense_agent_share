"""v3 astream_events 假返回对象（chat 流式接口 mock 测试共享）。

Event Streaming v3 下 agent.astream_events 是 **Awaitable**（非 async
generator）：`run = await agent.astream_events(...)` 返回 AsyncGraphRunStream。
本模块模拟其最小消费面：

- ``run.messages``：typed projection，元素为 FakeMsgStream（``.text`` 是
  str delta 的 async 迭代器；空 delta 语义由 service 层跳过）
- ``run.tool_calls``：typed projection，元素为 FakeToolCall（消费
  ``output_deltas`` 驱动至终态后按 ``error`` 判定 end / error）
- ``async with run``：__aexit__ 对应真实实现的 abort() 清理路径
"""
from __future__ import annotations

from typing import AsyncIterator, Optional


class FakeMsgStream:
    """单次 LLM 调用的流：``.text`` 为 str delta 的 async 迭代器。"""

    def __init__(self, tokens: list[str]):
        self._tokens = tokens

    @property
    def text(self) -> AsyncIterator[str]:
        async def _gen() -> AsyncIterator[str]:
            for t in self._tokens:
                yield t

        return _gen()


class FakeToolCall:
    """单次工具调用 handle：output_deltas 耗尽后按 error 判定终态。"""

    def __init__(
        self,
        *,
        tool_name: str,
        tool_call_id: str,
        error: Optional[BaseException] = None,
    ):
        self.tool_name = tool_name
        self.tool_call_id = tool_call_id
        self.error = error

    @property
    def output_deltas(self) -> AsyncIterator[None]:
        async def _gen() -> AsyncIterator[None]:
            return
            yield  # pragma: no cover —— 使函数成为空 async generator

        return _gen()


class FakeV3Run:
    """``await astream_events(...)`` 的返回形态（双投影 + async with 支持）。"""

    def __init__(
        self,
        tokens: Optional[list[str]] = None,
        tool_calls: Optional[list[FakeToolCall]] = None,
    ):
        self._tokens = tokens or []
        self._tool_calls = tool_calls or []

    async def __aenter__(self) -> "FakeV3Run":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    @property
    def messages(self) -> AsyncIterator[FakeMsgStream]:
        async def _gen() -> AsyncIterator[FakeMsgStream]:
            yield FakeMsgStream(self._tokens)

        return _gen()

    @property
    def tool_calls(self) -> AsyncIterator[FakeToolCall]:
        async def _gen() -> AsyncIterator[FakeToolCall]:
            for tc in self._tool_calls:
                yield tc

        return _gen()
