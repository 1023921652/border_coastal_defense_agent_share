"""指控平台仿真（app/simulation）——仅仿真用，独立重实现。

角色与职责（对齐真实系统边界）：
- ``script``/``publisher``：指控平台侧——剧本定时器 1Hz 生成三目标仿真航迹，
  经 Redis ``tracks:incremental`` 发布给智能体平台研判链（走 publish 才能刷新
  activator 近端活跃闸，严禁直调 track_registry.append_batch）。
- ``card``/``coa-result`` 推送端点（app/api/v1/simulation.py）：指控平台侧
  ——接收智能体平台推送的态势卡片与处置方案结果（HTTP POST 免鉴权，
  agent 侧客户端在 ``app/agent/tool/_shared/c2.py``），归一化入 state 供轮询。
- ``state``：进程内存单例（环形事件缓冲 + 航迹快照 + 方案字典），供
  ``app/api/v1/simulation.py`` HTTP 轮询端点（admin「指控平台仿真」页）读取。

多 worker 说明：state 为进程内存，依赖项目「单 pod 单 uvicorn worker」部署
拓扑（见 backend/CLAUDE.md 部署节）；多 worker 下轮询需粘滞同一 worker。
"""
