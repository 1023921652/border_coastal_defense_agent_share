# 边海指控 × AI 协同作战：1Hz 增量航迹 → 海防研判 → 三通道态势推送

## 一、背景与目标（这个系统做什么）

指控平台（BorderCoastalDefense 前端扮演）每秒推送多目标增量航迹。AI 侧（backend）要**每秒都解算**（态势无延迟、航迹不丢点），但**不能每秒都向大屏推送**（警报疲劳、LLM 开销、威胁评级抖动）。最终形态一句话：

> **「算要每秒算，推要择机推」**——底层 1Hz 高频增量解算，顶层事件/阈值驱动推送，中间用一个「推送门禁（Differential Gate）」把 90% 无信息增量的平庸数据静默过滤掉。

本 plan 实现架构图中阶段一→二→三的核心闭环：

| 阶段 | 架构图节点 | 本 plan 对应 |
|---|---|---|
| 阶段一 全域感知接入 | 黑白名单标记 → 事件流 | 前端模拟器 + Redis 增量推送 |
| 主控 | AGT_SUPERVISOR | main.py 主控自动激活 + route_to_maritime |
| 阶段二 多域联合研判 | 海防研判智能体 + 意图/威胁算子 | maritime StateGraph + operator 服务 |
| 阶段三 态势装配与综合 | 装配智能体 + 态势综合算子 → C2_CONSOLE | gate/assembly + WS 三通道推送 |

阶段四（方案生成智能体）、五（监控/重规划）、六（文书/知识增强）本次不做；operator 留 coa 规则模板端点备用。

### 用户已确认的三个决策
1. operator 为**顶层独立项目**（仓库第四项目，FastAPI :8005）
2. 意图识别 / 威胁评估 / 态势综合 = **真实 LLM 算子**；方案生成 = 规则模板
3. 激活策略 = **快慢双轨 + 推送门禁**（本文档第五节）

---

## 二、端到端数据流（一条航迹的生命周期走读）

```
【指控平台 BorderCoastalDefense】模拟器每秒生成增量（剧本状态机）
   ↓ POST /api/v3/tracks/publish  (JSON 数组，带 Authorization)
【backend】str_redis_client.publish("tracks:incremental", ...)
   ↓ Redis pub/sub
【backend subscriber】(lifespan 后台 task，断线自动重连，分布式 worker 锁)
   ↓ 解析 → TrackWindowRegistry 时间窗队列入队（TTL 300s 自动淘汰）
   ↓ 1Hz 节拍 + busy-lock（上轮没跑完就跳拍，取最新快照，不追旧账）
【主控自动激活】构造 [态势事件] 消息 → nonstream_chat(主控, thread="supervisor:auto")
   ↓ 主控 LLM 按 SYSTEM_PROMPT I 段立即发起工具调用
route_to_maritime 工具
   ↓ 取时间窗快照 → ainvoke_maritime()
【海防研判 StateGraph】
   prepare → [Send×N 并行] intent（意图识别算子）
           → [Send×N 并行] threat（威胁评估算子，吃意图结果）
           → gate（差异度推送门禁）
                ├─ 无显著差异且未到 30s 心跳 → END（静默，大屏不动）
                └─ 命中触发条件 → assemble（态势综合算子 + LLM 战术简报
                                    → 装配 P0/P1/P2 研判卡片
                                    → publish "situation:cards"）
   ↓ Redis pub/sub
【WS /api/v3/situation/stream】转发卡片给所有大屏连接
   ↓
【大屏三通道渲染】P0 中央警报卡红闪 / P1 右侧研判看板平滑更新 / P2 静默刷新表格地图
```

**走读示例**：第 1-7 秒，目标 T-17 正常航行——每秒都算（意图「正常过境」、威胁 42 分），Gate 比对缓存无变化且未到 30s 心跳 → 全部静默丢弃，大屏不动。第 8 秒 T-17 突然转向直奔钻井平台：意图算子输出「抵近敏感目标」（置信度 0.86）、威胁算子 82 分 → Gate 命中「等级跳变 + 意图突变」→ P0 → 装配推卡 → 大屏中央红闪警报 + TargetTable 该行升级 + 右侧看板追加研判记录。

