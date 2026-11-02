"""指控平台 c2 接口层永久资产（不随 ``app/simulation`` 删除）。

- ``client``：httpx 客户端（push 态势卡/方案结果 + GET 想定/知识库），
  真实指控系统上线后只改 ``c2_base_url`` 即对接，本模块与全部调用点不动。
- ``knowledge``：防御想定/知识库本地兜底数据 + pydantic 契约 + 文件覆盖
  fail-fast + getter deepcopy；模拟期经 ``GET /api/v3/simulation/scenario|knowledge``
  分发给 client，真实指控故障时作降级数据源。

历史：真相源原在 ``app/simulation/knowledge.py``（模拟件，随真实指控上线下线）、
客户端原在 ``app/agent/tool/_shared/c2.py``（agent 工具层）；两者均为永久资产，
迁入本包统一为 c2 接口层，语义与 ``app/simulation`` 解耦。
"""
