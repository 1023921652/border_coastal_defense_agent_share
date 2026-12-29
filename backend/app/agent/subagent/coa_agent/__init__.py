"""处置方案生成模块（coa_agent）——纯算子链 + 方案生成智能体双路径。

结构：service.generate_and_dispatch（三入口共用核心，service 单点路由：
  suggestions 空 → _generate 纯算子链（targets 目标/目标组异构，逐组调
  算子拼接 tasks）；非空 → _generate_agent 智能体链（agent.py，失败 WARN
  回退算子链）。输出四处同构三键 {situationId, headline, targetPlans[]}）
  ├─ 入口1（admin 按钮）：HTTP POST /api/v1/agent/coa-request → service
  ├─ 入口2（值班员对话）：主控 route_to_coa(targets, suggestion?) @tool
  │   → 同一 service（带指令即走智能体）
  └─ 入口3（自动研判）：研判链逐目标威胁 high/severe → analyze_node
      fire-and-forget（传空串恒走纯算子）
外部入口：generate_and_dispatch（service）/ route_to_coa（@tool，主控侧）/
ainvoke_plan_agent（agent，service 内部消费）

注意：本 __init__ **不 re-export 任何符号**——消费方一律子模块直连
（`from app.agent.subagent.coa_agent.service import generate_and_dispatch`），
避免包级 eager import 构成回环（maritime 包的教训）。
"""
