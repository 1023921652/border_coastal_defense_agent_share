# CLAUDE.md
所有修改尽量使用async代码
代码中的注释部分，正确的注释需要保留

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

**文档约定**：本文件只保留「不可从代码推导」的知识（设计决策 / 铁律 / 踩过的坑 / 装配顺序）。端点清单读 `app/api/v1/*.py`，配置项读 `app/core/config.py`（按 `# ===` 分组，env 同名大写直接命中），各测试内容直接读测试文件。

## 构建与开发命令

`uv` 管理依赖（Python 3.13 固定），所有命令在 `backend/` 下执行：

```bash
uv sync                          # 安装依赖
uv run fastapi dev               # 开发服务器 :8000（entrypoint = "app.main:app"）
uv run pytest                    # 全量测试
uv run pytest app/tests/test_time_professional.py -v              # 单文件

uv run python -m app.agent.rag.graph_rag.seed --enterprise-id 1   # 图谱 seed（幂等；建库走 POST /v1/graph/admin/ensure-schema 或测试 fixture）
uv run pytest app/tests/test_graph_rag.py -v                      # 图谱集成测试（Nebula 不可达整组 skip）
```

**prod 一次性迁移**（均幂等；默认 dry-run，`--apply` 才执行）。⚠️ **lifespan 的 `Base.metadata.create_all` 已被注释禁用——dev / prod 建表一律走迁移脚本**；且 `create_all` 不会 ALTER 既有表，dev 老库加列同样必须跑对应脚本：

```bash
uv run python -m app.migrations.add_chat_sessions --apply                                     # chat_sessions 表
uv run python -m app.migrations.add_chat_messages_and_keywords --apply                        # chat messages/keywords 表 + sessions 加列
uv run python -m app.migrations.add_chat_assets --apply                                       # chat_assets 资产表
uv run python -m app.migrations.add_chat_notifications --apply                                # notifications 表
uv run python -m app.migrations.add_situation_cards --apply                                    # situation_cards 表（P0 方案链路）
uv run python -m app.migrations.add_report_columns_to_situation_cards --apply                 # situation_cards 加 report/expert 四列（任务终结闭环）
uv run python -m app.migrations.add_token_usages_table --apply                                # token_usages（存量管理员须重新登录才有新 scope）
uv run python -m app.migrations.add_user_sidebar_config --apply                               # sidebar_config JSON 列
uv run python -m app.migrations.add_user_preferences --apply                                  # preferences JSON 列（主题 v3 存储）
uv run python -m app.migrations.add_mineru_categories --apply                                 # MinerU v3 三连：
uv run python -m app.migrations.add_mineru_workspace --apply
uv run python -m app.migrations.rebuild_mineru_collections --apply                            # Milvus schema 变更后必跑
uv run python -m app.agent.rag.mineru_rag.migrations.fix_category_drift --apply
uv run python -m app.agent.rag.mineru_rag.migrations.add_category_name_unique --apply       # 存量同名库 exit 2，先人工改名再重跑
uv run python -m app.notifications.migrations.add_displayed_at --apply
uv run python -m app.notifications.migrations.expand_categories_ops --apply                 # category 扩 'ops'
uv run python -m app.migrations.restore_asset_urls_in_messages --apply                       # 一次性修复历史 data URL→asset://（新数据自动还原）
```

**pytest 配置**（`pyproject.toml`）：`pythonpath=["."]` + `asyncio_mode="auto"`（`async def test_*` 自动识别，无需装饰器）+ session 级 event loop（防 aiomysql 连接跨 loop 复用报 `NoneType send`）。测试一律 `from app.main import app` 绝对导入。

**已知 pre-existing 失败 5 项**（基线即败，非新代码引起，CI 全量前先确认）：`test_chat_completions.py::test_items_route_still_works` / `test_stream_returns_sse_with_done_marker` / `test_openwebui_task_stream_bypasses_agent`（mock chunk 字符串拼接 bug）/ `test_voice_session.py::TestBargeIn::test_barge_in_counts_latin_letters`（时序敏感 flaky）/ `test_coa_agent.py::TestSituationIdAndUpsert::test_wrap_999_to_1`（`repository.py` `_SID_MAX=99999` 与测试期望 999 wrap 不符，文档口径 1~999）。

## 外部服务依赖

- **MySQL**：RBAC + chat history + mineru 元信息 + notifications + token_usages（库中可能残留旧 `defense_*` 表，代码零引用不迁移不 drop）。连接层强制 `SET time_zone='+08:00'`（见「时区统一约定」）。
- **Redis**（`localhost:6379/db=0`）：LangGraph checkpointer（连不上降级无状态 agent）+ slowapi 多 pod 限流 + 语音会话互斥 + mineru 任务状态机。
- **Milvus**（`http://localhost:19530`）：**版本约定（2026-09 版本对齐事故固化）：server ≥2.5.7（当前 milvusdb/milvus:v2.5.27，禁升 v3 / 禁降 2.4），pymilvus 锁 `>=2.5.7,<2.6`**——chapter schema 依赖 2.5.7+ 的服务端 BM25 Function / `multi_analyzer_params` / SPARSE_INVERTED_INDEX 等特性。不可达时 `/v1/rag/*` 返 503，不拖垮 agent。两个方法面约定：① search/query 前必须 `ensure_loaded`（`app/agent/rag/milvus_lifecycle.py`，server 重启/换版后 load 易失）；② **AsyncMilvusClient 只做数据面**（insert/search/delete/upsert），控制面（has_collection / describe / get_load_state / flush / query_iterator）一律 sync `MilvusClient` 单例 + `asyncio.to_thread`。

- **NebulaGraph**（`192.168.139.45:9669`，root/nebula，nebula3-python）：战术知识图谱（graph_rag）。连接池懒加载（不挂 lifespan，不可达时 `/v1/graph/*` 返 503 不拖垮启动）；session 非线程安全，每次执行借还（try/finally release）。**遍历一律 GO 不用 MATCH**（MATCH 依赖 SUBMIT JOB STATS 时效，插入后不自动更新会空结果）；**LOOKUP WHERE 不支持 int 等值**（SemanticError），enterprise_id 过滤 YIELD 回 Python 侧做；DDL 每条需 ~2s 心跳间隔（schema.py `_apply_ddl` 内置）；string 索引必须带长度（`disguise_id(64)`）。nebula3-python 3.8.x：配置类是 `Config`（不是 `Configs`）；`row_values()` 返回 ValueWrapper，Node 须 `is_vertex()/as_node()` 拆包。配置见 config.py graph_rag 段。

**LLM provider** 由 `LLM_PROVIDER` env 切换（`app/agent/llm/__init__.py::_REGISTRY`，未知值回退 deepseek）：`dashscope`（默认，Qwen 多模态，支持 image_url）/ `deepseek`（纯文本）/ `token_plan`（自建 OpenAI 兼容网关，缺 `TOKEN_PLAN_API_KEY` 启动期抛中文 RuntimeError）。新 provider：建 `xxx.py` 暴露 `xxx_llm` 单例 + `_REGISTRY` 加一行懒加载 lambda。Embedding 固定 DashScope `text-embedding-v4`（2048 维）。**模型变体默认约定**：业务 LLM 调用点（全部子代理/RAG 工具/偏好总结/task 直连/voice 直连）一律 `get_llm_no_thinking()`——token_plan 下 bind `enable_thinking=False`（实测 13.7s→1.5s；bind 失败仅 WARN 回退基础单例），bind 产生新 Runnable 不改基础单例；仅面向用户思考展示的主控 agent 用 `get_llm()`（thinking 流式协议，`test_chat_thinking_stream.py` 锁定）。

## 高层架构

`app/` 是**把 LangChain Agent 包装成 OpenAI 标准 `/v1/chat/completions` 接口**的服务：lifespan 构建一次 supervisor 路由型 agent 单例，请求期只按 `thread_id` 从 Redis 恢复会话历史，不重建 agent。

### 请求主链路

```
HTTP /v1/chat/completions   (app/api/v1/chat.py)
   ↓ CurrentUser 强制鉴权（无 token 401）+ with_tenant_context 把 tenant/user/scopes 设进 contextvar
   ↓ _resolve_thread_id：metadata.chat_id → metadata.session_id → X-OpenWebUI-Chat-Id
     → X-Thread-Id → X-OpenWebUI-User-Id → 首条 user 消息 sha1 → uuid 兜底（命中值经 X-Thread-Id 响应头回传）
app/chat/service.py::stream_chat / nonstream_chat
   ├─ OpenWebUI task 请求（最后一条含 `### Task:` / `<chat_history>`）→ 直走 LLM，不进 agent、不写 checkpoint
   └─ 普通对话 → 只取最后一条 user 消息（OpenWebUI 全量历史与 checkpoint 重复，重复传入=重复计费+上下文污染）
                 → agent.astream_events → 末尾 asyncio.create_task(_deferred_persist)
                    （fire-and-forget 持久化，全局任务集防 GC，失败仅 WARN，不阻塞 SSE 收尾）
