"""子代理目录。

每个子代理 = 一个业务意图的封装（PACT 算法、应急响应状态机、设备诊断规则等）。
统一设计：
- 各自一个独立子包（不混淆业务）
- service 层直接调 app/agent/tool/_shared/repository（复用，不重复 DB 代码）
- tools.py 只暴露一个 route_to_* @tool 给主 agent

当前已实现：
- threat_assessment   威胁评估（PACT 模型）

规划中（不在本计划范围）：
- response_strategy   响应策略
- emergency_response  应急响应
- situational_forecast 态势预测
- weather_analysis    气象分析
- zone_comparison     防区对比
- overall_situation   综合态势
- data_analysis       数据分析
- device_diagnosis    设备诊断
- border_domain       边防域
- sea_domain          海防域
- air_domain          空防域
"""