---

## 三、新增组件总览

| 组件 | 位置 | 职责 |
|---|---|---|
| operator 算子服务 | 顶层 `operator/`（:8005） | 四算子 HTTP 端点（三真实 LLM + 一规则） |
| 算子工具层 | `backend/app/agent/tool/operators.py` + `_shared/operators.py` | httpx 封装（超时/重试/降级）+ @tool 化 |
| 航迹接入链 | `backend/app/agent/tracks/` | 时间窗队列 + Redis 订阅 + 1Hz 节拍 |
| 主控自动激活 | `backend/app/agent/tracks/activator.py` | busy-lock + 系统事件消息 + nonstream_chat |
| 海防研判子图 | `backend/app/agent/subagent/maritime/` | StateGraph 多目标并行算子编排 |
| 推送门禁 | `maritime/gate.py` | 五条件判定 + 迟滞/持久性/置信度滤波 |
| 装配与推送 | `maritime/assembly.py` | 综合算子 + LLM 简报 + 卡片 publish |
| WS 端点 | `backend/app/api/v1/situation.py` | 大屏长连接，转发 situation:cards |
| 发布端点 | `backend/app/api/v1/tracks.py` | 指控平台增量航迹入口 |
| 前端模拟器+大屏 | `BorderCoastalDefense/src/` | 1s 剧本模拟 + WS 客户端 + 三通道渲染 |

### 新增文件树

```
operator/
  pyproject.toml  .env.example  README.md
  app/main.py  app/llm.py  app/schemas.py
  app/operators/{intent,threat,synthesis,coa}.py

backend/app/agent/tracks/
  __init__.py  schemas.py  window.py  subscriber.py  activator.py

backend/app/agent/subagent/maritime/
  __init__.py  state.py  agent.py  gate.py  assembly.py
  service.py  tools.py  exceptions.py  prompts.py

backend/app/agent/tool/operators.py
backend/app/agent/tool/_shared/operators.py
backend/app/api/v1/{tracks,situation}.py

BorderCoastalDefense/src/api/{tracks.ts,situationWs.ts}
BorderCoastalDefense/src/store/situation.ts
BorderCoastalDefense/src/views/Home.vue（改造）
```

---

## 四、operator 算子服务（顶层新项目，uv 管理）

**是什么**：独立 FastAPI 服务（`uv run fastapi dev --port 8005`），模拟「其他系统提供的 http 算子」。backend 只封装调用，不 import 它任何代码——真实跨系统 HTTP 边界。

**技术**：fastapi + uvicorn + pydantic-settings + openai（AsyncOpenAI 打 dashscope base_url，独立 `.env` 放 `OPERATOR_LLM_API_KEY` / `OPERATOR_LLM_BASE_URL` / `OPERATOR_LLM_MODEL`，风格抄 backend）。

**四端点契约**（全部 POST，pydantic `extra="forbid"`，LLM 用 JSON 结构化输出，失败返 502 + detail）：

| 端点 | 输入 | 输出 |
|---|---|---|
| `/v1/operators/intent` | target_id + track_window（近 N 点）+ context_hint | `{intent: 枚举, confidence: 0~1, triggers: [...]}` |
| `/v1/operators/threat` | target_id + track_window + intent_result + zone_relation | `{threat_score: 0~100, threat_level: low/medium/high/critical, factors: [...]}` |
| `/v1/operators/situation-synthesis` | targets[]（完整研判矩阵） | `{global_index: 0~100, summary: 文本, focus_order: [target_id]}` |
| `/v1/operators/coa` | target_id + threat_level + zone | `{actions: [...], constraints: [...]}`（规则模板，无 LLM） |

intent 枚举（与 Gate 的「意图突变」判定对齐）：`正常过境 / 常规巡逻 / 抵近敏感目标 / 侦察嫌疑 / 逃逸对抗 / 关AIS静默 / 群组协同`。

