# operator——边海防算子服务（:8005）

模拟「外部系统提供的 HTTP 算子」的独立 FastAPI 服务。backend 只通过 HTTP 调用，
**不 import 本项目任何代码**（真实跨系统边界）。

## 四算子

| 端点（POST） | 实现 | 输入 → 输出 |
|---|---|---|
| `/v1/operators/intent` | 真实 LLM | 航迹窗口 → `{intent: 枚举, confidence, triggers, reason}` |
| `/v1/operators/threat` | 真实 LLM | 航迹 + 意图结果 + 区域关系 → `{threat_score: 0~100, threat_level, factors, reason}` |
| `/v1/operators/situation-synthesis` | 真实 LLM | 多目标研判矩阵 → `{global_index, summary(≤80字简报), focus_order}` |
| `/v1/operators/coa` | 规则模板 | 威胁等级 → `{actions, constraints}`（阶段四换 LLM 时契约不变） |

意图枚举（与 backend 推送门禁「意图突变」判定共享语义）：`正常过境 / 常规巡逻 / 抵近敏感目标 /
侦察嫌疑 / 逃逸对抗 / 关AIS静默 / 群组协同`。

## 运行

```bash
cd operator
uv sync
uv run fastapi dev --port 8005
```

- 配置：`.env`（从 `.env.example` 复制；env 变量统一 `OPERATOR_` 前缀，与 backend 互不干扰）
- LLM：OpenAI 兼容端点（`OPERATOR_LLM_BASE_URL/API_KEY/MODEL`），JSON 结构化输出
  三层防御：网络重试（超时 25s + 1 次）→ markdown 围栏剥离解析 → pydantic 校验失败重问一次
- 失败语义：LLM 最终失败统一 `502 + detail`；请求 schema 校验失败 422（全部 `extra="forbid"`）

## 结构

```
app/
  main.py       入口：lifespan（LLM client 单例）+ 四端点
  config.py     pydantic-settings（OPERATOR_ 前缀）
  llm.py        AsyncOpenAI 封装 + chat_json 结构化输出
  schemas.py    四算子契约（TrackPoint 与 backend tracks 契约镜像）
  format.py     prompt 用紧凑文本格式化（控 token）
  operators/    intent / threat / synthesis（LLM）+ coa（规则）
```
