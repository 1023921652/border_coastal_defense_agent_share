"""全链路 Trace 上下文（contextvar，镜像 app/core/tenant.py 范式）。

业务背景：
- 算子客户端（operators._acall）与 c2 客户端被多条链路共用——maritime
  研判图 / coa 工具 / report / 主控对话手动 consult——埋点单点无法从
  参数得知「当前调用属于哪条链路」；
- contextvar 是 task-local：链路入口（service 函数体首行）set 一次，
  同 task 内全部 await 链（含 LangGraph Send fanout 子 task——create_task
  按 PEP 567 复制当前 context）都能 get 到；
- 取不到（主控对话路径）→ span 记 trace_id=None 散 span（W7 正常显示，
  L1 trace 列表排除 NULL）。

设计要点：
- ``start_trace(prefix)`` 生成并 set；``set_trace(trace_id)`` 复用既有
  id（maritime thread_id 与 checkpointer 互查）；
- ``trace_scope`` set 与 reset 严格配对（token 退出恢复，异常路径也清理，
  防串染外层）；
- trace_id 命名无冒号（chat history 文件持久化铁律，Windows 文件名非法）。
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
from collections.abc import Iterator
from datetime import datetime
from uuid import uuid4

logger = logging.getLogger(__name__)

_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "trace_id", default=None
)


def new_trace_id(prefix: str) -> str:
    """生成链路唯一 id：``{prefix}-YYYYmmdd-HHMMSS-6位hex``（无冒号）。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}-{uuid4().hex[:6]}"


def start_trace(prefix: str) -> str:
    """生成 trace_id 并 set 进当前上下文；返回 id（入口无条件覆盖旧值）。"""
    trace_id = new_trace_id(prefix)
    _trace_id_var.set(trace_id)
    return trace_id


def set_trace(trace_id: str):
    """复用既有 id 作 trace 上下文（maritime thread_id 场景）。返回 reset token。"""
    return _trace_id_var.set(trace_id)


def reset_trace(token) -> None:
    """配对 set_trace 的恢复（异常路径也须调用，防串染 timer 循环等外层）。

    防御性吞全部异常（含 token 已消费的 RuntimeError / 不匹配的
    LookupError）——reset 故障只 WARN，绝不拖垮业务链路收尾。
    """
    try:
        _trace_id_var.reset(token)
    except Exception:  # noqa: BLE001 —— token 管理是防御路径
        logger.warning("[trace] reset failed; context may leak", exc_info=True)


def current_trace() -> str | None:
    """当前链路 id；未 set → None（散 span）。"""
    return _trace_id_var.get()


@contextlib.contextmanager
def trace_scope(trace_id: str) -> Iterator[str]:
    """trace 上下文作用域：set 严格配对 reset，异常路径也清理。"""
    token = _trace_id_var.set(trace_id)
    try:
        yield trace_id
    finally:
        reset_trace(token)
