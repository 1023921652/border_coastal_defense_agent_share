"""graph_rag：NebulaGraph 战术知识图谱子包（目标背景检索，仅 REST API 不接 agent）。

分层：api/v1/graph_rag.py（薄路由）→ service（编排）→ repository（nGQL DAO）
→ nebula_client（连接池单例）；schema/seed 提供 DDL 与演示数据。
配置全部来自全局 app/core/config.py::Settings（子包零本地 config）。
"""