**LLM 调用封装**（`app/llm.py`）：client 单例 + 结构化输出（response_format=json_object 或 function calling）+ 超时 25s + 1 次重试 + JSON 解析防御（markdown 围栏剥离、schema 校验失败重问一次）。

---

## 五、核心设计一：1Hz 节拍与主控自动激活

**为什么需要 busy-lock**：主控 LLM 一轮（含 route_to_maritime → 子图 → 三层算子）耗时 3-8s，远超 1s 节拍。若不锁，任务会堆积雪崩。设计为「**至多每秒触发一次，跑不完就跳拍**」——跳拍时直接丢积压、取**最新快照**（drop-stale），保证永远处理当前态势而非追旧账。跳拍率打 INFO 日志（可观测）。

**主控在链路中的价值**：主控是中枢大脑。研判矩阵经工具返回进入主控上下文（`supervisor:auto` thread + Redis checkpointer 记忆）——随后值班员在大屏助手问「刚才 T-17 什么情况」，主控能凭记忆回答；未来阶段四方案生成也由它统一调度。

**实现**（`tracks/activator.py`）：
1. `_maybe_activate()`：`asyncio.Lock` 非阻塞 acquire，拿不到 → 记跳拍直接返回
2. 构造事件消息（快照摘要，逐目标一行，超长截断）：
   ```
   [态势事件 15:30:21] 窗口内 5 目标，本轮增量 3：
   - T-17（黑名单）121.68,31.21 sog14.2 cog295 anomaly=[]
   - T-09（白名单）121.70,31.30 sog8.1 cog112 anomaly=[]
   请立即调用 route_to_maritime 完成多目标研判，并用一句话确认调度。
   ```
3. `nonstream_chat(agent, llm, req, thread_id="supervisor:auto", ctx)`——现成入口（`app/chat/service.py:589`），内部已包 usage_scope + with_tenant_context；复用方式参照 `voice/session.py:424`
4. 系统 AuthContext：settings 默认 tenant/user、jti="system"、exp=0（不走 JWT decode 链）
5. `except Exception` 全捕 WARN——后台 task 里 HTTPException 无意义，绝不阻塞下一节拍

**SYSTEM_PROMPT 新增 I 段**（编号接 E/G/H 之后）：「收到 [态势事件] 消息 → **立即**调用 route_to_maritime，输出一句调度确认，禁止闲聊/禁止追问」。lifespan subagent_tools 追加（3 个 route_to_*）。

**多 worker 防重复**：启动时 Redis `SET NX tracks:subscriber_lock`；拿不到锁的进程降级 passive（只入队不激活）。dev 单 worker 无感，代码必须防御（k8s 多 replica 场景保命）。

**agent 实例获取**：后台 task 无 Request——lifespan 装配完把 agent 存 `app.agent.main` 模块级引用（或直接用现有 `get_agent()` 的 app.state 由闭包捕获 lifespan 传入的引用）。

---

## 六、核心设计二：海防研判 StateGraph（仓库首个手写 LangGraph 图）

**是什么**：`app/agent/subagent/maritime/`——不是自由 LLM agent，是**确定性编排图**（LLM 智能都在算子里），流程固定：并行意图 → 并行威胁 → 门禁 → 装配。沿用子代理 6 文件范式的 service/tools/exceptions 骨架，agent.py 换成 StateGraph。

**为什么用 Send API（map-reduce）**：N 个目标每个独立调意图/威胁算子，天然并行。langgraph 1.2.6 已验证支持（`.venv/langgraph/types.py:664`），同一 superstep 的 Send 全部完成后才求值下一条件边——**天然 join barrier，无需显式 join 节点**。

**图结构**：
```python
add_edge(START, "prepare")                          # 快照目标列表入 state
add_conditional_edges("prepare", fanout_intent)     # → [Send("intent", {"target": t}) for t in targets]
add_conditional_edges("intent", fanout_threat)      # barrier 后 → [Send("threat", {target, intent}) ...]
add_edge("threat", "gate")                          # 所有 threat 完成后构建研判矩阵 → 门禁
add_conditional_edges("gate", lambda s: "assemble" if s["gate_passed"] else END)
add_edge("assemble", END)                           # 装配 + 推卡
```

