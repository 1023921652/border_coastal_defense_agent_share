"""海防研判子图（仓库首个手写 LangGraph StateGraph，非 LLM agent）。

结构：prepare → [Send×N] intent → join → [Send×N] threat → gate（推送门禁）→ assemble → END
对外入口：ainvoke_maritime（service）/ route_to_maritime（@tool）
"""
from app.agent.subagent.maritime.service import ainvoke_maritime

__all__ = ["ainvoke_maritime"]
