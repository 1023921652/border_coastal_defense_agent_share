"""态势卡片存储（situation_cards 表）：研判卡片落库 + 处置方案关联。

链路：maritime/assembly 推卡时 save_card（携带 situation_id）→
大屏/主控凭 situation_id 触发方案智能体 → update_coa 回填同行（后写赢）。

注意：本 __init__ 不 re-export 任何符号，消费方子模块直连
（`from app.situation.repository import ...`）——避免包级 eager import
构成回环（maritime 包的教训）。
"""