```

### 启动 lifespan（`app/core/lifespan.py`）

1. import 全部 ORM（auth / chat / agent.rag.mineru_rag / notifications / agent.llm.token_usage.models）+ `verify_mysql_timezone()`（dev WARN / prod 拒绝启动）
2. 预热：jieba 词典、chat_history_root / user_prefs_root 可写探测（失败仅 WARN 降级）
3. 分组 import 工具，**任一组失败 → 该组降级为 `[]` 不阻塞 agent**：rag_tools(3) / mineru_tools(3) / common_tools(ALL_COMMON_TOOLS=4：time+weather3) / frontend_tools(5) / subagent_tools（supervisor=4 个 `route_to_*`：rag_search / weather / maritime_consult / coa，maritime 与 coa_agent 各自独立 try 不拖垮前者）+ coa_tools（op_coa 独立 try）；flat=1
4. `tools_context()`（`app/agent/mcp/client.py`）以 stdio 启动 `python -m app.agent.mcp.main` 子进程，yield 期间存活
5. 按模式装配：**supervisor（默认）** main_tools = time + 5 ui_* + 4 route_to_* + op_coa + mcp（=11+len(mcp)，rag/mineru/common 下沉 inner agent；构建成功后 `set_auto_agent(app.state.agent)` 注入 tracks 激活器供 bridge 回写）；**flat**（`.env` 设 `AGENT_ROUTING_MODE=flat` 灰度回退）全量挂主 agent
6. `set_agent` → `create_agent` + 七层中间件（见下）→ `app.state.agent`（构建失败 → None → HTTP 503）
7. MinerU 元信息对账（回放 Redis `mineru:meta_pending`）+ **8 个后台任务**：chat 资产孤儿 GC(1h) / persist retry(60s) / chat TTL GC(6h) / notif 双阶段 GC(5min+30min) / mineru 文档一致性 GC(6h) / token 用量 flush / **tracks subscriber（增量航迹消费，纯入队）+ maritime timer（研判定时器，见「航迹研判链」）**
8. 关闭顺序：cancel 后台任务（**tracks subscriber/timer 最前**——先停增量消费与研判节拍，防关闭期还在触发主控 LLM）→ token shutdown flush → **voice_shutdown（须在 redis 前）** → redis pool → mysql engine → mineru/qweather/operator/c2（`app.c2.client.close_c2_client`）httpx client

三层降级链（改启动顺序必须保留）：MCP 失败 → 无 MCP 的 agent；工具组 import 失败 → 该组 `[]`；agent 构建失败 → 503；Redis 异常 → 无状态 agent。

### 目录速查

| 路径 | 职责 |
|---|---|
| `app/api/v1/` | HTTP 路由（薄包装）：chat（OpenAI 兼容 + `/v1/models`）/ auth / weather / notifications / voice / user_preferences / mineru_rag（33 端点）/ tracks（航迹发布）/ situation（`POST /api/v1/agent/situation/coa-request` 处置方案生成 HTTP 入口——admin 仿真页「生成方案」按钮 / `GET /api/v1/agent/situation/task-complete` 任务终结通知（见「任务终结闭环」）/ `POST /api/v1/agent/situation/report-review` 专家方案合理性评审回传 / `GET /api/v1/agent/situation/{sid}/coa` 方案与评审回读（评审弹窗刷新/回看数据源，四键直传 structured/override/expert_review）——**四端点免鉴权**（对接文档 `docs/http-api-spec.md` 认证预留；PUT coa 回写保留 CurrentUser））/ simulation（指控平台仿真 HTTP：`GET /api/v1/c2/state` 单响应合并快照+events 增量 / `POST script/start|stop`（以上 CurrentUser 鉴权）；**指控平台系统接口免鉴权**（部署层网络隔离）：`POST /api/v1/c2/card` 态势卡推送 / `POST /api/v1/c2/coa-result` 方案结果推送 / `POST /api/v1/c2/report-result` 简报结果推送 / `GET /api/v1/c2/task-log` 模拟任务执行日志 / `GET scenario|knowledge|tactics` 想定/知识库/战术库分发（tactics 恒独立端点**不并入 knowledge 字典**——知识库随请求直传 operator generate_defense_plan（extra=forbid），混入会被算子 422 拒绝）——服务端是可抛弃模拟件，agent 侧客户端在 `app/c2/client.py`）；`rag` / `contextual_rag` 已注释按需放开。**信封铁律**：`/api/v1/c2|agent` 全部端点统一响应信封 `{code,message,data}`（失败仍真实 4xx/5xx + code 非 0）——由 `EnvelopeMiddleware`（`app/api/envelope.py`，`main.py` 挂载；**不能用 router route_class，include_router 不传播会静默失效**）按前缀自动包装，新端点挂这两前缀即自动入列；5 位码表与路径映射见 `backend/docs/api-envelope.md`；错误信封分支在 `app/core/errors.py`（优先级：信封前缀 → OpenAI /v1 → FastAPI 默认） |
| `app/chat/` | OpenAI 兼容 schemas + 流式/非流式分流（`service.py`）+ `presets.py`（3 条预制问答，前端按钮直发）+ `tool_labels.py`（tool→中文状态文案，与前端 `toolLabels.ts` 镜像）+ `history/`（Chat History v2） |
| `app/auth/` | RBAC：12 表 ORM / Argon2 + JWT 签发校验 + refresh 旋转 / jti 黑名单 + 用户级 logout_at 黑名单 / PERMISSION_TEMPLATES。`/v1/auth/bootstrap` 仅首次部署用（register+建企业+owner 一条龙），≠ 日常 `register`。`/v1/auth/enterprises/register` 自助注册企业（**无 JWT**——两步登录第一步已验证的 identifier+password 即身份证明，creator 自动成 owner；打通「无企业用户拿不到 token」死锁，供 admin 平台用） |
| `app/agent/main.py` | 主 agent 工厂：路由型 SYSTEM_PROMPT（E 文档检索 / G 天气 / H 前端 UI / J 处置方案生成 / 兜底自处理零工具；defense 意图段已删，E/G/H/J 编号保留防引用漂移） |
| `app/agent/llm/` | provider 注册表 + `stream_compat.py`（astream_events v3 兼容）+ `token_usage/`（用量统计子包） |
| `app/agent/middleware/` | 七层中间件（见「Agent 中间件」） |
| `app/agent/tool/` | 公共工具层：`_shared/`（exceptions / weather / dt_format / operators——operator 服务 httpx 客户端）+ time + weather3（latlon）+ `frontend/`（5 ui_*）+ `operators.py`（4 算子 @tool）+ `maritime.py`（海防最新态势快照工具，maritime_consult_agent 内挂）。分组常量在 `__init__.py`：`ALL_COMMON_TOOLS(4)` / `RAG_SEARCH_TOOLS(3)` / `WEATHER_TOOLS(3)` / `FRONTEND_TOOLS(5)` / `MARITIME_TOOLS(3)` |
| `app/c2/` | **永久资产**（不随 `app/simulation` 删除）：`client.py` httpx 客户端（`push_situation_card`/`push_coa_result`/`push_report_result` 零重试永不抛 + `fetch_task_log` GET 任务日志（None=失败/未知）+ `aget_scenario` 进程级缓存 / `aget_knowledge` **实时拉取无缓存**，失败回退 `app.c2.knowledge` 本地兜底——六接口 URL 走 `/api/v1/c2/*` 统一信封，`_unwrap_envelope` 校验 `code==0` 解包 `data`，异常由现有 except 兜底回退本地真相源；`get_c2_client` 双检锁 + `close_c2_client` 幂等）+ `knowledge.py` 防御想定/知识库/**战术库**（T01~T12 稳定字符串 id + `get_tactics()` 深拷贝；恒代码常量注入不随文件覆盖，`TACTICS_VERSION` 独立版本）本地兜底数据 + pydantic 契约 + 文件覆盖 fail-fast + getter deepcopy + 版本常量；真实指控对接只改 `c2_base_url`，真实指控故障时 `knowledge` 作降级源 |
| `app/agent/subagent/` | 2 个 LLM 型子代理（rag_search / weather，6 文件同构：`agent/service/tools/prompts/exceptions/__init__`）+ 1 个编排图子代理 `maritime/`（`agent.py`=海防智能体**双实例**（分析实例供 analyze_node 节点，LLM agent + 独立 checkpoint thread=maritime-auto，与其他子代理 agent.py 范式对齐）+ `graph.py`=海防研判 StateGraph（Send 并行算子直链，每轮必推）+ `classify.py`=global_threat_level→P0/P1/P2 确定性定级（+TargetSnapshot 矩阵元素）+ `bridge.py` 研判结论回写主控记忆，见「航迹研判链」）+ `coa_agent/`（处置方案智能体，常驻记忆 thread=coa-auto + 规则算子工具 generate_coa——**两段式**：generate_defense_plan 四键结构化底稿（润色参考信息完整保留）→ LLM 输出 **targets-only 下发载荷**（`CoaStructuredOutput`：仅 situation_id+targets 逐目标处置指令，md 输出已彻底废除），`_normalize_structured` 代码归一管线兜底（见「P0 处置方案链路」）；双入口 service 核心 `generate_and_dispatch`：admin 仿真页 HTTP coa-request / 主控 route_to_coa(situation_id)）+ `report_agent/`（文书与报告生成智能体，**一次性任务**：无 checkpointer/无工具/无记忆滑窗，日志+结构化处置指令序列化文本（`coa_agent/render.format_structured_plan`，override 优先）注入 HumanMessage 产任务简报 md，见「任务终结闭环」） |
| `app/agent/tracks/` | 增量航迹接入链：`schemas.py`（UpstreamEventStream/UpstreamTargetIncrement——`{batch_timestamp, targets:[{timestamp,target_id,name,type,iff,rcs,position,motion,domain}]}`，extra=forbid）+ `window.py`（TrackWindowRegistry 时间窗 TTL 300s——态势记忆）+ `subscriber.py`（Redis 订阅后台 task，纯入队）+ `activator.py`（研判定时器 + worker 锁 + busy-lock：直调 ainvoke_maritime，不经主控 LLM；持有主控 agent 引用供 bridge 回写） |
| `app/agent/rag/` | RAG 全家桶：`document_rag/`（全 async）/ `contextual_rag/`（仍 sync）/ `mineru_rag/`（全 async，含 MySQL 三表 + Milvus 双集合）/ `parser/`（MinerU httpx + ZIP→chapters）/ `milvus_lifecycle.py` / `graph_rag/`（NebulaGraph 战术知识图谱，REST `/v1/graph/*`，不接 agent） |
| `app/agent/voice/` | 语音会话状态机 + DashScope ASR/TTS（见「语音实时对话」） |
| `app/agent/mcp/` | MCP 服务端（stdio）+ client `tools_context()` |
| `app/notifications/` | 通知：单表 + Redis pubsub SSE + 双阶段 GC + `ops_alert.py`（运维告警） |
| `app/situation/` | 态势卡片存储（`situation_cards` 表）：推卡落库（带 situation_id 业务键）+ 方案回填关联（coa_structured_json / 指挥员 coa_override_json 同行后写赢；**coa_md 列已停用**——md 方案文本废除，列保留免迁移不读写）+ 简报回填（report_md）与专家评审（expert_review JSON 同行后写赢），见「P0 处置方案链路」「任务终结闭环」 |
| `app/simulation/` | **指控平台仿真**（指控平台角色的独立重实现，**可抛弃模拟件**——真实指控系统按同契约 HTTP 对接后整个模块删除；admin「指控平台仿真」页的 HTTP 数据源）：`script.py` 三目标 1Hz 剧本纯函数（300 拍安全阀）+ `publisher.py` 剧本发布器（**必须走 redis publish 刷活跃闸，严禁直调 track_registry.append_batch**）+ `schemas.py` 推送请求模型（extra=allow 容忍卡片字段演进，CoaResultPush structured\|error 二选一——md-only 帧现在 422）+ `state.py` 进程内存单例（环形事件缓冲 500 + 航迹快照 + coa_by_sid 保 50，帧入列走 card/coa-result 端点归一化）+ `task_log.py` 模拟任务执行日志纯函数（确定性种子 + 11 顶层键富字段，同 sid 同卡恒一致）供 `/api/v1/c2/state` 轮询；**state 不跨进程，依赖单 pod 单 worker 拓扑**。**想定/知识库真相源在 `app/c2/knowledge.py`（永久资产，不随本模块删除）** |
| `app/core/` | lifespan / config / logging / tenant（contextvar）/ errors / rate_limit / concurrency / time（北京时区） |
| `app/db/` | mysql（Base + naming convention + engine/session）/ redis（共享 pool + bytes/str 双客户端） |
| `app/data/` | 运行时本地数据（git 外可清）：`chat_history/` jsonl + `documents/`（mineru raw，`MINERU_RAW_FILES_DIR=./app/data/documents`）+ `user_preferences/` md |

## Agent 中间件（装配顺序敏感，first=outermost）

- **main agent 7 元素**：`[ToolError, ModelCallLimit, Orphan, PreferenceInjection, PreferenceSummarization, ContextEditing, ModelRetry]`；**LLM subagent 4 元素**：`[ToolError, ModelCallLimit, Orphan, ModelRetry]`。`ModelRetryMiddleware` 固定列表**最后** = `wrap_model_call` 洋葱最内层，只包 provider 调用（外层业务异常不误重试）。回归测试守护装配序（`test_tool_error_middleware.py` 等），**新增中间件必须同步改测试**。
- **ToolErrorMiddleware**：工具异常 → `on_error` 文案 → `ToolMessage(status="error")` 喂回 LLM 继续循环（MCP 工具无降级包装，靠它兜底）。穿透白名单 `reraise=(TenantContextMissingError, ToolInvocationError)`——前者项目铁律走 500；`GraphBubbleUp` 与 `CancelledError` 恒穿透不可配置。
- **ModelRetryMiddleware**：默认 `max_retries=3` / `retry_on=(openai.APIError,)` / **`on_failure="error"`（不用官方默认 "continue"**——流式下 continue 的错误 AIMessage 无 stream 事件，前端半截回答 + checkpoint 与持久化不一致）。
- **ModelCallLimitMiddleware**：`run_limit=50` / `exit_behavior="end"`（超限正常 END 非异常）；UntrackedValue 每 run 归零不写 checkpoint。
- **OrphanToolCallSanitizerMiddleware**：model call 前剔除无 ToolMessage 响应的孤儿 tool_calls（工具改名/删工具后旧 thread 历史仍可用），**不要移除**。
- **ContextEditingMiddleware**（仅 main）：超 20_000 token 把 keep=3 之外的旧 ToolMessage 换 `[cleared]`；**请求副本语义**——编辑不写回 checkpoint，持久化/偏好总结读到原文。
- **偏好三件套**见「用户偏好学习」。

## Agent 工具层与子代理约定

- 主 agent supervisor 模式 11 + len(mcp) 工具（time + 5 ui_* + 4 route_to_*（rag_search/weather/maritime_consult/coa）+ op_coa + mcp）；兜底对话（身份/闲聊/开发中/已下线 defense 业务）由 SYSTEM_PROMPT 自处理零工具调用；SYSTEM_PROMPT **I 段**单工具分流——I-a 要最新研判 → 优先引用对话历史最新 `[海防研判]` 记录，需刷新/深入时调 `route_to_maritime_consult(question)`；I-b 历史态势/研判结论追问 → 同走 consult（海防智能体凭 maritime-auto thread 跨轮研判记忆作答，涉实时态势时自主调其内部工具 `refresh_maritime_assessment` 刷新快照）；自动研判结论以 `[海防研判 HH:MM:SS]` 问答记录出现在主控对话历史，可直接引用；**J 段**处置方案生成——值班员凭态势 id 调 `route_to_coa(situation_id)`（态势 id 见 P0 卡片头部或 [海防研判] 记录；未给 id 反问不瞎猜）。
- **@tool 层（route_to_*）永远 try/except 返回字符串不抛**，让 agent 可继续对话；但 `TenantContextMissingError` 必须 re-raise（系统级 bug 走 500）。
- **内层 LLM agent 超时双保险**：`asyncio.wait_for` 墙上时钟（rag=60s / weather=20s）+ `recursion_limit`（15/12）。
- **inner agent 懒加载**：lifespan 不构建，首次调用时双检锁 `asyncio.Lock` 构建；`get_subagent_checkpointer()` 按子代理名 namespace 隔离。
- **跨 task tenant 兜底**：inner agent.ainvoke 前包 `propagate_tenant_context_from_config(config)`（`app/agent/subagent/_shared.py`）——contextvar 已 set 沿用，否则从 `config["configurable"]` 重建。
- **子代理扩展范式**（新业务照抄）：① 建 `app/agent/subagent/<name>/` 6 文件包；② `app/agent/tool/__init__.py` 加工具分组常量；③ `lifespan.py` subagent_tools 追加 `route_to_<name>`；④ 主 agent SYSTEM_PROMPT 意图段上移。主 agent 工具数稳定 5-15 个。

## RAG 子包（`app/agent/rag/`）

两级 Milvus 集合：chapter（父，BM25 sparse）+ sentence（子，dense）。检索默认**父子查询**（sentence 召回 → 聚合 doc/chapter），另有 BM25 全文路径做字面精确匹配。

- **`document_id = CRC32(document_title)`**（同名 doc 二次插入=追加 chapter）；**`chapter_id` 仅文档内唯一**，所有 chapter 查询必须配 `document_id`。
- **多语言分词**：`chapter_text` 按 `language` 字段选 analyzer（chinese/english/icu 兜底），必须传 `multi_analyzer_params=`（不是 `analyzer_params=`，否则 pymilvus 报 1100）；`by_field` 值必须恰等于 analyzers 的 key（`detect_language` 已保证）。
- **async 命名约定**：sync 版加 `a` 前缀（`ainsert_chapters` 等）；sync 版保留供脚本/测试。document_rag 全链路 async；contextual_rag 仍 sync（每 chunk 调 LLM 生成上下文摘要，异步化留待后续）。
- **MinerU**：HTTP API 集成（httpx multipart 上传 → ZIP → H1/H2 切 chapters）。三层隔离：`mineru_categories`（同企业 name 唯一 409）/ `mineru_folders`（**2 层嵌套上限**，三层 422）/ `mineru_documents`（visibility public/private，repository list 自动加 `(eid=?) AND (visibility='public' OR owner=?)`）。父子检索 TOP_DOCS=3 / TOP_CHAPTERS=2；任务 TTL 1 天；文档移动校验同 (eid, category_id)。`.env` 无 MinerU 段，靠 config.py 默认值。
- **graph_rag**（NebulaGraph 战术知识图谱，REST `/v1/graph/*` 8 端点，**刻意不接 agent**）：目标背景检索——控制人穿透（GO 变长边集 + Python DFS 重建路径，confidence 连乘）/ 团伙网络 / 套牌链（正反向合并还原前身身份）/ 地缘聚合。单 space + enterprise_id 属性过滤隔离（跨租户整条丢弃 + 404 不泄露存在性）；写入注入防护三件套：`validate_identifier`（支持中文车牌，拒绝引号/分号/空白）+ `escape_ngql_str` + 列白名单 TAG_COLUMNS/EDGE_COLUMNS。配置收敛全局 Settings（子包零本地 config）；领域异常 `exceptions.py` → 路由层 `_to_http` 统一翻译（503 附运维通知）。

## Chat History v2（`app/chat/history/`）

MySQL 四表（sessions / messages / keywords / assets）+ 文件双写（jsonl + manifest），挂 `/v1/chat/*` 路由（`app/chat/history/routes.py`）。

- **永不阻塞主聊天路径**：`apersist_messages` 每条消息独立 try/except，MySQL/文件/jieba 三层失败互不影响；文件 IO 走熔断器（5 次失败 open 60s）。
- **双写顺序**：MySQL → jieba keywords → 文件；MySQL 幂等命中则后续跳过。manifest 原子写（`.tmp` + `os.replace`）。
- **跨租户隔离**：repository 全部 where 加 `enterprise_id`，跨租户返 NotFound 不抛 403（防存在性泄露，见「多租户 contextvar 约定」）。
- **图片资产（Phase 2）**：magic bytes 嗅探 mime（不信客户端 Content-Type）/ **EXIF 强制剥离（军事安全要求，不开关不配置）** / sha256 内容寻址去重（同 enterprise 同 sha 复用行 `ref_count+=1` 不重复写文件）/ 配额软限制 500MB / Range 透传 / LRU + orphan GC（orphan 已挂后台 1h）。历史消息里的 `asset://` 协议在调 LLM 前会换 base64 data URL，持久化时由 `chat/service.py` 还原（老数据跑 `restore_asset_urls_in_messages` 修复）。
- **TTL**：`_chat_ttl_gc_loop`（6h）按 `chat_ttl_months`（默认 6，0=禁用）逐 enterprise 删过期消息 + 资产 ref_count 级联。
- 配置集中在 `app/core/config.py` 的 `chat_history_*` / `chat_asset_*` / `chat_ttl_*` 组。

## 通知系统（`app/notifications/`）

单表状态机 `unread → read → archived →（30d 物理删）`；MySQL 落库 + Redis pubsub SSE 实时推（`/v1/notifications/stream`）。category 含 `ops`——`ops_alert.py` 被动捕获基础设施异常/后端 500 推运维告警，进程内存冷却窗口（`notif_ops_cooldown_sec=600`）防风暴。

- **`displayed_at` 是 toast 弹出真相源**（NULL=未弹）：NORMAL 弹过永不重弹；SEVERE（弹过+unread）登录重弹直到人工处理。修「一次性弹出全部历史」bug 的关键。
- **SSE**：单用户单连接（Redis `SET NX` 信号量，抢不到 429）；15s 心跳防 nginx 超时；响应头 `X-Accel-Buffering: no` 必带。
- **双阶段 GC**：每 5min archive（read+7d+非 critical）+ 每 30min purge（archived+30d），每阶段独立 try/except 永不抛。
- MinerU 异步入库终态经 fire-and-forget 钩子广播（`_maybe_broadcast_ingest_result`），失败仅吞。

## 语音实时对话（`app/agent/voice/` + WS `/api/v3/voice/session`）

全双工：AudioWorklet 16k PCM → DashScope 流式 ASR → `stream_chat`（复用主 agent）→ 切句喂 TTS → 24k PCM 下行。`session.py` 状态机 LISTENING→THINKING→SPEAKING，含 barge-in 打断、回声防御（echo guard 拦截 TTS 播放期间 ASR 收到的自身声音）、turn 代际防迟到分片。横切：query `?token=` 认证（4401）/ Redis SET NX 单会话互斥（4409）/ Semaphore 并发上限（4429）/ 60s 心跳。配置见 config.py voice 组（`voice_max_concurrent_sessions=8` 等）。**关闭顺序铁律：`voice_shutdown()` 必须在 redis pool 关闭之前**。语音链路消费 SSE 契约（content delta + tool_status），thinking/ui_action 帧被忽略——改 SSE 帧结构必须跑 `test_chat_stream_v3.py` 确认 voice 兼容。

## 航迹研判链（tracks → 定时器激活 maritime 图 → 算子确定性定级 + 海防智能体 AI 标题与文案 → 每轮推送 + 回写主控）

「定时节拍全量研判」：指控平台增量航迹持续入窗 → **可配置定时器**（`tracks_maritime_interval_sec` 默认 30s）到点且**近端有推送**（近 `tracks_push_fresh_sec` 默认 5s 内 subscriber 有收包）才跑一轮研判 → **算子 global_threat_level 确定性定级 P0/P1/P2** + 海防智能体产 AI 标题（headline）与 AI 研判文案（synthesis_text） → **每轮必推卡** → 回写主控记忆。**激活链路不经主控 LLM**（activator 直调 `ainvoke_maritime()`），主控零成本获得研判上下文。

**upstream 数据契约（表1-1~1-4）**：`POST /api/v1/agent/tracks/publish` 收 `UpstreamEventStream`——`{batch_timestamp:int UTC秒, targets:[{timestamp:int, target_id, name, type, iff:friendly|hostile|unknown, rcs, position:{x,y,lon,lat,alt}, motion:{speed m/s, heading 0-360}, domain:air|vessel}]}`（全 extra=forbid，批上限 200/413）。**旧 anomaly_tags/flag 打标机制已废除（勿复活）**——全部几何判定（zone/CPA/TCPA/平行基线/机动识别）移入 operator 特征提取算子，backend 与模拟器只推原始数据；黑名单语义由 `iff=hostile` 承接；speed 统一 m/s。坐标：原点指挥所 (121.62, 31.20)，x 东 y 北 km。**operator 侧契约（2026-11 规范 v2）**：type 14 枚举（air 9 + surface 5，域由 type 判定）/ 意图 8 类 / threat_index(0-1) 四级阈值 0.32/0.55/0.75；`operators.py::schema_from_points` 做单位换算（alt m→km ÷1000、speed m/s→km/s ÷1000、t 相对首点秒）。

```
POST /api/v1/agent/tracks/publish → Redis tracks:incremental
  → subscriber（lifespan 后台 task，纯入队：订阅循环 + 60s 看门狗 + 坏包丢弃）
    → TrackWindowRegistry（TTL 300s 态势记忆；iff=friendly 友方目标 subscriber 入窗前丢弃，不参与研判）
  → activator.run_maritime_timer（lifespan 后台 task，每拍四道闸：
      ①总开关 ②worker锁维护 ③近端推送活跃闸 ④busy-lock 跳拍 drop-stale）
    → ainvoke_maritime() 直调：
      prepare → [Send×N] intent → join → [Send×N] threat → assemble → analyze_node → END
      （intent/threat/synthesis 是 operator :8005 四算子中的三个确定性规则算子（纯函数毫秒级，
        POST /api/v1/operators/{assess_intent|evaluate_threat|assess_situation|generate_defense_plan}，
        统一错误体 {"error":{code,message,operator}}）——
        assess_intent E1~E6 六证据 BPA + Dempster 融合 + BetP（意图 8 类域）/
        evaluate_threat AHP 判断矩阵(CR<0.1) + 梯形隶属度模糊综合评判（threat_index 0-1，
        四级 low/moderate/high/severe 阈值 0.32/0.55/0.75）/
        assess_situation 态势综合（主攻方向加权圆统计+一致性系数/告警四类模板）；
        第四个 generate_defense_plan 供 coa_agent 用（见「P0 处置方案链路」）。
        想定/知识库真相源在 backend（agent 侧经 c2 客户端 GET 回环拉取，失败回退
        app/c2/knowledge.py 本地兜底；GET /api/v1/c2/scenario|knowledge
        免鉴权分发），算子纯无状态参数化保留；httpx 客户端在
        tool/_shared/operators.py——build_target_schema 把窗口 ≥2 点累积转 operator TargetSchema
        笛卡尔航迹（<2 点跳过该目标）；单目标失败降级 status=failed 不阻断整图）
      （assemble=矩阵构建+综合算子+卡片数据层；analyze_node=classify 确定性定级
        +海防智能体 AI 标题与四段文案（三段凭 checkpoint 记忆对比）+推卡+回写主控）
  → analyze_node：卡片经 c2 客户端 httpx POST /api/v1/c2/card → 端点归一化入 state
    → admin 仿真页轮询 /api/v1/c2/state
  → bridge.aupdate_state：[海防研判] 问答对插入主控 supervisor-auto thread（零 LLM 成本；
    graph.py analyze_node 内 writeback 调用已启用，降级轮模板 analysis_md 同样回写）
主控侧单工具（值班员主动询问）：route_to_maritime_consult（问题转发海防智能体，
  凭 maritime-auto thread 跨轮研判记忆作答；涉实时态势时智能体自主调
  refresh_maritime_assessment 重跑三算子取最新快照）
```

**前端单卡槽语义**（admin `views/simulation/`）：中央同一时间只显示一张卡——最新非 P2 卡替换 `activeCard`；P2 静默只进研判流水。流水全优先级进入（P0/P1 上限 30 条、P2 单独限 10 条防心跳挤掉历史态势）。每轮新 situation_id，「生成方案」按钮状态随轮重置属预期（方案回看走顶部「显示处置方案」按钮，恒显最新）。

**不可从代码推导的设计决策**：

- **分级是智能体外部的确定性映射，reason 字段已永久删除（勿复活）**：`classify.py::classify_priority(global_threat_level)` 把态势综合算子输出的 global_threat_level 直映射 P0/P1/P2（severe→P0 / high→P1 / moderate、low→P2；缺失/未知值（含 v2 前旧枚举 important/normal）→P2 宁可不升级），在 `graph.py::analyze_node` 先于且独立于 LLM 执行——LLM 失败/抖动不影响分级。卡片**无 reason 字段**（全链路已删：classify 不产、card 不带、coa 摘要/prompt 不注入、bridge 摘要与前端不渲染）。海防智能体产 headline 标题与 AI 研判文案（synthesis_text → `card.synthesis.ai_assess`，admin 综合态势面板打「AI 研判」标签渲染）；智能体失败 → headline 降级模板 `fallback_headline`（headline 是系统展示字段，模板降级不算冒充 AI）、ai_assess=None 前端不打标签，算子文案照常渲染。旧 LLM 分级（AnalysisCardText.priority）与阈值兜底（0.75/0.60/300s + 禁区/机动关键词）已删除，勿复活。
- **友方目标入窗前过滤（subscriber 咽喉点，勿挪 append_batch 原语）**：`iff=friendly` 目标不参与研判链（意图/威胁/态势/方案），`subscriber.py::_handle_message` 在 `append_batch` 前整点丢弃（丢弃数打 DEBUG——1Hz 持续含友方，INFO 会 86400 行/天刷屏）。上游契约不变（publish 端点照收 friendly，producer 零改造，对接文档 6.1.4 已注明）；`mark_push_received` 照刷——友方-only 批也是「producer 活着」证据，闸③语义不因过滤改变（窗口空走既有 M_NO_DATA→INFO 路径）。过滤放 subscriber 不放 `append_batch`（原语保持「给什么收什么」，测试直调它）。剧本 5 目标中 T-01/02/03 是 friendly——e2e 演示矩阵只剩 T-17/T-21 属预期；operator 侧 friendly 分支（E1 友方证据/威胁降权/方案 skip）由 `operator/tests/test_operators.py` 直连独立守护，链路不再触达属预期。
- **定时器四道闸顺序敏感**（便宜在前）：总开关 → worker 锁维护（active 续期/passive 重抢，每拍天然覆盖周期维护）→ 近端推送活跃闸（近 `tracks_push_fresh_sec` 默认 5s 内 subscriber 无收包即跳过——**勿改回窗口非空判定**：窗口 300s TTL 太粗，剧本停推后最长 5 分钟仍非空，每拍白跑一轮智能体 LLM；近端活跃闸停推即秒级静默，恢复推送下一拍复活）→ busy-lock 跳拍（一轮可达十余秒与周期同量级，跳拍 drop-stale 取最新快照不追旧账）。
- **近端活跃闸实现（`activator.py`）**：模块级 `_last_push_ts`（`time.monotonic()` 单调时钟，不受系统时钟跳变）+ `mark_push_received()`（subscriber `append_batch` 成功后延迟 import 调用；吞异常只 WARN——收包热路径故障不能阻塞入队；坏包丢弃路径不刷 ts）。跨任务无锁安全：subscriber 与定时器同事件循环单线程。`_last_push_ts=0.0` 首拍必跳过（无数据不跑）。passive 进程也刷 ts（subscriber 无锁归属判定，所有进程都入队）——升级 active 时本地 ts 是真实值。
- **Send 链式 fanout 的 N² 陷阱**：Send 节点的 conditional edges 每实例完成各触发一次（各自只见部分 state），intent→threat 直接链 Send 会把 threat 调用放大 N 倍——**中间加空 join 节点**收敛（普通节点把同 superstep 并行写归一）。`test_maritime.py` barrier 断言是 N² 回归守护。
- **海防智能体（analyze_node 节点用分析实例，`agent.py`；编排图在 `graph.py`）——双实例隔离输出契约**：分析实例 `create_agent(tools=[])`——**pydantic `AnalysisCardText` 为契约单一真相源**（双字段：headline min/max_length 1~60 + synthesis_text min_length=1）：字段规范由 schema 自动生成嵌入分析 prompt（`_analysis_schema_json()`，永不漂移），输出经 `_parse_card_text`（剥围栏→json.loads→正则回退）+ `model_validate` 校验（headline 空/超长/文案空 → 整包拒绝 → headline 模板 + ai_assess=None 降级，不部分采纳残缺输出）。**不用 ToolStrategy**：其内部强制 `tool_choice="required"`，当前 token_plan 私有端点（deepseek-v4-flash）在该模式下挂死（实测 >150s，纯文本 JSON 路径 12s 正常）。咨询实例（consult 工具）自然语言 prompt、无结构化契约，挂内部工具 `refresh_maritime_assessment`（`tool/maritime.py`——按时间窗最新航迹并行重跑三算子的只读快照，镜像 graph 的 prepare→intent→threat→assemble 链但无推卡/回写，不影响自动研判；归 tool 层但依赖 subagent.maritime.assembly 纯规则函数，无环——前提是 `subagent/maritime/__init__.py` 不 re-export 任何符号（曾 eager import service 构成 service→graph→agent→tool.maritime→assembly 包级回环）；**matrix 每项必带 target_id 键**，fallback_synthesis 生成 priority_order 依赖，形状对齐 graph `_build_matrix` 的 `vars(s)` 输出）。两实例共享 checkpointer（`checkpoints:subagent:maritime`）+ thread=`maritime-auto`（无冒号铁律）→ 记忆互通（consult 凭研判历史作答）；system_prompt 静态注入不进 checkpoint，契约互不污染。只产 card 的**AI 文案层**（headline + synthesis_text；analysis_md 标题即 AI headline），score/level/position 数据字段由算子确定性生成、prompt 铁律禁止编造。任何失败（构建/LLM/超时/校验不过）→ `None` → headline 模板 + ai_assess=None + 模板 analysis_md，**card 必推**。记忆滑窗（分析/consult 成功后触发）：thread 超 `maritime_agent_memory_max_messages`(40) 时 `aupdate_state`+`RemoveMessage` **按完整轮**删（轮边界 = Human 起、下一 Human 前，覆盖未来挂工具后的 tool_call 轮，拆开删会留孤儿 tool_call 炸后续调用；失败仅 WARN）。
- **synthesis_text 四段结构（①恒出②③④记忆驱动）——三段取材源 = 智能体 checkpoint 对话记忆**：AI 研判文案四段——【研判】每轮必出（≤70 字综合分析）、【变化】（≤60 字轮间变化：新出现/消失/等级跃变/意图转变）、【前兆】（≤40 字演变预警：预计≤N 拍升级）、【稳定】（≤30 字结论抖动提示勿随单轮结论反复调整部署）；后三段**有记忆对比依据才写**（无依据只出【研判】，更短更快）。后三段由智能体凭 **checkpoint 对话记忆**（`maritime-auto` thread 历史消息：历轮「当轮研判矩阵+研判结论 JSON」，记忆滑窗 40 条≈20 轮）与当轮矩阵对比产出——曾实现 `history.py` 代码层确定性事实层（ring diff/线性外推/抖动检测注入 user message），**已按用户裁定删除勿复活**。**checkpointer 依赖随之升级**：`subagent_checkpointer_enabled=False` 或 Redis 故障 → 分析实例无记忆 → 三段永远不写只出【研判】，card/定级/降级语义不受影响（自然降级，无需代码分支）；prompt 铁律「记忆中没有的禁止编造；记忆中无历史研判记录时只输出【研判】段」防臆造。**不加 synthesis_text max_length**：超长 ValidationError → 整包拒绝 → ai_assess=None 丢全部 AI 文案，误杀代价大于收益；字数靠 schema description 段级预算 + prompt 铁律 + 消费侧截断 `[:240]` 三层控。前端 `SituationPanel.vue` `.ai-text` 已加 `white-space: pre-line` 分行渲染。
- **图 checkpointer（`get_maritime_app` 懒构建）**：maritime StateGraph 配 Redis saver（namespace `checkpoints:subagent:maritime-graph`，与智能体记忆 `checkpoints:subagent:maritime` 区分；TTL `redis_checkpoint_ttl_minutes` 自动过期零清理）——**仅调试回看每轮完整 state 用，无会话语义**：每轮仍空 state 全量解算。**每轮唯一 thread_id 铁律**（`maritime-graph-YYYYmmdd-HHMMSS-毫秒`，service 生成并随返回透出）：同 thread 会从上次 checkpoint 恢复叠加旧 state，merge_dicts reducer 累积旧目标，绝对禁止复用。saver None（Redis 故障/subagent_checkpointer_enabled=False）→ 图无 checkpointer 照常跑且**不缓存实例**（Redis 恢复后下一轮自动带上）。调试回看：redis-cli `KEYS checkpoints:subagent:maritime-graph*` 找 thread → `(await get_maritime_app()).aget_state({"configurable": {"thread_id": ...}})` 回看 matrix/intent_results/threat_results/synthesis/card（targets 内 pydantic TargetSchema 经 JsonPlusSerializer 序列化往返，集成测实证）。
- **bridge 回写语义（`bridge.py`）**：card 推送后把 `[海防研判 HH:MM:SS]` Human + analysis_md 的 AIMessage 对 `aupdate_state` 进主控 supervisor-auto thread——**as_node=模型节点（运行时探测，langchain v1 是 "model" 旧版 "agent"，写死会抛 InvalidUpdateError）+ 消息无 tool_calls → 路由 END → next=() 干净态**，后续 nonstream_chat 正常续跑（`test_maritime_supervisor_bridge.py` 用真 Redis saver 实证）。失败仅 WARN（card 已推，回写只是记忆增强）。analysis_md 截断 4000 字符防撑爆主控上下文。
- **后台 task 无租户上下文**：海防智能体的 config 必须显式带 tenant 三元组（`tracks_system_tenant_id/user_id`）+ `propagate_tenant_context_from_config` 包裹——后台 create_task 无 HTTP 入口，contextvar 为空。
- **多 worker 防重复（锁归属 activator）**：Redis `tracks:subscriber_lock`（TTL `max(90, interval×3)`，每拍 acquire-or-keep 续期）；拿不到锁的进程降级 passive（只入队不研判）。Windows dev 清场必须按 PID 杀进程树，残留进程会持锁把新进程挤成 passive。**锁三操作全走 Lua**（`activator.py`）：acquire-or-keep（锁归我原子续期，不归才 NX 抢）+ 重建路径不释放锁（仅任务取消时 Lua 比对删除）——曾有「GET 比对 + DELETE 释放→重抢」写法，因 `str_redis_client` 实际返回 bytes（见坑列表）str 比对恒 False 释放哑掉，单实例看门狗重建后 NX 撞自己未过期的锁，active/passive 每 60s 交替。**锁维护必须周期执行**（`_maintain_worker_lock`，每拍调用，active/passive 一视同仁）：锁易主立即降级（防双 active 双跑）、passive 周期重抢（持有者崩溃后最坏 TTL+interval 内接管）——曾只在循环建立时判定一次 active，持续消息下循环永不重建，Windows 强杀 worker 残留锁（`finally` 释放不执行）后新进程永远 passive，症状：研判链死、重启才恢复。锁历史上在 subscriber 收包循环内维护，随激活方式改定时器而迁至 activator（key 名不变）。
- **`str_redis_client` 名不副实（bytes 陷阱）**：`app/db/redis/clients.py` 双客户端共享同一 connection pool，decode_responses 在 pool 建连接时已定型——`str_redis_client` 的 `decode_responses=True` 实际不生效，`get/hget` 返回 bytes。现有消费方恰好全 bytes 兼容（`int(b"...")` / `json.loads(bytes)` / EXISTS）；**禁止对它的返回值做 str 等值比对**——需要 value 比对（锁/信号量释放）一律放 Lua 里在服务端做。
- **thread_id 不用冒号**（`supervisor-auto` / `maritime-auto`）：chat history 文件持久化拿 thread_id 当文件名，冒号在 Windows 非法。
- 阈值归属：定级映射表（severe→P0 / high→P1 / moderate、low→P2）在 `maritime/classify.py`；运行参数（定时器 30s / 图墙钟 180s / Send 并发 20 / 智能体 45s / consult 60s / 记忆 40 条）在 config.py；**想定/知识库真相源在 `app/c2/knowledge.py`（永久资产，修改只改该文件，版本常量 SCENARIO_VERSION/KNOWLEDGE_VERSION 须人工递增；2026-11 规范 v2 结构：Scenario 带 enemy_side/border_label + zones kind 6 枚举（圆 early_warning/identification/alert / 带 territorial_sea/contiguous_zone/eez，形态由 kind 决定），知识库 units（kind hard|soft/domain/asset/capabilities[]/range_km/reaction_s/intercept_speed_mps/magazine(-1 不限)/simultaneous）+ capabilities 能力名字典（label/engages 14type/pk/soft/layer 0~3）+ feature_rules（label/degrade{能力:系数}，判定键固定 5 种：超低空突防/低空掠海/蛇形机动/高速突防/隐身目标）+ intent_policies 8 类布尔（intercept/soft/monitor/note）；`SIMULATION_SCENARIO_FILE/SIMULATION_KNOWLEDGE_FILE` 可文件覆盖——配置项历史命名，由 app/c2 消费——坏文件 import 期 fail-fast 拒绝启动；getter 每次深拷贝防篡改）**。成本意识：每拍一轮智能体 LLM（**双实例均已禁 thinking**（公共 `get_llm_no_thinking()`：token_plan deepseek-v4 系是 reasoning 模型，80 字研判文案禁思考后单拍 13.7s→1.5s；原 `_analysis_model()` 已下沉为公共变体，咨询实例同禁）；实拍中位 ~2s，偶发 13s 服务端抖动由 45s 超时 + busy-lock 跳拍兜底），默认 2880 轮/天。
- 测试：`test_maritime.py`（classify 定级映射 + 每轮必推 + barrier 守护 + 图 checkpointer 真 Redis 回看）/ `test_maritime_agent.py`（双字段 schema 校验/降级/prompt 记忆取材断言）/ `test_maritime_supervisor_bridge.py`（真 Redis as_node 实证）/ `test_tracks_activation.py`（定时器四道闸 + 坏包不刷 ts + 锁维护四态）/ `test_simulation_knowledge.py`（真相源端点免鉴权契约 + getter 深拷贝 + 文件覆盖 fail-fast + scenario GET 缓存 / knowledge 实时拉取 / GET 失败回退 app.c2.knowledge）/ `test_simulation.py`（剧本数学 + state 窗口 + card/coa-result 端点免鉴权入 state 与 422）/ `test_tracks.py` 全部打 `no_db_reset` marker（纯内存单测跳过 conftest 全表 TRUNCATE，单文件 26-42s；maritime 图用例另有 autouse fixture 清图实例单例，跨测试不串味）。**ts 必须相对当前时间生成**（`_pt(ts=int(time.time())-N)` 工厂，timestamp 是 int UTC 秒）——写死历史时间的测试点隔天被 TTL 窗口当过期点清掉，append 返回 0 断言全崩（写测试当天绿、跨天集体红的隐形陷阱）。**conftest `_isolate_c2` autouse 铁律（零真网）**：c2.push_* 打桩 AsyncMock + scenario GET 缓存预填本地真相源（knowledge 无缓存走打桩 get_c2_client 失败回退本地）——生产者经模块属性访问（`from ... import client as c2` + `c2.push_*`）故打桩全链路生效；新生产者若 from-import 直绑函数名则打桩失效会发真 HTTP。

## P0 处置方案链路（situation_cards → coa_agent → coa_result 帧 / 主控对话）

研判卡片带 `situation_id`（**1~999 纯数字**循环取号：MySQL `MAX(CAST AS UNSIGNED)` %999+1，满 999 wrap 回 1 由 `save_card` upsert 顶替最旧槽位并**清空旧方案/override/简报列**；值班员口述友好）落库 MySQL（`app/situation/`）→ 双入口激活方案生成智能体 `subagent/coa_agent/` → 方案回填同行（关联）+ 经 c2 客户端推送 `coa_result` 帧到 `POST /api/v1/c2/coa-result`（admin 仿真页轮询后自动弹独立方案模态框，含关联态势卡摘要）。

- **双入口共用 service 核心**（`coa_agent/service.py::generate_and_dispatch(situation_id, suggestion="", constraints="")`，**永不抛**，返回单行短摘要（`render.summarize_structured_plan`：N 目标/战术标题串）或 ⚠️ 文案）：入口1 admin 仿真页按钮（HTTP `POST /api/v1/agent/situation/coa-request`——`suggestion` 为值班员人工处置指令、`constraints` 为人工处置约束（确认对话框双 textarea 默认空仅 placeholder 提示、可留空；pydantic 类型声明兜底 + api 层 strip + 防御性截断 500/300 字）→ api 层 `create_task` fire-and-forget，任务集防 GC）；入口2 值班员对话（主控 J 段 `route_to_coa(situation_id, suggestion?, constraints?)` @tool → 文本回对话，口头指令/约束透传）。对话入口也推送 coa_result 帧——admin 仿真页轮询后同步弹方案模态框。`_generate` 全链路 monotonic 计时（`t0` 起点），推送方案帧后成功 INFO 带 `elapsed=%.2fs`（查库失败/LLM 失败/推送失败 WARN 分支同带——失败耗时是超时诊断关键）。
- **值班员指令/约束注入语义（generate_defense_plan 契约无此参数→润色层承接）**：suggestion / constraints 经 `_situation_md(card, suggestion, constraints)` 注入智能体 user 消息的「值班员处置指令」（方案全局行动中采纳体现）与「值班员处置约束」（方案处置约束段完整体现、必须严格遵守）段；LLM 拿 generate_coa 返回的底稿后按指令/约束润色定稿，与算子约束冲突以更严格者为准。审计随结构化指令采纳后自然入档（coa_structured_json 回填）。in-flight 去重键仍只按 sid（生成中重复请求直返「生成中」，不比较指令差异）。
- **关联态势数据由后端组装**：前端本地 P0 卡可能已被关闭/顶替，coa_result 帧的 `card` 摘要（priority/headline/generated_at/targets 四字段（reason 已永久删除）；targets 内层为 tid/name/iff/intent_label/threat_index/threat_level_label 新契约）从 MySQL `card_json` 精简——前端零查找。
- **两段式方案生成（结构化底稿 + 润色定稿 targets-only）**：`generate_coa(situation_id)` 工具——查卡 → 卡 targets 逐个 `build_target_schema` 按时间窗重建航迹（窗口过期目标记 missing，全 missing 返 ⚠️「航迹窗口已过期」不瞎造）→ **链式回灌**：先 `af_assess_situation` 取逐目标 intent/threat 回灌（失败降级不回灌，plan 内部自算，链路不断）→ `af_plan_generation(schemas, scenario, knowledge, intent_results, threat_results)`（想定/知识库经 `app/c2/client.py` GET 回环拉取：scenario 进程级缓存、knowledge 实时拉取，失败回退 `app.c2.knowledge` 本地兜底）→ 返回**结构化底稿 JSON 四键保持不动**（summary/target_plans（soft_kill 单条 + intercept_layers 梯次，InterceptionItem 同构）/timeline/resource_usage——润色参考信息完整 + operator 契约不破）。LLM **输出** schema 收窄 targets-only（`CoaStructuredOutput.model_json_schema()` 自动嵌 prompt：仅 situation_id + targets[]，每目标 tid/name/policy_note/**tactic_ids**/tactics 展示串/monitor_only/skip_reason/soft_kills 多条/intercept_layers/actions 行动序列——研判上下文不进输出，卡片已有），timeline/resource_usage 仅供把握全局节奏不得出现在输出；prompt 铁律**禁止编造底稿之外的装备/弹药数据、禁止篡改研判数据、tactic_ids 只能用战术库方括号 id 每目标 1~3 个**。工具失败时直接用可用文案降级输出（「永不抛」铁律）。模型禁 thinking（`get_llm_no_thinking()`，结构化指令输出无需长思考，token_plan 下提速）。
- **归一管线 `_normalize_structured`（代码层兜底，prompt 指令不背锅）**：①LLM 残留 target_plans 旧键映射 ②soft_kill 单条→soft_kills 归一 ③tactic id 校验回填（strip/去重/≤3 截断 → 无效 id 按 title 精确匹配 → 仍无效剔除 + WARN）——**列入处置目标（非 monitor_only 且 skip_reason 为空）0 有效战术才整包返 None 走 error 帧**（宁重试不产出无战术关联的指令；算子底稿把 monitor_only/我方平台 skip 目标一并下发，这些目标无处置行动 tactic_ids 允许空——对它们整包拒绝是误伤，前端 CoaDialog `needsTactics` 同口径）④tactics 展示串回填 `"+".join(标题)` ⑤action_id 缺省补 A{idx+1} ⑥layer_name 回填 ⑦剥离 LLM 违规输出的全局键。解析/归一失败 → `raise CoaAgentError` → service 现有 except 分支自动 error 帧（无 md 保底）。
- **LLM 重调工具死循环坑（recursion_limit=16 + prompt 铁律）**：底稿含大量 skipped/monitor 目标时 LLM 易把「正常业务语义」误判为工具失败而连调 generate_coa 耗尽递归（实测 recursion 8 下 GraphRecursionError→error 帧）——prompt 已加「只调用一次且拿到底稿直接产出 JSON / monitor_only/skip_reason 是业务语义非工具失败」铁律 + `_agent_config` recursion_limit 16（model+tool 每轮 2 步 × 8 轮余量；实测 8 会误伤正常流程）。
- **下发任务语义（本期定稿）**：admin 方案模态框「下发任务」按钮 = **前端定稿保存**——dirty 时先 PUT override（复用 `PUT /api/v1/agent/situation/{sid}/coa` targets-only 整包回写）→ 成功提示「结构化处置指令已下发」+ 按钮短暂本地态；**无人协同平台任务接口本期不实现**（无后端 dispatch 端点、无 coa_dispatch 帧、无新列迁移），接口落地时只需在 PUT 成功后追加真下发调用。
- **并发去重**：service 模块级 in-flight set + asyncio.Lock 双检——同一态势生成中时后续请求直返「生成中」文案（防值班员连点双算子双 LLM）。
- **租户恒系统租户（写入方决定）**：态势卡由后台研判链产出（无用户请求上下文），`app/situation/repository.py` 三函数读写一律固定 `tracks_system_tenant_id`，**不取调用方 contextvar**——曾按「写入 contextvar 回退 / 查询值班员租户」设计，值班员企业 ≠ 系统租户时查询恒空（实测踩坑：admin 在企业 2、卡落企业 1 → P0 刚推就报「不存在或已过期」）。`generate_and_dispatch` 无租户参数。
- **回填关联 = 后写赢**：`update_coa(sid, structured)` 按 situation_id UPDATE 同行 `coa_structured_json`/`coa_generated_at`（coa_md 列停用不写）；不存在返回 False 仅 WARN。
- **envelope 归一化（`api/v1/simulation.py` 推送端点）**：coa_agent 经 c2 客户端 POST `/api/v1/c2/coa-result`——请求模型透传后 `type='coa_result'` 展平入 state（coa_by_sid 保 50）；态势卡 POST `/card` 包装成 `{type:'card',data:…}`；admin 轮询 `/api/v1/c2/state` 取帧，收方案帧自动弹模态框。**推送零重试**：append_frame 非幂等（重复帧重复入 events 环），宁丢一帧（态势卡下一拍 30s 自然重推，方案真相源是 MySQL 回填）。
- **tools.py 断环**：route_to_coa 函数体内延迟 import service（tools→service→agent→tools 三角环，顶层 import 必爆 partially initialized）。
- 落库失败不阻断推卡（assembly WARN 即过）；方案链失败不抛（error 帧 + ⚠️ 文案，Redis 故障不掩盖业务失败）。
- 测试：`test_coa_agent.py`（no_db_reset，FakeAgent 范式——**ainvoke 必须返回 AIMessage 实例而非裸 dict**（生产 `_last_ai_text` 访问 `.content`）；推送断言 patch `c2.push_coa_result` 捕获 envelope 五态帧断言 + envelope 无 md 键 + 输出 targets-only；归一管线七测（title/tactics 文本回填、0 战术整包拒、soft_kill 归一、全局键剥离、action_id/layer_name 回填）；generate_coa 回灌链 mock 需 fake af_assess_situation + fake plan 五参签名）；operator 侧 `test_operators.py`（2026-11 规范 v2 全量重写：文档 2.3/7.2 示例 fixture、错误码矩阵、分层精度、链式回灌一致性、plan 层数预算/打击力修正/监视进 timeline）。