**State（state.py）**——reducer 必须显式函数（裸 dict 会被并行写覆盖成 last-write-wins）：
```python
class MaritimeState(TypedDict):
    targets: list[dict]
    intent_results:  Annotated[dict, merge_dicts]   # {target_id: IntentResult}
    threat_results:  Annotated[dict, merge_dicts]   # {target_id: ThreatResult}
    gate_passed: bool
    priority: str          # P0 / P1 / P2
    card: dict | None
```

**算子节点的容错**：每目标 wrapper try/except——算子超时/失败 → 该目标结果降级 `{status: "failed"}`，**不阻断整图**（其余目标照常出矩阵，卡片标注「T-xx 研判降级」）；并行度用 Semaphore 限流（`maritime_operator_concurrency=5`），防 N 大时打爆 operator。wrapper 范式抄 `document_rag/tools.py:251`。

**service.py**：`ainvoke_maritime(target_ids) -> MaritimeReport`，外层 `asyncio.wait_for` 墙钟（`maritime_graph_timeout_sec=120`，覆盖 N 目标 × 2 算子最坏路径）；异常体系沿用 6 文件范式（MaritimeError 基类 + M_TIMEOUT / M_OPERATOR / M_UNKNOWN error_code）。

**tools.py**：`route_to_maritime` @tool——取 Registry 快照 + ainvoke_maritime + 返回 markdown 研判摘要（给主控 LLM 读），异常转 ⚠️ 字符串（@tool 永不抛铁律）。

---

## 七、核心设计三：推送门禁（Differential Gate）——本 plan 的灵魂

**位置**：意图/威胁算子输出之后、装配智能体之前（`maritime/gate.py`）。**算子每秒都跑，Gate 决定这次算完的结果要不要打扰人。**

**状态**：模块级缓存 `_last_matrix: {target_id: {level, score, intent, confidence, anomaly_tags}}` + `_last_push_ts` + 每目标持久性计数窗（deque of 最近 5 次判定）。重启丢失可接受（30s 心跳兜底）；**首轮特殊规则**：进程启动后第一次推送强制降级为 P2 静默刷（防止重启警报风暴）。

**判定流程（伪代码）**：
```
for target in 本轮矩阵:
    prev = _last_matrix.get(t)
    events = []
    # ① 等级跳变（施密特迟滞：升严降宽）
    if cur.score >= 75 and cur.level > prev.level:        events += [P0·升级]
    if cur.score <  60 and cur.level < prev.level
       and 降级状态已在 5s 窗内稳定维持:                    events += [P1·降级]
    # ② 意图突变（枚举跨类 + 5 窗 3 中持久性——单帧噪声不触发）
    if cur.intent != prev.intent and persist_count(t, cur.intent) >= 3/5:
        群组/逃逸/关AIS/抵近敏感 → P0；其余 → P1
    # ③ 空间红线（anomaly_tags 含 geo_violation / cpa_alarm，持久性检验同上）
    核心禁区 → P0；一般越线 → P1
    # ④ 运动突变（anomaly_tags 含 speed_surge / sharp_turn / track_resumed）→ P1
    # ⑤ 黑白名单定性突变（unknown→black 等）→ P0
    # 置信度门禁：confidence < 0.7 的结论不产生事件，仅更新缓存（防 LLM 犹豫抖动）
update _last_matrix

# 汇总决策（P0 即时；P1 限频 ≥5s；P2 心跳 30s 保底）
if any P0 event:            push(priority=P0,  reason=...)
elif any P1 event and now - _last_push_ts >= 5s:   push(P1)
elif now - _last_push_ts >= 30s:                    push(P2, 静默)
else:               skip（静默丢弃，只留缓存）       ← 过滤掉 90% 平庸数据
```

**阈值归属**（CLAUDE.md 铁律：算法阈值归业务文件、运行参数进 Settings）：
- `gate.py` 常量：升级线 75 / 降级线 60 / 持久窗 5 次 3 中 / 置信度门 0.7
- `config.py`：`situation_p1_min_interval_sec=5`、`situation_p2_heartbeat_sec=30`（演示可调）

