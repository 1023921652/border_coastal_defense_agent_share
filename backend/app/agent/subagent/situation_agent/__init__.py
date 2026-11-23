"""态势分析智能体（situation agent）——研判链 AI 文案层。

研判图 analyze_node 专用：历轮矩阵与结论自累积对比，产研判卡 AI 标题与
四段结构文案；成功轮把 (当轮材料, 结论) 消息对注入海防咨询智能体记忆。
入口统一走 agent.ainvoke_situation_agent（本包不 re-export 任何符号——
tool/maritime → maritime.assembly 包级回环教训，防 graph → 本包 →
maritime.agent → tool.maritime 成环）。
"""
