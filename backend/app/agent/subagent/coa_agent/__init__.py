"""处置方案生成模块（coa_agent）——V1.0 直推算子原文版（LLM 润色链已退役）。

结构：service.generate_and_dispatch（三入口共用核心，无智能体环节）
  ├─ 入口1（admin 按钮）：HTTP POST /api/v1/agent/coa-request → service
  ├─ 入口2（值班员对话）：主控 route_to_coa(targets) @tool → 同一 service
  └─ 入口3（自动研判）：研判链威胁跃变 → analyze_node fire-and-forget
外部入口：generate_and_dispatch（service）/ route_to_coa（@tool，主控侧）

注意：本 __init__ **不 re-export 任何符号**——消费方一律子模块直连
（`from app.agent.subagent.coa_agent.service import generate_and_dispatch`），
避免包级 eager import 构成回环（maritime 包的教训）。
"""