**装配节点**（assembly.py，即架构图「多模态态势装配智能体」）：
1. `af_synthesis(矩阵)`（态势综合算子，真实 LLM）
2. `get_llm()` 生成中文战术简报（30 字级，失败降级模板拼接——「T-17 威胁升级至高危，建议重点关注」）
3. 构建卡片 JSON → `str_redis_client.publish("situation:cards", ...)`

**研判卡片契约**（WS 下行消息，前后端共同实现依据）：
```json
{
  "priority": "P0",
  "reason": "威胁等级中危→高危（score 82）+ 意图突变：正常过境→抵近敏感目标",
  "generated_at": "2026-10-08T15:30:22+08:00",
  "targets": [{
    "target_id": "T-17", "flag": "black",
    "intent": "抵近敏感目标", "intent_confidence": 0.86,
    "threat_score": 82, "threat_level": "high",
    "anomaly_tags": ["geo_violation"],
    "position": {"lon": 121.68, "lat": 31.21, "sog": 18.4, "cog": 312.0}
  }],
  "synthesis": {"global_index": 76, "text": "…战术简报…", "focus_order": ["T-17", "T-09"]}
}
```

---

## 八、航迹接入链（app/agent/tracks/）

**TrackPoint 契约**（指控平台 → backend 的 JSON 数组元素）：
```json
{"target_id": "T-17", "lon": 121.68, "lat": 31.21, "sog": 14.2, "cog": 295.0,
 "ts": "2026-10-08T15:30:21+08:00", "flag": "black", "anomaly_tags": []}
```

- `window.py`：`TrackWindowRegistry` 模块级单例——per-target `deque[(ts, point)]` + TTL 300s 惰性清理（快照时顺带淘汰）+ `asyncio.Lock` + `snapshot(target_ids=None)`。**这是主控的「态势记忆」**：算子的 track_window 输入、事件消息摘要、Gate 的运动突变检测都从这取。
- `api/v1/tracks.py`：POST `/api/v3/tracks/publish`（CurrentUser 鉴权，list[TrackPoint] 校验 → publish → 返回 `{accepted: N}`）。
- `subscriber.py`：`run_tracks_subscriber()` lifespan 后台 task——**外层 while 断线重连**（get_message 抛错 → sleep(1) 重建 pubsub 重订阅；60s 无任何消息看门狗强制重建）。无人兜底的后台消费者必须自带重连。每包：解析（坏包 WARN 丢弃）→ 入队 → `activator._maybe_activate()`。

---

## 九、WS 端点与大屏

**backend**（`api/v1/situation.py`，WS `/api/v3/situation/stream?token=`）：
- 认证 Depends get_ws_ctx 复用 `voice.py:58`（失败 4401）；**不做单会话互斥**（大屏多端允许，与 voice 不同）；Semaphore 总并发 4429
- accept 后**直接循环** `asyncio.wait_for(pubsub.get_message(...))` 转发 situation:cards（notifications.py:322 同款，无需 queue+sender——单一 pubsub 源）+ 15s ping
- 并行 `receive()` 探测客户端断开（防僵尸连接占 Semaphore）；finally unsubscribe + aclose + release

**前端 BorderCoastalDefense**（无 pinia/router/axios，维持轻量）：
- `api/tracks.ts`：**多目标剧本状态机**——每目标一条剧本线（正常巡逻 / 缩时抵近敏感点 / 转向逃逸 / 关AIS静默），随时间推进切换状态并产生对应 anomaly_tags（speed_surge / sharp_turn / geo_violation / ais_off）与 flag；setInterval 1s 计算增量 + `apiRequest` POST（token 用 `silentAuth.currentToken`，AppHeader.vue:20 已有 1s timer 惯例可抄）
- `api/situationWs.ts`：WS 客户端（URL 拼 token query 抄 `frontend/.../useVoiceSession.ts:78`；30s ping；断线 5s 重连）
- `store/situation.ts`：模块级 `reactive()` 单例——卡片按 target_id 归并保留最新
- `Home.vue` 控制条（启动/停止模拟、目标数、剧本强度）+ **三通道渲染**：
  - **P0** → ElNotification error + 页面中央警报卡（红闪、10s 自动收起、点击查看详情）
  - **P1** → 右侧研判看板（AlertTimeline 上方增量列表，平滑更新不弹窗）
  - **P2** → TargetTable / SituationMap 静默数据刷新（值班员点击才展开详情）
