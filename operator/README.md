# operator——边海防算子服务（:8005）

模拟「外部系统提供的 HTTP 算子」的独立 FastAPI 服务。backend 只通过 HTTP 调用，
**不 import 本项目任何代码**（真实跨系统边界）。

## 四算子（全部确定性规则，无 LLM 依赖）

| 端点（POST） | 实现 | 输入 → 输出 |
|---|---|---|
| `/v1/operators/assess-intent` | D-S 证据融合 | TargetSchema + 想定 → `{intent, features_summary, …}` |
| `/v1/operators/evaluate-threat` | C1-C4 多准则加权 | TargetSchema + 想定（+意图） → `{threat, intent, features_summary, …}` |
| `/v1/operators/assess-situation` | 多目标聚合 + 主攻方向聚类 | 全量目标 + 预计算意图/威胁 → `{global_level, target_summaries, alerts, …}` |
| `/v1/operators/plan-generation` | 知识图谱分层梯次方案 | 目标 + 想定 + 知识库 → `{plan_text, summary, intercept_plan, …}` |

四算子纯无状态参数化：想定（scenario）与知识库（knowledge）由调用方（backend）随请求传入。
**想定/知识库真相源已迁至 backend**（`backend/app/simulation/knowledge.py`，经
`GET /api/v3/simulation/scenario|knowledge` 分发）——本项目不再持有数据，只提供算子。

## 算法速览

- **公共特征层**（`operators/features.py`）：一次 O(n) 遍历产出标签覆盖占比 / 最近 k 点标签集 /
  sog 统计 / cog 环绕归一转向 / 徘徊指数（1−首尾直线距/路径累计距，局部平面近似）。
- **意图**：决策表首条命中即出。直接证据（ais_off / geo_violation / cpa_alarm 标签）置信度
  ≥0.78——保证 backend Gate 意图突变事件（0.7 置信度门）可触发；运动学推断（逃逸 / 侦察）压
  0.55~0.78 防误报。「群组协同」无单目标证据路径，永不输出。flag 修正 black +0.05 / white −0.05。
- **威胁**：意图 ≤38 / 区域 ≤30 / 名单 0-15 / 运动 ≤15 / 趋势 ≤8；意图置信度 <0.6 时该项减半；
  区域区分「当前仍越界 30 / 曾越界已离开 20 / CPA 告警 12」。等级锚点 low 0-39 / medium 40-69 /
  high 70-84 / critical 85-100（与 backend Gate 升级线 75 / 降级线 60 迟滞耦合）。
  不变量：`sum(factors.weight) == threat_score`（溢出逐因子截断到 100）。
  锚点场景：black+抵近+当前越界+持续异常 = 38+30+15+8 = **91 critical**。
- **综合**：`global_index = round(0.5×top_score + 0.3×min(20×高危数, 60) + 0.2×异常密度分)`；
  异常密度 = min(4, len(tags)+2×geo_violation) 均值 ×25；focus_order 按（等级降序，black 在前，
  分数降序，id 稳定序）；summary 三态模板（高危 / 中危 / 平稳 + 全降级兜底）。

铁律：三算子纯函数、无 IO、同输入同输出（可复现、可单测）；单算子响应 <10ms。

## 运行

```bash
cd operator
uv sync
uv run fastapi dev --port 8005
```

- 配置：`.env`（从 `.env.example` 复制；env 变量统一 `OPERATOR_ 前缀`，与 backend 互不干扰；
  仅日志级别一项）
- 失败语义：请求 schema 校验失败 422（全部 `extra="forbid"`）；`/health` 返回
  `{"status": "ok", "model": "deterministic-v2"}`（model 字段保留防探测方破坏）

## 结构

```
app/
  main.py       入口：lifespan + 四端点
  config.py     pydantic-settings（OPERATOR_ 前缀）
  schemas.py    四算子契约（TrackPoint 与 backend tracks 契约镜像）
  operators/    features（公共特征层）/ intent / threat / synthesis / coa
```