## 任务终结闭环（task-complete → report_agent 简报 → expert_review 评审）

处置任务执行完毕后的「阶段五/六」：admin 仿真页 footer「任务终结」按钮 → `GET /api/v1/agent/situation/task-complete`（免鉴权，认证预留；卡片 404 / 无 coa_structured_json 400 快速失败，`create_task` fire-and-forget 恒返 `{dispatched}`，任务集 `_REPORT_TASKS` 防 GC）→ `report_agent` service `generate_and_dispatch(sid)` **永不抛**：`c2.fetch_task_log`（GET `/api/v1/c2/task-log` 免鉴权纯函数模拟日志）+ `get_coa_record` 读 MySQL（注入源 `coa_override_json` **指挥员修改版优先** ?? `coa_structured_json`）→ 日志+方案经 `coa_agent/render.format_structured_plan` 序列化（确定性纯文本：逐目标块 战术/策略/软杀伤/拦截梯次/行动行）注入 HumanMessage【处置指令】段 → 产简报 md → `update_report` 同行回填 → `c2.push_report_result`（POST `/api/v1/c2/report-result` 免鉴权帧入 state，`report_by_sid` 保 50）→ admin 轮询捕获 report_result 帧自动弹 ReportDialog → 专家逐目标合理性评审（方案数据取 `coaBySid` 内存，miss 时 `GET /api/v1/agent/situation/{sid}/coa` 兜底回读，展示 override ?? structured 实际下发版）→ `POST /api/v1/agent/situation/report-review`（免鉴权，认证预留）落 `expert_review` JSON 列（score 方案合理性总分 + target_reviews 逐目标 `{tid, verdict: reasonable|unreasonable, tactic_suggestion_ids ≤3 须在战术库, tactic_note, equipment_note}`（不合理必须至少一条意见）+ comment + reviewer_tenant_id/reviewer_user_id 审计字段——免鉴权期提交者两字段置 null，认证启用后回填；**旧 annotations 自由文本已删除，extra=forbid 拒脏键**）。