- z-index 阶梯：P0 警报卡用页面级层（≤100），不碰 SDK 的 99998+

---

## 十、backend 算子工具层（agent/tool）

- `_shared/exceptions.py` 加 `OperatorError` 体系（OP_TIMEOUT / OP_HTTP / OP_PARSE / OP_UNKNOWN）
- `_shared/operators.py`：httpx.AsyncClient 模块级双检锁单例（抄 `_shared/weather.py:36-72`）+ 分项 Timeout（connect 3s / read 30s）+ 重试指数退避（网络错/5xx/429 才重试，抄 `rag/parser/client.py`）+ 慢调用告警 + `areport_service_error("operator", ...)` 运维通知 + `close_operator_client()` 挂 lifespan 关闭序列
- 服务层 `af_intent / af_threat / af_synthesis / af_coa`；`tool/operators.py` 四 @tool（中文 docstring、异常转 ⚠️）
- 分组：`MARITIME_TOOLS = [op_intent, op_threat, op_situation_synthesis]`；op_coa 挂主控（供未来阶段四/人工询问）。**子图节点直接调 _shared 服务层**（绕过 @tool 序列化开销——既有惯例「service 层裸函数，@tool 只给 LLM」）

---

## 十一、lifespan 与配置

**lifespan**：subscriber task 进 create_task 列表；关闭顺序（敏感）：
`subscriber cancel → voice_shutdown → redis pool → mysql → mineru → qweather → close_operator_client`

**配置清单**（config.py 三个新组）：

| 配置 | 默认 | 说明 |
|---|---|---|
| operator_base_url | http://localhost:8005 | 算子服务地址 |
| operator_connect_timeout_sec / operator_request_timeout_sec | 3 / 30 | LLM 慢，read 放宽 |
| operator_max_retries / operator_backoff_initial_sec | 2 / 0.5 | 抄 mineru 风格 |
| tracks_channel / tracks_window_sec | tracks:incremental / 300 | 频道名 / 时间窗 TTL |
| tracks_auto_activation_enabled | true | 总开关（演示可关） |
| situation_channel | situation:cards | 卡片频道 |
| situation_ws_max_connections | 20 | WS Semaphore |
| situation_p1_min_interval_sec / situation_p2_heartbeat_sec | 5 / 30 | P1 限频 / P2 心跳 |
| maritime_graph_timeout_sec / maritime_operator_concurrency | 120 / 5 | 图墙钟 / Send 并行限流 |

---

## 十二、错误处理与降级矩阵（工业级核心）

| 故障点 | 行为 | 兜底 |
|---|---|---|
| operator 不可达/5xx | 重试 2 次 → 该目标 `{status: failed}` 降级，图继续 | 卡片标注「研判降级」；连续失败触发 ops_alert 运维通知 |
| 单目标算子超时 | wrapper 捕获 → unknown，不阻断其它目标 | 30s 心跳下轮重算 |
| 主控 LLM 挂/超时 | WARN 本轮跳过 | 下一秒节拍自然重试 |
| assemble 的 LLM 简报失败 | 降级模板拼接 | 卡片仍推送（综合算子结果在） |
| Redis publish 失败 | WARN 卡片丢一轮 | P2 心跳 30s 兜底刷新 |
| subscriber 断线 | 1s 重连 + 60s 看门狗 | 前端每秒重推自愈 |
| WS 客户端断开 | receive 探测释放 Semaphore | 前端 5s 重连，断连期卡片丢 → P2 兜底 |
| Gate 缓存重启丢失 | 首轮推送强制 P2 静默 | 不产生重启警报风暴 |
| 坏包（JSON 解析失败） | WARN 丢弃该包 | 不影响后续包 |

