"""方案生成智能体（coa_agent）——P0 处置方案链路的生成核心（常驻记忆型）。

结构：service.generate_and_dispatch（双入口共用核心）
  ├─ 入口1（大屏按钮）：situation WS 上行 coa_request → service → WS 下行方案卡
  └─ 入口2（值班员对话）：主控 route_to_coa(situation_id) @tool → 同一 service
外部入口：generate_and_dispatch（service）/ route_to_coa（@tool，主控侧）

注意：本 __init__ **不 re-export 任何符号**——消费方一律子模块直连
（`from app.agent.subagent.coa_agent.service import generate_and_dispatch`），
避免包级 eager import 构成回环（maritime 包的教训）。
"""
