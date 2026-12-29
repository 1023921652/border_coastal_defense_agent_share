"""全链路 Trace 子包：span 持久化（MySQL trace_spans）+ 上下文 + 后台 flusher。

对外入口（埋点方只 import 这三个符号）：
- ``app.trace.recorder.record_span`` —— 埋点唯一入口（纯内存永不抛）
- ``app.trace.context.{start_trace, set_trace, trace_scope, current_trace}`` —— 链路上下文
- ``app.trace.repository`` —— 查询 DAO（insight 端点消费）
"""
