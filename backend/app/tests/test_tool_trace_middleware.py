"""ToolTraceMiddleware 测试：主 agent 工具调用 span 埋点（L1 consult 轮数据源）。

覆盖：
- 成功：结果透传 + record_span 字段断言（interface=工具名 / agent=supervisor /
  stage_no=1 / ok / request=args / response={"output"} / duration_ms 数值）
- 异常：ok=False + error 文本 + 异常原样 re-raise（保外层 ToolError 兜底语义）
- name 映射 miss 回退「工具调用 {名}」；裸 str 返回兼容；trace_id 走
  contextvar 自动透传
- 与 ToolErrorMiddleware 组合：Trace 在内层先记真实异常再 re-raise →
  ToolError 兜底转降级 ToolMessage（装配顺序语义守护）

范式对齐 test_tool_error_middleware.py（真 ToolCallRequest + 行为断言；
recorder.record_span 纯内存，spy 经 monkeypatch 模块对象替换收集）。
"""
from __future__ import annotations

import pytest
from langchain.agents.middleware import ToolCallRequest
from langchain_core.messages import ToolMessage

import app.agent.middleware.tool_trace as tool_trace_mod
from app.agent.middleware import ToolErrorMiddleware, ToolTraceMiddleware
from app.trace import context as trace_context
from app.trace import recorder


# ==========================================
# 公共设施
# ==========================================
def make_request(
    name: str = "get_current_time",
    args: dict | None = None,
    call_id: str = "tc1",
) -> ToolCallRequest:
    """构造真 ToolCallRequest（中间件只读 tool_call/tool 字段，runtime=None 无碍）。"""
    return ToolCallRequest(
        tool_call={
            "name": name,
            "args": dict(args or {"tz": "beijing"}),
            "id": call_id,
            "type": "tool_call",
        },
        tool=None,
        state={},
        runtime=None,
    )


@pytest.fixture
def spans(monkeypatch):
    """spy record_span：收集调用 kwargs，业务行为零执行。"""
    got: list[dict] = []
    monkeypatch.setattr(
        tool_trace_mod.recorder, "record_span", lambda **kw: got.append(kw)
    )
    return got


# ==========================================
# A. 单测：直调钩子
# ==========================================
async def test_success_records_span(spans):
    """handler 正常 → 结果透传 + 一条 ok span（字段全量断言）。"""
    expected = ToolMessage(content="当前时间 12:00", tool_call_id="tc1")

    async def handler(request):
        return expected

    result = await ToolTraceMiddleware().awrap_tool_call(make_request(), handler)
    assert result is expected
    assert len(spans) == 1
    kw = spans[0]
    assert kw["interface"] == "get_current_time"
    assert kw["name"] == "查询当前时间"
    assert kw["agent"] == "supervisor"
    assert kw["stage_no"] == 1
    assert kw["ok"] is True
    assert kw["request"] == {"tz": "beijing"}
    assert kw["response"] == {"output": "当前时间 12:00"}
    assert kw["output_summary"] == "当前时间 12:00"
    assert kw["error"] is None
    assert isinstance(kw["duration_ms"], float) and kw["duration_ms"] >= 0


async def test_error_records_and_reraises(spans):
    """handler 抛异常 → ok=False + error 文本 + 异常原样 re-raise。"""

    async def handler(request):
        raise RuntimeError("工具炸了")

    with pytest.raises(RuntimeError, match="工具炸了"):
        await ToolTraceMiddleware().awrap_tool_call(make_request(), handler)

    assert len(spans) == 1
    kw = spans[0]
    assert kw["ok"] is False
    assert "工具炸了" in kw["error"]
    assert kw["response"] is None
    assert kw["output_summary"] is None


async def test_unknown_tool_name_fallback(spans):
    """_TOOL_TITLES 未映射（如 MCP 动态名）→ name 回退「工具调用 {名}」。"""
    expected = ToolMessage(content="mcp ok", tool_call_id="tc9")

    async def handler(request):
        return expected

    await ToolTraceMiddleware().awrap_tool_call(
        make_request(name="mcp_fancy_tool", call_id="tc9"), handler
    )
    assert spans[0]["interface"] == "mcp_fancy_tool"
    assert spans[0]["name"] == "工具调用 mcp_fancy_tool"


async def test_bare_str_result_compat(spans):
    """裸 str 返回（非 ToolMessage）→ response={"output": str}（兼容范式）。"""

    async def handler(request):
        return "裸字符串输出"

    result = await ToolTraceMiddleware().awrap_tool_call(make_request(), handler)
    assert result == "裸字符串输出"
    assert spans[0]["response"] == {"output": "裸字符串输出"}


async def test_trace_id_from_contextvar(spans):
    """不传 trace_id → record 自动取 contextvar（consult 轮合一语义）。"""
    expected = ToolMessage(content="ok", tool_call_id="tc1")

    async def handler(request):
        return expected

    with trace_context.trace_scope("supervisor-consult-test"):
        await ToolTraceMiddleware().awrap_tool_call(make_request(), handler)
    # spy 替换了 record_span（不触真实取值逻辑）——改为验证中间件本身未显式
    # 传 trace_id（None 键缺席或 None，由 recorder 端 current_trace 兜底）
    assert spans[0].get("trace_id") is None


# ==========================================
# B. 组合：与 ToolErrorMiddleware 装配序语义
# ==========================================
async def test_compose_with_tool_error_trace_inner(spans):
    """Trace 在 ToolError 内层：异常先被 Trace 记 ok=False span 再 re-raise →
    ToolError 兜底转降级 ToolMessage（agent 不打断）——装配位置铁律的行为证明。"""
    inner = ToolTraceMiddleware()
    outer = ToolErrorMiddleware()

    async def handler(request):
        raise RuntimeError("组合场景炸了")

    async def wrapped(request):
        # 模拟洋葱序：outer(inner(handler))——列表 [ToolError, ToolTrace] 的
        # factory._chain_tool_call_wrappers 组合
        return await outer.awrap_tool_call(
            request, lambda r: inner.awrap_tool_call(r, handler)
        )

    result = await wrapped(make_request())
    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert len(spans) == 1
    assert spans[0]["ok"] is False
    assert "组合场景炸了" in spans[0]["error"]
