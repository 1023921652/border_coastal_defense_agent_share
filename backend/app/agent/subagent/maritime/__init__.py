"""海防研判子图（仓库首个手写 LangGraph StateGraph，非 LLM agent）。

结构：prepare → [Send×N] intent → join → [Send×N] threat → gate（推送门禁）→ assemble → END
对外入口：ainvoke_maritime（service）/ route_to_maritime_consult（@tool，主控侧）

注意：本 __init__ **不 re-export 任何符号**——曾 `from ...service import
ainvoke_maritime` 构成 service→graph→agent→tool.maritime→assembly 的包级回环
（refresh_maritime_assessment 归位 tool 层后触发）；消费方一律子模块直连
（`from app.agent.subagent.maritime.service import ainvoke_maritime`）。
"""