**可观测性**：1Hz tick DEBUG（入队数/窗口大小）；激活 INFO（skip 原因/耗时/route_to_maritime 调用）；Gate INFO（命中条件 + priority / skip）；算子慢调用 WARN（>80% timeout）；跳拍率日志（健康度指标）。

---

## 十三、实施顺序（每步带验证命令）

1. **operator/ 骨架 + 四算子** → `cd operator && uv run fastapi dev --port 8005` + curl 四端点（真实 LLM key 验证结构化输出）
2. **config 三组 + _shared/operators.py + 异常** → REPL 脚本打 8005 通；lifespan 注册 close
3. **tool/operators.py 四 @tool + MARITIME_TOOLS** → `from app.agent.tool import MARITIME_TOOLS` 冒烟
4. **tracks/**（schemas → window → publish 端点）→ curl 发布 + redis-cli MONITOR 见 tracks:incremental；window 单测（TTL/并发）
5. **maritime 子图**（state → agent → gate → assembly → service → tools）→ 单测：mock 算子断言 Send 并行度 / gate P0·P1·P2·skip 四分支 / 单目标降级 / 首轮 P2 规则
6. **SYSTEM_PROMPT I 段 + lifespan 挂载 + activator + subscriber 接线** → 发航迹：日志见主控激活 → route_to_maritime → MONITOR 见 situation:cards
7. **WS 端点** → python websockets 客户端脚本收卡片 + 心跳 + 断连释放验证
8. **前端**（tracks 模拟器 → situationWs → store → Home 三通道）→ 5174 全链路演练：正常航行 30s 一次 P2 静默刷 / 剧本切「抵近」数秒内 P0 红闪 / 意图微调 P1 看板更新 / 杀 WS 验证 5s 重连
9. **回归 + 文档**：全量 pytest（更新 lifespan 工具数 8→9 相关断言）；根 CLAUDE.md 四项目表 + backend/CLAUDE.md（新模块 / 1Hz 与门禁设计 / 关闭顺序）+ operator/README + BorderCoastalDefense/README

---

## 十四、测试计划

| 层 | 用例要点 |
|---|---|
| operator | 四算子 schema 严格性 / LLM mock 结构化输出 / LLM 失败 502 / coa 规则路径 |
| _shared/operators | 重试（5xx 重试 4xx 不重试）/ 超时映射 OP_TIMEOUT / 慢调用告警 |
| window | TTL 淘汰 / 并发 append+snapshot / 坏 ts 容错 |
| activator | busy-lock 跳拍 / 异常全捕不抛 / drop-stale 取最新 |
| gate | 五条件各自命中 / 迟滞 75 升 60 降 / 5 窗 3 中 / 置信度门 / P1 限频 / P2 心跳 / 首轮强制 P2 |
| 子图 | Send 并行（并发计数器断言）/ barrier 顺序 / 单目标失败降级 / skip 与 hit 两路径 |
| WS 端点 | FakeRedis 推卡转发 / 4401 / 4429 / 断连释放（抄 test_voice_endpoint.py 模式） |
| tracks 端点 | 401 无 token / 合法发布 accepted 计数 |
| 回归 | 全量 pytest 基线不劣化 |

---

## 十五、明确不做（范围护栏）

- 阶段四/五/六智能体（operator 仅留 coa 规则模板端点；阶段四由主控未来扩展）
- 不引入 pinia / router / echarts / 地图库（SituationMap 维持 CSS 雷达占位，容器接口不变）
- 不做 DCPA/TCPA 真实几何解算——越界/会遇类事件由前端模拟器按剧本写入 anomaly_tags，backend Gate 直接消费标签（真实装备接入时由指控平台侧计算并带 tag，backend 契约不变）
- 不动 frontend/（助手 SDK）业务代码；voice / chat / RAG / auth 链路零改动（仅 lifespan 装配追加与关闭序列插入）
- 不做 Gate 缓存 Redis 持久化（重启丢缓存，30s 心跳兜底，已评估可接受）
