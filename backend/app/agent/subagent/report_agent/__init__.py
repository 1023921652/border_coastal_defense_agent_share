"""文书与报告生成智能体（report_agent）——任务终结闭环的简报生成核心（一次性）。

结构：service.generate_and_dispatch（入口：GET /api/v1/agent/situation/task-complete
→ api 层 create_task fire-and-forget）
  查态势卡 → c2 拉任务执行日志 → 取 MySQL 处置方案 → 智能体产出简报 md
  → report_md 同行回填 → c2 推 report_result 帧（admin 简报模态框）

与 coa_agent 的差异：一次性任务（无 checkpointer 常驻记忆、无工具）——
每份简报的上下文（执行日志+处置方案）已随调用完整注入 HumanMessage。

注意：本 __init__ **不 re-export 任何符号**——消费方一律子模块直连
（`from app.agent.subagent.report_agent.service import generate_and_dispatch`），
避免包级 eager import 构成回环（maritime/coa 包同款约定）。
"""
