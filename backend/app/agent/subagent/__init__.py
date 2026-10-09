"""子代理目录。

每个子代理 = 一个业务意图的封装。
统一设计：
- 各自一个独立子包（不混淆业务）
- tools.py 只暴露一个 route_to_* @tool 给主 agent
- service 层构建/复用 inner agent（懒加载单例 + 双检锁）

当前已实现（v3 defense 下线后）：
- rag_search          文档检索（MinerU RAG）
- weather             天气查询（和风天气）
"""