- **report_agent 是一次性任务智能体**（与 coa_agent 关键差异，勿照搬常驻范式）：无 checkpointer（thread_id="report-once" 仅占位）、无工具（tools=[] 仍带 4 中间件）、无记忆滑窗；输出纯 md 五节简报（任务概况/处置方案回顾/执行过程纪实/处置成效评估/经验与改进建议），prompt 铁律数字取自材料禁编造、partial 不美化、**方案回顾节逐目标原文复述「战术：」行的战术名称**——coa_agent 的 policy_note 常引用其他战术作建议，无此铁律时 LLM 会用建议战术顶替实际下发战术（e2e 实测踩坑）。超时 `report_agent_timeout_sec=120`（后台异步任务可比交互链宽）；模型禁 thinking（`get_llm_no_thinking()`，token_plan 下提速缓解超时压力）。
- **失败统一走 error 帧**：LLM 失败/日志拉取失败/无卡片/无方案 → 推 `report_result` 帧 `{error}`（md/error 恰一，`ReportResultPush` model_validator 锁定）——指挥端模态框显示错误文案可重试；report_md 不落库。`update_report` 失败仅 WARN（简报已生成，推送不阻塞）；推送 `_post_once` 零重试永不抛。
- **in-flight 去重是静默跳过**（与 coa 返「生成中」文案不同）：调用方是 fire-and-forget，重复终结请求二次静默 return，不产双帧。
- **`task_log.py` 确定性模拟**：`random.Random(f"tasklog:{sid}:{generated_at}")` 种子——同 sid 同卡两次 GET 恒一致（测试依赖）；顶层 11 键（task/outcome/execution_timeline/target_behavior/comms_log/sensor_events/resource_consumption/alerts/kpis/deviations/weather），主要处置对象 = threat_index 最高目标。卡片来源优先内存 `latest_card`，miss 回源 MySQL。
- **`report-review` 两层校验**：pydantic 层（score 1~5 / verdict 枚举 / 建议战术在库——校验器内查 `get_tactics()` 纯内存常量零 IO 合规 / 不合理须意见 / tid 去重 / extra=forbid）+ 端点层（卡片 404、评审 tid ⊆ 实际方案 targets（override 优先）未知 422 带明细、无方案 400）；**写库失败 500 不静默**（评审不可丢，与 service 层永不抛区分）。`GET coa` 回读四键直传（get_coa_record 已是解析 dict，JSON 列 SQLAlchemy 自动反序列化）。
- **repository 四新列租户恒系统租户**（镜像 coa 铁律）：`update_report`/`update_expert_review` 固定 `tracks_system_tenant_id`；`save_card` upsert 顶替时四列一并置 NULL（槽位复用不带旧简报）。列迁移 `app.migrations.add_report_columns_to_situation_cards`。
- 测试：`test_report_agent.py`（no_db_reset，八态：五 error 帧/success 帧四字段摘要/push 失败不抛/in-flight 去重/**override 优先注入** + render 序列化断言）+ `test_simulation.py` 增补（task-log 确定性/未知 sid null/report-result 帧/保 50/task-complete 404/400/dispatch/report-review 契约 422 五态+未知 tid 422+无方案 400+查询 500+成功逐目标落库/GET coa 404/四键/None 字段/500）；conftest `_isolate_c2` 补 `push_report_result` 打桩（生产者模块属性访问铁律同前）。

## 多租户 contextvar 约定（按企业隔离）

defense 业务已下线（v3，旧 defense_* 表仍在库中但代码零引用），contextvar 租户机制仍是 chat history / MinerU / graph_rag 等的公共底座：

- **contextvar 传递**：HTTP 入口 `with_tenant_context` 设 contextvar → 同 task 内自动透传到 repository；缺失抛 `TenantContextMissingError`（**@tool 必须 re-raise 不吞**，ToolErrorMiddleware 白名单保穿透走 500）。
- **跨租户 = NotFound**：repository where 加 `enterprise_id`，跨租户返 NotFound 不抛 403（防存在性泄露，chat history / MinerU 同此约定）。
- 权限 scope 现 25 项（见 `app/auth/permissions.py`；defense:read / defense:assess 已删，zone/target/device/assessment 四个 :read 仅为存量角色数据兼容保留，无代码消费方）。

## 时区统一约定（v3.0）

所有 DateTime 列与应用层时间统一**北京墙上时间（UTC+8）**，三层一致性：

1. **DB 连接层**：`connect_args={"init_command": "SET time_zone = '+08:00'"}`，`NOW()` 全返北京墙上时间。
2. **应用层**：`app/core/time.py::now_bj_naive()`；历史调用点以 `from app.core.time import now_bj_naive as _utcnow_naive` alias 导入（30+ 处不改），**不要 rename 拆 alias**。
3. **DB 列存 naive 北京墙上时间**（不是 UTC）；naive 比较两侧必须都 naive，混 aware 会 TypeError。

- **@tool 返回层铁律**：markdown 里的时间必须经 `fmt_beijing(dt)`（`app/agent/tool/_shared/dt_format.py`，None 安全），**禁止直接 `.isoformat()`**（输出 naive ISO，LLM 误按 UTC 解析再 +8h 双重偏移）。
- pydantic datetime 字段统一 `BjDatetime`（PlainSerializer → `'2026-08-03T14:00:00+08:00'`，见 `app/auth/schemas.py`）。
- 启动校验 `verify_mysql_timezone`（dev WARN / prod 拒启动）只校验**连接级时区**不校验数据语义——存量 UTC 数据需自行确认偏移（原 `migrate_utc_to_beijing` 脚本已随 defense 业务下线移除）。
- 测试涉及 logging 用**行为断言**（是否抛异常/调用次数）——`app.core.logging` 绑定 stdout 引用，caplog/capsys 拿不到日志文本。

## 用户偏好学习（main agent 装配的三件套）

`PreferenceInjectionMiddleware` 每次 model call 注入 per-user 偏好 md（`{user_prefs_root}/enterprise-{eid}/user-{uid}/preferences.md`，幂等整体替换 + TTL 缓存）；`PreferenceSummarizationMiddleware` 水位机制——每满 N 条 user 消息后台 LLM 总结覆写 md + checkpoint 裁剪（保留最近 K 条，AI-Tool 配对完整）。REST：GET/PUT `/v1/user-preferences`（手动编辑与后台总结「后写赢」，手动优先；空串=清空；超限 413）。**与 auth 的 `/v1/auth/me/preferences`（UI 主题，`auth_users.preferences` JSON 列 + `ThemeConfig` schema，与前端 `theme/schema.ts` 镜像）是两个独立体系**。

**后台化加固（勿回退）**：① `abefore_model` 触发路径零 IO await（绝不给 model call 加延迟）；② 后台 LLM 必须传 `config={"callbacks": []}`——否则 `ensure_config` 从 contextvar 继承主 run 的 SSE handler，**总结 token 会流进前端 SSE**；③ `store.asave` 写穿缓存（注入热路径零磁盘读）；④ Semaphore 限全局总结并发。铁律：偏好任何失败只 WARN 降级，绝不阻塞聊天主链路。

## 环境与密钥

- 配置集中在根目录 `.env`（python-dotenv；**不写 `export` 前缀、不给值加引号**）；`app/main.py` 启动早期 `load_dotenv`，各模块直接 `os.getenv`，**不要重复 load**。
- LangSmith tracing 走 `LANGSMITH_*`（默认 false）。`.env` 无 MinerU 段（靠默认值），首次部署需显式写 `MINERU_BASE_URL`。
- 运行时本地数据全在 `app/data/`（见目录速查）。

## 踩过的坑（关键代码约定）

- **按业务模块组织**：每模块自带 schemas/service/models（参考 `app/auth/`、`app/chat/`、`app/agent/rag/*/`）。**禁止**全局 `app/schemas/` / `app/services/`；路由薄包装放 `app/api/v1/`。
- **配置单一真相源**：全部运行配置只在 `app/core/config.py::Settings`（pydantic-settings，env 同名大写覆盖）。**子模块禁止建 config.py re-export 层**（历史上 document_rag / contextual_rag / mineru_rag 三处已删，graph_rag 起未再建）——一份配置两个名字，改 env 不生效。子包直接 `from app.core.config import settings` 用 `settings.xxx`。纯代码常量（算法阈值 / DDL / prompt / 检索模式标记 / schema 版本号）按性质归业务文件（各包 `schemas.py`、`prompts.py`），**不进 Settings 也不建 config.py**。
- **`state_redis_client` 绝对不要加 `decode_responses=True`**：LangGraph checkpointer 需要 bytes，加了反序列化失败。
- **MCP 子进程必须在 agent 整个生命周期内存活**：`tools_context()` 包住 yield，不要绑到单请求。
- **SSE 三响应头必带**：`Cache-Control: no-cache` / `X-Accel-Buffering: no` / `Connection: keep-alive`，否则反代缓冲流式失效。LLM 异常（`openai.APIError`）时已发 200 无法改状态码——用 SSE error chunk（`[stream error] ...`）+ 正常 stop + `[DONE]` 收尾，不让异常冒泡致 RST。
- **thinking 流式协议**（`delta.thinking` 同帧双发 content+thinking）：非空=增量（8192 硬截断）/ `null`=搬家信号（tool_calls 空的 `on_chat_model_end` 推，守卫 `thinking_sent>0`）/ `""`=清零（tool_status 帧附带）。中间轮 clear → 持久化只含最终轮；thinking 不持久化。规格测试 `test_chat_thinking_stream.py` 锁定。
- **ui_action 带外帧协议**：`ui_*` 工具只返「✅/⚠️」文案；`on_tool_end` 输出不以 `⚠️` 开头 → 追加 `delta={"content":"","ui_action":{action,view?}}`；action 枚举与工具名去 `ui_` 前缀恒等；帧不进持久化。规格测试 `test_chat_ui_action_stream.py` + `test_frontend_ui_tools.py` 锁定。
- **astream_events v2→v3**：`V3StreamSanitizerMixin`（`app/agent/llm/stream_compat.py`）修 v3 typed projections 空串 chunk 死循环；v3 下 `run.messages` 只含主 agent、工具三帧共享 run_id，SSE 对外契约不变。改事件循环/SSE 帧必须跑 `test_chat_stream_v3.py`。
- **多模态 content**：`ChatMessage.content` 可为 `list[dict]`（image_url part）；下游先 `chat_service.content_to_text` 归一化（user 多模态时透传给 vision LLM）。DeepSeek 不支持 image_url，多模态必须 dashscope。
- **限流装饰器**：slowapi `@limiter.limit` 要求 endpoint 首参 `request: Request`；装饰器顺序路由在外、限流在内。
- **AsyncMilvusClient 双检锁用 `asyncio.Lock`**（不是 threading.Lock），模块加载时构造即可。
- **Pydantic v2 `RequestValidationError.errors()` 的 `ctx.error` 保留原始异常对象**，`json.dumps` 序列化失败会二次抛 TypeError——`app/core/errors.py::_sanitize_validation_errors()` 已处理，新增字段校验器确认该路径生效。
- **`user_blocklist` 秒级时间戳**：同秒内 `iat < revoke_ts` 不成立，改密/封禁测试需 `await asyncio.sleep(1.1)` 隔开。
- **chat_completions 测试 mock**：`app.dependency_overrides[get_current_user] = lambda: AuthContext(...)` 绕过强制鉴权（参考 `test_chat_completions.py::_install_mocks`）。
- **@tool pydantic 校验是 LLM 误传第一道防线**：schema 已声明类型，LLM 传错类型在进函数体前被拦——函数内 `try/except (ValueError, TypeError)` 只防 clamp 边界值。

## 常见运维任务

### 清空 auth 业务表（dev 重置）

12 张 auth 表有 FK 依赖，**必须同连接关 `FOREIGN_KEY_CHECKS` 一起 TRUNCATE**（GUI 工具逐表删会报 1451，且每个 SQL 标签可能开独立连接导致 SET 失效）：

```sql
SET FOREIGN_KEY_CHECKS = 0;
TRUNCATE auth_audit_logs; TRUNCATE auth_invitations; TRUNCATE auth_email_verification_tokens;
TRUNCATE auth_password_reset_tokens; TRUNCATE auth_refresh_tokens; TRUNCATE auth_user_roles;
TRUNCATE auth_role_permissions; TRUNCATE auth_enterprise_members; TRUNCATE auth_roles;
TRUNCATE auth_permissions; TRUNCATE auth_users; TRUNCATE auth_enterprises;
SET FOREIGN_KEY_CHECKS = 1;
```

- Windows 下 mysql CLI 可能不可用：用项目自带 aiomysql 在单 `engine.begin()` 事务内执行上述语句。
- **Redis 也要清**（否则旧 access_token 仍有效）：`auth:blk:*` / `auth:user_revoke:*` / `mineru:task:*` / `mineru:dedup:*`，用 `scan_iter` 不用 `keys`。
- 清完重新 bootstrap/register 企业（`/v1/auth/bootstrap` 仅首次部署，日常用 `register`）。

### 铁律：e2e 测试完成后必删测试账号

凡测试流程中经 bootstrap/register 创建的账号与企业（如 e2e 账号 e2e_ops/E2E测试企业），**验证一完成立即按上节流程清空 auth 表 + 核对 Redis 无残留**，不得留到下次——防测试账号累积、误连生产语义。临时清理脚本跑完即删。

## 健康检查 / 部署

`/health`（liveness）与 `/ready`（readiness，仅校验 `app.state.agent`）。**`/ready` 故意不 ping Redis/Milvus**：共享依赖 down 时全部 pod 同时 not-ready 会雪崩，外部故障让具体请求自己报错。

生产（k8s）：**单 pod 单 uvicorn worker**（多 worker 复制 MCP 子进程内存），横向扩 replicas；`terminationGracePeriodSeconds ≥ 60s`；日志改 stdout；多 pod 限流必须设 `RATE_LIMIT_REDIS_URI` 共享 backend。
