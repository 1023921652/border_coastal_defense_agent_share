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
uv run python -m app.migrations.drop_priority_from_situation_cards --apply                     # situation_cards 删 priority 列/CHECK/索引（V1.0 残留清列；停机窗口执行：停服→迁移→起新代码）
uv run python -m app.migrations.add_task_id_to_situation_cards --apply                          # situation_cards 加 task_id 列+索引，兜底补 report 两列（6.4 修订：任务链归一卡上，agent_tasks 表退役）
uv run python -m app.migrations.drop_agent_tasks --apply                                          # agent_tasks 表物理删除（6.4 退役收尾；幂等，表不存在直接 skip）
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

**已知 pre-existing 失败 4 项**（基线即败，非新代码引起，CI 全量前先确认）：`test_chat_completions.py::test_items_route_still_works` / `test_stream_returns_sse_with_done_marker` / `test_openwebui_task_stream_bypasses_agent`（mock chunk 字符串拼接 bug）/ `test_voice_session.py::TestBargeIn::test_barge_in_counts_latin_letters`（时序敏感 flaky）。

## 外部服务依赖

- **MySQL**：RBAC + chat history + mineru 元信息 + notifications + token_usages（库中可能残留旧 `defense_*` 表，代码零引用不迁移不 drop）。连接层强制 `SET time_zone='+08:00'`（见「时区统一约定」）。
- **Redis**（`localhost:6379/db=0`）：LangGraph checkpointer（连不上降级无状态 agent）+ slowapi 多 pod 限流 + 语音会话互斥 + mineru 任务状态机。
- **Milvus**（`http://localhost:19530`）：**版本约定（2026-09 版本对齐事故固化）：server ≥2.5.7（当前 milvusdb/milvus:v2.5.27，禁升 v3 / 禁降 2.4），pymilvus 锁 `>=2.5.7,<2.6`**——chapter schema 依赖 2.5.7+ 的服务端 BM25 Function / `multi_analyzer_params` / SPARSE_INVERTED_INDEX 等特性。不可达时 `/v1/rag/*` 返 503，不拖垮 agent。两个方法面约定：① search/query 前必须 `ensure_loaded`（`app/agent/rag/milvus_lifecycle.py`，server 重启/换版后 load 易失）；② **AsyncMilvusClient 只做数据面**（insert/search/delete/upsert），控制面（has_collection / describe / get_load_state / flush / query_iterator）一律 sync `MilvusClient` 单例 + `asyncio.to_thread`。

- **NebulaGraph**（`192.168.139.45:9669`，root/nebula，nebula3-python）：战术知识图谱（graph_rag）。连接池懒加载（不挂 lifespan，不可达时 `/v1/graph/*` 返 503 不拖垮启动）；session 非线程安全，每次执行借还（try/finally release）。**遍历一律 GO 不用 MATCH**（MATCH 依赖 SUBMIT JOB STATS 时效，插入后不自动更新会空结果）；**LOOKUP WHERE 不支持 int 等值**（SemanticError），enterprise_id 过滤 YIELD 回 Python 侧做；DDL 每条需 ~2s 心跳间隔（schema.py `_apply_ddl` 内置）；string 索引必须带长度（`disguise_id(64)`）。nebula3-python 3.8.x：配置类是 `Config`（不是 `Configs`）；`row_values()` 返回 ValueWrapper，Node 须 `is_vertex()/as_node()` 拆包。配置见 config.py graph_rag 段。

**LLM provider** 由 `LLM_PROVIDER` env 切换（`app/agent/llm/__init__.py::_REGISTRY`，未知值回退 deepseek）：`dashscope`（Qwen 多模态，支持 image_url）/ `deepseek`（纯文本官方 API，缺 `DEEPSEEK_API_KEY` 启动期抛中文 RuntimeError）/ `bigmodel`（智谱 OpenAI 兼容 coding 端点 glm-5.3-flash，缺 `BIGMODEL_API_KEY` 启动期抛中文 RuntimeError；纯文本）/ `token_plan`（自建 OpenAI 兼容网关，缺 `TOKEN_PLAN_API_KEY` 启动期抛中文 RuntimeError）。纯文本 provider（deepseek/bigmodel）收图片输入在 `chat/service.py::_map_messages` 快速失败 400 中文提示。新 provider：建 `xxx.py` 暴露 `xxx_llm` 单例 + `_REGISTRY` 加一行懒加载 lambda。Embedding 固定 DashScope `text-embedding-v4`（2048 维）。**模型变体默认约定**：业务 LLM 调用点（全部子代理/RAG 工具/偏好总结/task 直连/voice 直连）一律 `get_llm_no_thinking()`——表驱动 `_NO_THINKING_BINDS`（provider → 后台实例 + bind extra_body），bind 基座是各 provider 后台非流式独立实例（tags=["other_agent"] 连接层+SSE 事件层双隔离）：token_plan bind `enable_thinking=False` 实测 13.7s→1.5s；deepseek bind `thinking={"type":"disabled"}`（api.deepseek.com 实测可用）；**bigmodel coding 端点无法禁思考**（thinking 参数 200 接受但忽略，恒出 ~180 reasoning token）——按「不能禁则最低强度」bind `enabled+low`（当前无效但无害，端点日后支持即自动生效）；bind 失败仅 WARN 回退基础单例，bind 产生新 Runnable 不改基础单例；dashscope 无此语义直返基础单例；仅面向用户思考展示的主控 agent 用 `get_llm()`（thinking 流式协议，`test_chat_thinking_stream.py` 锁定）。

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
3. 分组 import 工具，**任一组失败 → 该组降级为 `[]` 不阻塞 agent**：rag_tools(3) / mineru_tools(3) / common_tools(ALL_COMMON_TOOLS=4：time+weather3) / frontend_tools(5) / subagent_tools（supervisor=4 个 `route_to_*`：rag_search / weather / maritime_consult / coa，maritime 与 coa_agent 各自独立 try 不拖垮前者）+ operator_tools（op_intent/op_threat 手工单目标研判，按名单 import——旧 op_situation_synthesis 已删除）+ situation_tools（route_to_situation_agent 全局综合态势研判，situation_agent 包「算子+LLM」，独立 try；flat=1）
4. `tools_context()`（`app/agent/mcp/client.py`）以 stdio 启动 `python -m app.agent.mcp.main` 子进程，yield 期间存活（**临时裁剪态**：lifespan 内原 import 已注释，函数内 noop 空上下文管理器同名顶替——子进程不启动、mcp_tools 恒 []，恢复见 `[临时裁剪]` 标记）
5. 按模式装配：**supervisor（默认）** main_tools = time + 5 ui_* + 4 route_to_* + op_coa + mcp（=11+len(mcp)，rag/mineru/common 下沉 inner agent）；**flat**（`.env` 设 `AGENT_ROUTING_MODE=flat` 灰度回退）全量挂主 agent（**临时裁剪态**：ui_*/route_to_weather/route_to_maritime_consult/mcp 变量级清空——裁剪 import 处而非引用处，supervisor/flat/降级三分支自动生效，实际 supervisor 工具面 = time + route_to_rag_search + route_to_coa + route_to_situation_agent + op_intent + op_threat（op_coa 从未挂载，prompt 引用已删）；见「Agent 工具层与子代理约定」段裁剪说明）
6. `set_agent` → `create_agent` + 七层中间件（见下）→ `app.state.agent`（构建失败 → None → HTTP 503）
7. MinerU 元信息对账（回放 Redis `mineru:meta_pending`）+ **8 个后台任务**：chat 资产孤儿 GC(1h) / persist retry(60s) / chat TTL GC(6h) / notif 双阶段 GC(5min+30min) / mineru 文档一致性 GC(6h) / token 用量 flush / **tracks subscriber（增量航迹消费，纯入队）+ maritime timer（研判定时器，见「航迹研判链」）**
8. 关闭顺序：cancel 后台任务（**tracks subscriber/timer 最前**——先停增量消费与研判节拍，防关闭期还在触发主控 LLM）→ token shutdown flush → **voice_shutdown（须在 redis 前）** → redis pool → mysql engine → mineru/qweather/operator/c2（`app.c2.client.close_c2_client`）httpx client

三层降级链（改启动顺序必须保留）：MCP 失败 → 无 MCP 的 agent；工具组 import 失败 → 该组 `[]`；agent 构建失败 → 503；Redis 异常 → 无状态 agent。

### 目录速查

| 路径 | 职责 |
|---|---|
| `app/api/v1/` | HTTP 路由（薄包装）：chat（OpenAI 兼容 + `/v1/models`）/ auth / weather / notifications / voice / user_preferences / mineru_rag（33 端点）/ tracks（航迹发布 `POST /api/v1/agent/tracks`）/ situation（`POST /api/v1/agent/coa-request` 处置方案生成 HTTP 入口——admin 仿真页「生成方案」按钮（6.2 异构 targets：str=单目标/list=目标组 + suggestions）/ `POST /api/v1/agent/coa-post` 方案任务下发（6.4 修订两步：预校验卡行 + 落卡行 task_id+coa_override_json，**不回环推帧**——大屏刷新由 admin 本地写帧承担；同 taskId 重推幂等） / `GET /api/v1/agent/task-complete?taskId=` 任务终结通知（见「任务终结闭环」）/ `POST /api/v1/agent/situation/report-review` 专家方案合理性评审回传 / `GET /api/v1/agent/situation/{sid}/coa` 方案与评审回读（四键直传 structured/override/expert_review）——**免鉴权**（接口文档 V1.0 认证预留；旧 `POST /agent/task` 与 `PUT coa` 已退役删除））/ simulation（指控平台仿真 HTTP：`GET /api/v1/c2/state` 单响应合并快照+events 增量 / `POST script/start|stop`（以上 CurrentUser 鉴权）；**指控平台系统接口免鉴权**（部署层网络隔离）：`POST /api/v1/c2/situation` 态势卡推送 / `POST /api/v1/c2/coa-result` 方案结果推送（三键 targetPlans\|error 恰一，同帧重推幂等短路）/ `POST /api/v1/c2/report-result` 简报结果推送（md\|error 恰一）/ `GET /api/v1/c2/target-history?uuid=&lastMinutes=` 目标历史航迹（窗口 TTL 内存量）/ `GET scenario|knowledge` 想定/知识库分发——服务端是可抛弃模拟件，agent 侧客户端在 `app/c2/client.py`）；`rag` / `contextual_rag` 已注释按需放开。**信封铁律**：`/api/v1/c2|agent` 全部端点统一响应信封 `{code,message,data}`（失败仍真实 4xx/5xx + code 非 0）——由 `EnvelopeMiddleware`（`app/api/envelope.py`，`main.py` 挂载；**不能用 router route_class，include_router 不传播会静默失效**）按前缀自动包装，新端点挂这两前缀即自动入列；5 位码表与路径映射见 `backend/docs/api-envelope.md`；错误信封分支在 `app/core/errors.py`（优先级：信封前缀 → OpenAI /v1 → FastAPI 默认） |
| `app/chat/` | OpenAI 兼容 schemas + 流式/非流式分流（`service.py`）+ `presets.py`（3 条预制问答，前端按钮直发）+ `tool_labels.py`（tool→中文状态文案，与前端 `toolLabels.ts` 镜像）+ `history/`（Chat History v2） |
| `app/auth/` | RBAC：12 表 ORM / Argon2 + JWT 签发校验 + refresh 旋转 / jti 黑名单 + 用户级 logout_at 黑名单 / PERMISSION_TEMPLATES。`/v1/auth/bootstrap` 仅首次部署用（register+建企业+owner 一条龙），≠ 日常 `register`。`/v1/auth/enterprises/register` 自助注册企业（**无 JWT**——两步登录第一步已验证的 identifier+password 即身份证明，creator 自动成 owner；打通「无企业用户拿不到 token」死锁，供 admin 平台用） |
| `app/agent/main.py` | 主 agent 工厂：路由型 SYSTEM_PROMPT（E 文档检索 / G 天气 / H 前端 UI / J 处置方案生成 / 兜底自处理零工具；defense 意图段已删，E/G/H/J 编号保留防引用漂移）+ SCHEDULED_AGENT_SYSTEM_PROMPT（调度变体专用）+ 双 thread 常量（SUPERVISOR_CONSULT/TIMER_THREAD_ID）+ set_main_agent/get_main_agent 注入链（研判回写用主 graph 本尊） |
| `app/agent/llm/` | provider 注册表 + `stream_compat.py`（astream_events v3 兼容）+ `token_usage/`（用量统计子包） |
| `app/agent/middleware/` | 七层中间件（见「Agent 中间件」） |
| `app/agent/tool/` | 公共工具层：`_shared/`（exceptions / weather / dt_format / operators——operator 服务 httpx 客户端）+ time + weather3（latlon）+ `frontend/`（5 ui_*）+ `operators.py`（3 算子 @tool：op_intent/op_threat/op_coa——旧 op_situation_synthesis 已删除）+ `maritime.py`（海防最新态势快照工具，maritime_consult_agent 内挂）。分组常量在 `__init__.py`：`ALL_COMMON_TOOLS(4)` / `RAG_SEARCH_TOOLS(3)` / `WEATHER_TOOLS(3)` / `FRONTEND_TOOLS(5)` / `MARITIME_TOOLS(2)` |
| `app/c2/` | **永久资产**（不随 `app/simulation` 删除）：`client.py` httpx 客户端（`push_situation`/`push_coa_result`/`push_report_result` 零重试永不抛 + `aget_target_history(uuid,lastMinutes)` 目标历史航迹（None=失败/未知）+ `aget_scenario` 进程级缓存 / `aget_knowledge` **实时拉取无缓存**，失败回退 `app.c2.knowledge` 本地兜底——接口 URL 走 `/api/v1/c2/*` 统一信封，`_unwrap_envelope` 校验 `code==200` 解包 `data`，异常由现有 except 兜底回退本地真相源；`get_c2_client` 双检锁 + `close_c2_client` 幂等）+ `knowledge.py` 防御想定/知识库本地兜底数据 + pydantic 契约 + 文件覆盖 fail-fast + getter deepcopy + 版本常量（**战术库 T01~T12 已随 V1.0 契约退役**——coa 直推算子方案原文，无 LLM 润色链）；真实指控对接只改 `c2_base_url`，真实指控故障时 `knowledge` 作降级源 |
| `app/agent/subagent/` | 2 个 LLM 型子代理（rag_search / weather，6 文件同构：`agent/service/tools/prompts/exceptions/__init__`）+ 1 个编排图子代理 `maritime/`（`agent.py`=海防智能体**双实例**（分析实例供 analyze_node 节点，LLM agent + 独立 checkpoint thread=maritime-auto，与其他子代理 agent.py 范式对齐）+ `graph.py`=海防研判 StateGraph（Send 并行算子直链，每轮必推 + 逐目标威胁上跳自动推方案 `_maybe_auto_coa`）+ `classify.py`=TargetSnapshot 矩阵元素（**P0/P1/P2 定级已随 V1.0 契约退役**——全局等级由算子 globalThreatLevel 确定性承载），见「航迹研判链」）+ `coa_agent/`（处置方案生成服务，**快速路径 + 方案生成智能体完整链双路径**：`service.py` 分组逐组调 generate_defense_plan 拼接 tasks（**算子严格四字段无 planText**，`_fill_plan_texts` LLM 单次总结回填+模板回退；suggestions 非空走 `agent.py` 完整链 LLM 产 tasks+label 纠偏，失败 WARN 回退快速路径）→逐 task planText 追加「值班员处置指令」段→push_coa_result 三键帧 + MySQL 回填；`agent.py::ainvoke_plan_texts` planText 一次性总结实例（无 checkpointer 防冲刷完整链记忆）；`render.py` 三键方案确定性序列化+模板回退；`tools.py` route_to_coa(targets, suggestion?) @tool；三入口：admin coa-request / 主控 route_to_coa / 威胁上跳自动，见「处置方案链路」）+ `report_agent/`（文书与报告生成智能体，**一次性任务**：无 checkpointer/无工具/无记忆滑窗，双版处置方案并列（初稿+指挥员定稿，`render.format_plan`）+ 关联态势卡全卡 + 两版目标航迹并集注入 HumanMessage 产任务简报 md，见「任务终结闭环」）+ `situation_agent/`（态势分析智能体：`agent.py` ainvoke_situation_agent（永不抛返 None，epilogue 收尾双回写+滑窗，可 epilogue=False 跳过——工具版防同会话重复注入；模块级单写者锁防 situation-auto thread 并发 fork）+ `tools.py` route_to_situation_agent 主控侧路由工具（综合算子+LLM 全局研判，参照 _direct_round 只读不推卡）+ prompts/schemas） |
| `app/agent/tracks/` | 增量航迹接入链：`schemas.py`（UpstreamEventStream/UpstreamTargetIncrement——接口文档 V1.0 6.1 契约 `{batchTimestamp:int秒, targets:[{t:int秒, uuid, type:uav|boat, iff默认unknown, rcs默认1.0, longitude±180, latitude±90, altitude m默认0, speed m/s——经纬度/高度/速度顶层平铺（6.1.4），domain默认surface}]}`，extra=forbid（position 键 40001）、name/heading 已停报）+ `window.py`（TrackWindowRegistry 时间窗 TTL 300s——态势记忆）+ `subscriber.py`（Redis 订阅后台 task，纯入队）+ `activator.py`（主控激活定时器 + worker 锁 + busy-lock：激活调度变体经 run_maritime_round 工具跑研判轮，结论 md 经工具返回值入变体 thread 历史） |
| `app/agent/rag/` | RAG 全家桶：`document_rag/`（全 async）/ `contextual_rag/`（仍 sync）/ `mineru_rag/`（全 async，含 MySQL 三表 + Milvus 双集合）/ `parser/`（MinerU httpx + ZIP→chapters）/ `milvus_lifecycle.py` / `graph_rag/`（NebulaGraph 战术知识图谱，REST `/v1/graph/*`，不接 agent） |
| `app/agent/voice/` | 语音会话状态机 + DashScope ASR/TTS（见「语音实时对话」） |
| `app/agent/mcp/` | MCP 服务端（stdio）+ client `tools_context()` |
| `app/notifications/` | 通知：单表 + Redis pubsub SSE + 双阶段 GC + `ops_alert.py`（运维告警） |
| `app/situation/` | 态势卡片存储（`situation_cards` 表，V1.0 卡结构 camel/createTime 表格格式无 priority）：推卡落库（situation_id **1~9999 纯数字**循环取号）+ 方案回填关联（coa_structured_json 三键 {situationId,headline,targetPlans} / 指挥员 coa-post 下发落 coa_override_json（含 taskId 审计）同行后写赢；**coa_md 列已停用**——列保留免迁移不读写）+ 任务链列（task_id 指控携带 + report_md 简报后写赢，同行落卡；**agent_tasks 表已删除**——drop_agent_tasks 迁移，见「任务终结闭环」）+ 专家评审（expert_review JSON 同行后写赢） |
| `app/simulation/` | **指控平台仿真**（指控平台角色的独立重实现，**可抛弃模拟件**——真实指控系统按同契约 HTTP 对接后整个模块删除；admin「指控平台仿真」页的 HTTP 数据源）：`script.py` 1Hz 剧本纯函数（3 友方固定 T-01/02/03 + 未知目标数 `SIMULATION_UNKNOWN_TARGET_COUNT`（1~197，默认 2 = T-17/T-21 五目标零漂移，超出部分确定性生成 T-Uxx 压测目标供态势推送耗时梯度测试；经纬度换算 ORIGIN 121.62/31.2 + M_PER_DEG 投影；300 拍安全阀；`/script/start` 响应 target_count 透出确认 env 生效）+ `publisher.py` 剧本发布器（**必须走 redis publish 刷活跃闸，严禁直调 track_registry.append_batch**）+ `schemas.py` 三推送模型（SituationCardPush 六键钉必填：situationId 1~9999 纯数字/headline/createTime 表格格式/targets 非空/synthesis/degradedTargets / CoaResultPush 三键\|error 恰一+situationId pattern 1~9999+成功帧 headline/targetPlans 必填（state 幂等短路） / ReportResultPush taskId+md\|error 恰一+source 必填（error 帧服务端补 "generate"），extra=allow 容忍演进）+ `state.py` 进程内存单例（环形事件缓冲 500 + 航迹快照 + 单卡槽 latest_card + coa_by_sid/report_by_sid 各保 50，帧入列走 situation/coa-result/report-result 端点归一化）；**task_log.py/tactics 端点已随 V1.0 契约删除**；**state 不跨进程，依赖单 pod 单 worker 拓扑**。**想定/知识库真相源在 `app/c2/knowledge.py`（永久资产，不随本模块删除）** |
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

- **[临时裁剪 2026-12-28]** 主控工具面当前为裁剪态：ui_*(5) / mcp / route_to_weather / route_to_maritime_consult 已**仅注释不删除**地下了线（lifespan.py 四处 `[临时裁剪]` 标记 + `presets.py` Q3 注释 + `main.py` SYSTEM_PROMPT 对应描述删改——恢复时四处还原 + prompt git 回滚）。实际 supervisor 工具面 = time + route_to_rag_search + route_to_coa + **route_to_situation_agent**（全局综合态势研判：综合算子+态势智能体 AI 四段，无参、当前窗全量目标、只读不推卡，I-a 路由；**epilogue=False 跳过双回写**——工具结果已在 supervisor-consult 会话防重复注入，`test_situation_tool.py::test_success_returns_headline_and_analysis` kwargs 锁定）+ **op_intent + op_threat**（手工单目标实时研判，I-a 路由；op_threat **不预调意图算子**——算子可重入契约 intentResult 缺省时内部自算，`test_operators_tool.py::test_reentrant_no_intent_precall` 锁定防回退串行）；研判咨询不再有 consult 工具，但**结论历史引用能力保留**（后台回写链路未裁剪；I 段指引 2026-12-28 二次修订：最新/当前必先调工具，仅历史追问引用回写记录）；**op_coa 从未挂载**（SYSTEM_PROMPT 引用已删——处置建议以历史研判结论为据，成案方案走 route_to_coa）；**op_situation_synthesis 已删除**（旧三算子链 2N+1 次 HTTP，被 route_to_situation_agent 综合算子直连 1 次取代）。工具函数/常量本体全保留（测试不受影响）。
- 主 agent supervisor 模式 11 + len(mcp) 工具（time + 5 ui_* + 4 route_to_*（rag_search/weather/maritime_consult/coa）+ op_coa + mcp）（**上行为完整态描述，当前裁剪态见上条**）；兜底对话（身份/闲聊/开发中/已下线 defense 业务）由 SYSTEM_PROMPT 自处理零工具调用；SYSTEM_PROMPT **I 段**——**I-a 最新/当前类研判必先调工具**（单目标意图/威胁 `op_intent(target_id)` / `op_threat(target_id)`、全局综合 `route_to_situation_agent()`、多目标逐目标调），严禁拿历史节拍结论冒充最新，工具 ⚠️ 失败如实转告不用历史顶替；**I-b** 历史追问引用对话历史回写的研判结论（situation_agent 注入 supervisor-consult 的研判问答对），无该时段记录如实说明，consult 调用指引已随裁剪删除；**J 段**处置方案生成——值班员报目标 uuid 调 `route_to_coa(targets, suggestion?)`（uuid 见研判卡 targets 或历史研判结论记录；未给 uuid 反问不瞎猜；口头建议透传 suggestions）；最终回答**直接展示方案内容**——逐任务列目标/任务类型/装备与数量（工具返回 `plan_brief` 明细为准），禁「建议核对」式自评包装与空泛统计替代（J 段该条优先于工作准则 3 简短总结通则）。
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

## 航迹研判链（tracks → 直连研判循环 → 综合态势算子（内部自算意图/威胁）+ 态势智能体 AI 标题与文案 → 每轮推送 + 逐目标威胁上跳自动推方案）

**现行链路 = 直连研判循环（2026-12-23 用户裁定，压低整轮推送耗时）**：指控平台增量航迹持续入窗 → `activator.run_maritime_direct_loop`（lifespan 后台 task；闸①总开关 ②worker 锁 ③近端推送活跃闸`tracks_push_fresh_sec`默认 5s ④单轮异常 WARN 续跑）每轮直连 `_direct_round()`：**1 次综合态势算子 HTTP**（只传 `schemas + scenario`——不传 intents/threats，算子内部逐目标自算意图/威胁，纯函数毫秒级）→ `build_matrix_from_summaries`（窗口为真相源）→ **态势智能体 LLM**（`ainvoke_situation_agent(defer_epilogue=True)`，回写/滑窗后台化）→ **算子 globalThreatLevel 确定性承载全局威胁等级** + 态势智能体产 AI 标题（headline）与 AI 研判文案（synthesis_text） → **每轮必推卡**（推卡任务后台化 + `_PUSH_SERIAL_LOCK` 串行互斥）→ 威胁等级上跳自动推方案（后台任务化）。活跃推送期间**零等待连续轮**（节拍 = 上一轮关键路径耗时，无 10s 定时周期）；四段耗时日志行（`综合态势算子耗时` / `态势智能体响应耗时` / `态势卡推送耗时` / `直连研判轮完成…全程耗时`）供分段观测。**旧定时激活链暂缓但全保留**（`run_supervisor_timer` + 调度变体 + `run_maritime_round` 工具 + maritime StateGraph——lifespan 两行注释切换随时回退，见「直连循环」设计决策条）。

**upstream 数据契约（接口文档 V1.0 6.1）**：`POST /api/v1/agent/tracks` 收 `UpstreamEventStream`——`{batchTimestamp:int UTC秒, targets:[{t:int秒, uuid(1~64), type:uav|boat, iff:friendly|hostile|unknown(默认unknown), rcs(默认1.0), longitude±180, latitude±90, altitude m(默认0), speed m/s——四字段顶层平铺（6.1.4，position 嵌套旧稿已废、出现即 40001）, domain:air|surface(默认surface)}]}`（全 extra=forbid，批上限 200/413→信封 41301；name/heading/x/y 已停报——heading 由算子从航迹推）。**旧 anomaly_tags/flag 打标机制已废除（勿复活）**——全部几何判定（zone/CPA/TCPA/平行基线/机动识别）移入 operator 特征提取算子，backend 与模拟器只推原始数据；黑名单语义由 `iff=hostile` 承接。**operator 侧契约（算子接口规范 V1.0）**：type 两值（uav=air / boat=surface，域由 type 判定）/ 意图 8 类 / threatIndex(0-1) 四级 low/moderate/high/severe / 全 camelCase；坐标经纬度（度）——`operators.py::schema_from_points` 窗口点直传（单位换算职责已移交 operator 入口投影 `_project`：经纬度→内部 km 平面 equirectangular，backend 换算已删；仅 t 相对首点秒保留；<2 点跳过该目标）。

```
POST /api/v1/agent/tracks → Redis tracks:incremental
  → subscriber（lifespan 后台 task，纯入队：订阅循环 + 60s 看门狗 + 坏包丢弃）
    → TrackWindowRegistry（TTL 300s 态势记忆；含友方全量入窗——显示渠道照常出，
      研判入口统一过滤不参与研判，见下「友方目标入窗」条）
  → activator.run_maritime_direct_loop（lifespan 后台 task，现行链路，每轮四道闸：
      ①总开关 ②worker锁维护 ③近端推送活跃闸 ④单轮异常 WARN 续跑 + 空窗退避）
    → _direct_round()：
      track_registry.snapshot → research_targets_from_snap（空窗返 0 不打轮）→
      aget_scenario（进程级缓存）→
      af_assess_situation(schemas, scenario)（只传两参——算子内部逐目标自算
      意图/威胁（evaluate_threat_core→fuse_intent），一次 HTTP 替代旧链
      intent/threat 两层 Send fanout；OperatorError → 全降级继续本轮：
      build_matrix_from_summaries(targets, {}) 全 failed + fallback_synthesis，
      card 必推；非 OperatorError → 闸④ WARN 丢轮无卡）→
      build_matrix_from_summaries（窗口 targets 为真相源；summary 缺失目标产
      status=failed 降级快照，镜像 build_matrix 零值收敛）→
      ainvoke_situation_agent(matrix, synthesis, defer_epilogue=True)（LLM 关键
      路径大头；双回写+prune 经 _epilogue 后台任务移出关键路径）→
      create_task[推卡（_PUSH_SERIAL_LOCK 串行互斥：防并发 new_situation_id 取同号
      upsert 互踩、防乱序推卡——不阻塞主循环）+ maybe_auto_coa（graph 公开别名，
      降级目标 threatLevel=low 天然不触发）]
      （四算子是 operator :8005 确定性规则算子（纯函数毫秒级，
        POST /api/v1/operators/{assess_intent|evaluate_threat|assess_situation|generate_defense_plan}，
        统一错误体 {"error":{code,message,operator}}）——
        assess_intent E1~E6 六证据 BPA + Dempster 融合 + BetP（意图 8 类域）/
        evaluate_threat AHP 判断矩阵(CR<0.1) + 梯形隶属度模糊综合评判（threatIndex 0-1，
        四级 low/moderate/high/severe）/
        assess_situation 态势综合（主攻方向加权圆统计+一致性系数/告警四类模板）；
        第四个 generate_defense_plan 供 coa_agent 用（见「处置方案链路」）。
        想定/知识库真相源在 backend（agent 侧经 c2 客户端 GET 回环拉取，失败回退
        app/c2/knowledge.py 本地兜底；GET /api/v1/c2/scenario|knowledge
        免鉴权分发），算子知识三级加载（直传 > knowledgeDir > 内置库）；httpx 客户端在
        tool/_shared/operators.py；单目标降级 status=failed → 卡 targets[].status=failed
        + degradedTargets + 降级取值（threatIndex=0/intentLabel=意图待定/threatLevel=low））
      （卡片数据层 V1.0 3.1.5：situationId/createTime 表格格式/
        targets[uuid,iff,type,domain,status,typeLabel,intentLabel,threatIndex,threatLevel,
        intentConfidence,threatLevelLabel,position{latitude,longitude,speed,rcs}]/
        synthesis{算子原文+aiAssess}/degradedTargets，无 priority；position 取窗口
        最新增量点（targets_meta latest）非算子返回；可选解释面两键 intentBetp
        （意图 BetP 降序数组 [{intent,label,p}]，backend INTENT_LABELS 映射中文）/
        threatCriteria（AHP 四中文准则键 0-1 得分）——降级/无算子数据 None，
        arecent_target_history 八键透出，admin 透视页 W2 BetP 分布 / W3 准则雷达图消费）
  → 推卡任务：assemble_and_publish → c2 客户端 httpx POST /api/v1/c2/situation
    → 端点归一化入 state → admin 仿真页轮询 /api/v1/c2/state
  → maybe_auto_coa：逐目标与上轮比较威胁等级上跳（首轮 threatLevel∈{high,severe}）
    + 冷却窗外 → fire-and-forget 复用 coa 流程（见「处置方案链路」）
  → situation_agent 双回写（consult 记忆 + supervisor-consult 值班员对话，后台任务，
    见「结论透出语义」）
  旧定时激活链（暂缓保留）：run_supervisor_timer → 调度变体 LLM → run_maritime_round
    工具 → ainvoke_maritime()（maritime StateGraph：prepare → Send×N intent → join →
    Send×N threat → assemble → analyze_node）——结论 md 落 supervisor-timer thread 历史
主控侧单工具（值班员主动询问）：route_to_maritime_consult（问题转发海防智能体，
  凭 maritime-auto thread 跨轮研判记忆作答；涉实时态势时智能体自主调
  refresh_maritime_assessment 重跑三算子取最新快照）
```

**前端单卡槽语义**（admin `views/simulation/`）：中央同一时间只显示一张卡——最新卡替换 `activeCard`（P0/P1/P2 分档已删，threatLevel 四档 tag 渲染）；研判流水统一上限 30 条（priority 三档分流已删）。每轮新 situation_id，「生成方案」按钮状态随轮重置属预期（方案回看走顶部「显示处置方案」按钮，恒显最新）。

**不可从代码推导的设计决策**：

- **直连循环关键路径构成（`activator.py::_direct_round`，用户裁定压耗时）**：关键路径只剩「1 次综合态势算子 HTTP（内部自算意图/威胁，纯函数毫秒级）+ 态势智能体 LLM（~1.5-2.5s 不可消除大头）」；推卡（取号+落库+c2 POST）、auto-coa、双回写、prune 全部 create_task 后台化（`_DIRECT_BG_TASKS`/`_EPILOGUE_TASKS` 防 GC）。**推卡必须串行**（模块级 `_PUSH_SERIAL_LOCK` 互斥）：并发 `new_situation_id` 会取同号 upsert 互踩 + 乱序推卡，但主循环只 create_task 不 await 锁——零阻塞。**OperatorError 降级链保持「card 必推」**：全降级 matrix（`build_matrix_from_summaries(targets, {})` 全 failed）+ `fallback_synthesis` 继续本轮（智能体照跑、卡照推、degradedTargets=全目标）；非 OperatorError 不捕获 → WARN 丢轮无卡（镜像旧链 assemble_node 只捕 OperatorError 语义）。**每轮自建 trace 锚点**（`maritime-direct-<ts>`，set/reset 配对——后台任务按 PEP 567 复制 context 自动挂本轮 trace）；复刻 5 条叙事 span（tracks_window / scenario_context / activate_situation_agent / maritime_analyze / maritime_round，L1 树结构稳定；sid 由推卡任务内 maritime_analyze span 承载——推卡后台化后 round 收尾时卡未生成；supervisor_dispatch/span 随主控激活移除不复刻）。**切回旧链**：lifespan 注释 `maritime_direct_task` 两行、放开 `supervisor_timer_task` 两行（创建+cancel 必须同步，否则 NameError）。**成本意识**：活跃推送期间零等待连续轮，节拍 ≈ 关键路径耗时（约 2-4s/轮）远密于旧 10s 节拍——日 LLM 轮数显著上升，按需用 `tracks_auto_activation_enabled` 或恢复定时链控频。
- **定级已随 V1.0 契约全链退役（勿复活）**：无 classify 定级映射、卡片/返回值/state 均无 priority 与 reason 键——全局威胁等级由态势综合算子 `globalThreatLevel`（low/moderate/high/severe 四档 + globalLevelLabel 中文）确定性承载，LLM 失败/抖动不影响等级。海防智能体产 headline 标题与 AI 研判文案（synthesis_text → `card.synthesis.aiAssess`，admin 综合态势面板打「AI 研判」标签渲染）；智能体失败 → headline 降级模板 `fallback_headline`（「{uuid} 威胁{threatLevelLabel}（指数 x.xx）」，headline 是系统展示字段，模板降级不算冒充 AI）、aiAssess=None 前端不打标签，算子文案照常渲染。旧 P0/P1/P2 映射（classify_priority）、LLM 分级（AnalysisCardText.priority）与阈值兜底均已删除，勿复活。
- **逐目标威胁上跳自动推方案（`graph.py::_maybe_auto_coa`，接口文档 3.3.1「威胁上升自动推送」）**：analyze_node 产卡后**逐目标**与上轮比较——任一目标威胁等级**序数上升**（`_LEVEL_ORDER` low<moderate<high<severe，任何档位上跳含 low→moderate），或**首轮**（目标无上轮记录，`_prev_levels` 模块级跨轮记忆）threatLevel∈{high, severe} → fire-and-forget `create_task` 复用 coa service `generate_and_dispatch(逐目标各成一组, "")`（弹药额度独立核算、任务不合并——每目标威胁上跳是独立事件；显式嵌套 `[[uid] for uid in fired]` 不传扁平，防与值班员 route_to_coa 单组语义混淆；延迟 import 断环；任务集 `_AUTO_COA_TASKS` 防 GC；空指令走快速路径）；失败仅 WARN 不重试不阻塞研判轮。**记忆恒推进**（每轮全量替换 `_prev_levels`——目标消失自然清除、重现按首轮判；冷却挡推不回滚记忆——冷却期内跃变丢失由下一次跃变兜底，防风暴优先）；冷却窗（`_AUTO_COA_COOLDOWN_SEC=300s` monotonic）是多目标交替上跳防风暴阀（恒 high 不再触发——上跳检测天然防持续高威胁重推）；`reset_auto_coa_state()` 供测试清态。测试正向用例在 `test_coa_agent.py::TestAutoCoa`（`test_maritime.py` autouse fixture 将其 no-op 打桩防 fire-and-forget 触真 coa service——同模块函数体内全局名运行时查模块 dict，monkeypatch 模块属性可拦截同模块内调用）。
- **友方目标入窗、研判入口统一过滤（单一真相源 `tool/_shared/operators.py::research_targets_from_snap`）**：`iff=friendly` 目标**全量入窗**（态势显示需要：目标队列/海图尾迹出友方——insight 聚合 tracks/window_targets 均不滤，前端队列行显「友方 · 不参与研判」专态、海图绿圈尾迹）但不参与研判链（意图/威胁/态势/方案）——subscriber 全量入队，过滤集中共享构造函数（graph.prepare / tool/maritime refresh / route_to_situation_agent / maritime.service 判空共用防漏；coa 链按请求 uuid 显式取不滤，operator 侧 friendly 分支自处理）。`mark_push_received` 照刷（友方-only 批也是「producer 活着」证据，闸③语义不变）；全窗只剩友方时 service 走 M_NO_DATA 无数据路径（不打无效研判轮）。剧本 5 目标中 T-01/02/03 是 friendly——e2e 演示矩阵/推卡 targets 只剩 T-17/T-21 属预期（队列/海图仍显示友方）；operator 侧 friendly 分支（E1 友方证据/威胁降权/方案 skip）由 `operator/tests/test_operators.py` 直连独立守护。
- **定时器四道闸顺序敏感**（便宜在前；直连循环同款闸①②③，闸④改为单轮 try/except WARN 续跑 + 空窗退避 `tracks_direct_loop_idle_sec`——循环天然串行无需 busy-lock）：总开关 → worker 锁维护（active 续期/passive 重抢，每拍天然覆盖周期维护）→ 近端推送活跃闸（近 `tracks_push_fresh_sec` 默认 5s 内 subscriber 无收包即跳过——**勿改回窗口非空判定**：窗口 300s TTL 太粗，剧本停推后最长 5 分钟仍非空，每拍白跑一轮智能体 LLM；近端活跃闸停推即秒级静默，恢复推送下一拍复活）→ busy-lock 跳拍（仅旧定时链：一轮可达十余秒与周期同量级，跳拍 drop-stale 取最新快照不追旧账）。
- **近端活跃闸实现（`activator.py`）**：模块级 `_last_push_ts`（`time.monotonic()` 单调时钟，不受系统时钟跳变）+ `mark_push_received()`（subscriber `append_batch` 成功后延迟 import 调用；吞异常只 WARN——收包热路径故障不能阻塞入队；坏包丢弃路径不刷 ts）。跨任务无锁安全：subscriber 与定时器同事件循环单线程。`_last_push_ts=0.0` 首拍必跳过（无数据不跑）。passive 进程也刷 ts（subscriber 无锁归属判定，所有进程都入队）——升级 active 时本地 ts 是真实值。
- **Send 链式 fanout 的 N² 陷阱**：Send 节点的 conditional edges 每实例完成各触发一次（各自只见部分 state），intent→threat 直接链 Send 会把 threat 调用放大 N 倍——**中间加空 join 节点**收敛（普通节点把同 superstep 并行写归一）。`test_maritime.py` barrier 断言是 N² 回归守护。
- **海防智能体（analyze_node 节点用分析实例，`agent.py`；编排图在 `graph.py`）——双实例隔离输出契约**：分析实例 `create_agent(tools=[])`——**pydantic `AnalysisCardText` 为契约单一真相源**（双字段：headline min/max_length 1~60 + synthesis_text min_length=1）：字段规范由 schema 自动生成嵌入分析 prompt（`_analysis_schema_json()`，永不漂移），输出经 `_parse_card_text`（剥围栏→json.loads→正则回退）+ `model_validate` 校验（headline 空/超长/文案空 → 整包拒绝 → headline 模板 + ai_assess=None 降级，不部分采纳残缺输出）。**不用 ToolStrategy**：其内部强制 `tool_choice="required"`，当前 token_plan 私有端点（deepseek-v4-flash）在该模式下挂死（实测 >150s，纯文本 JSON 路径 12s 正常）。咨询实例（consult 工具）自然语言 prompt、无结构化契约，挂内部工具 `refresh_maritime_assessment`（`tool/maritime.py`——按时间窗最新航迹并行重跑三算子的只读快照，镜像 graph 的 prepare→intent→threat→assemble 链但无推卡/回写，不影响自动研判；归 tool 层但依赖 subagent.maritime.assembly 纯规则函数，无环——前提是 `subagent/maritime/__init__.py` 不 re-export 任何符号（曾 eager import service 构成 service→graph→agent→tool.maritime→assembly 包级回环）；**matrix 每项必带 uuid 键**，fallback_synthesis 生成 priorityOrder 依赖，形状对齐 graph `_build_matrix` 的 `vars(s)` 输出）。两实例共享 checkpointer（`checkpoints:subagent:maritime`）+ thread=`maritime-auto`（无冒号铁律）→ 记忆互通（consult 凭研判历史作答）；system_prompt 静态注入不进 checkpoint，契约互不污染。只产 card 的**AI 文案层**（headline + synthesis_text；analysis_md 标题即 AI headline），score/level/position 数据字段由算子确定性生成、prompt 铁律禁止编造。任何失败（构建/LLM/超时/校验不过）→ `None` → headline 模板 + ai_assess=None + 模板 analysis_md，**card 必推**。记忆滑窗（分析/consult 成功后触发）：thread 超 `maritime_agent_memory_max_messages`(40) 时 `aupdate_state`+`RemoveMessage` **按完整轮**删（轮边界 = Human 起、下一 Human 前，覆盖未来挂工具后的 tool_call 轮，拆开删会留孤儿 tool_call 炸后续调用；失败仅 WARN）。
- **synthesis_text 四段结构（①恒出②③④记忆驱动）——三段取材源 = 智能体 checkpoint 对话记忆**：AI 研判文案四段（段名对齐接口文档 aiAssess 注释）——【全局态势】每轮必出（≤70 字综合分析）、【轮间变化】（≤60 字轮间变化：新出现/消失/等级跃变/意图转变）、【前兆预警】（≤40 字演变预警：预计≤N 拍升级）、【预警抖动】（≤30 字结论抖动提示勿随单轮结论反复调整部署）；后三段**有记忆对比依据才写**（无依据只出【全局态势】，更短更快）。后三段由智能体凭 **checkpoint 对话记忆**（`maritime-auto` thread 历史消息：历轮「当轮研判矩阵+研判结论 JSON」，记忆滑窗 40 条≈20 轮）与当轮矩阵对比产出——曾实现 `history.py` 代码层确定性事实层（ring diff/线性外推/抖动检测注入 user message），**已按用户裁定删除勿复活**。**checkpointer 依赖随之升级**：`subagent_checkpointer_enabled=False` 或 Redis 故障 → 分析实例无记忆 → 三段永远不写只出【全局态势】，card/等级/降级语义不受影响（自然降级，无需代码分支）；prompt 铁律「记忆中没有的禁止编造；记忆中无历史研判记录时只输出【全局态势】段」防臆造。**不加 synthesis_text max_length**：超长 ValidationError → 整包拒绝 → aiAssess=None 丢全部 AI 文案，误杀代价大于收益；字数靠 schema description 段级预算 + prompt 铁律 + 消费侧截断三层控。前端 `SituationPanel.vue` `.ai-text` 已加 `white-space: pre-line` 分行渲染。
- **图 checkpointer（`get_maritime_app` 懒构建）**：maritime StateGraph 配 Redis saver（namespace `checkpoints:subagent:maritime-graph`，与智能体记忆 `checkpoints:subagent:maritime` 区分；TTL `redis_checkpoint_ttl_minutes` 自动过期零清理）——**仅调试回看每轮完整 state 用，无会话语义**：每轮仍空 state 全量解算。**每轮唯一 thread_id 铁律**（`maritime-graph-YYYYmmdd-HHMMSS-毫秒`，service 生成并随返回透出）：同 thread 会从上次 checkpoint 恢复叠加旧 state，merge_dicts reducer 累积旧目标，绝对禁止复用。saver None（Redis 故障/subagent_checkpointer_enabled=False）→ 图无 checkpointer 照常跑且**不缓存实例**（Redis 恢复后下一轮自动带上）。调试回看：redis-cli `KEYS checkpoints:subagent:maritime-graph*` 找 thread → `(await get_maritime_app()).aget_state({"configurable": {"thread_id": ...}})` 回看 matrix/intent_results/threat_results/synthesis/card（targets 内 pydantic TargetSchema 经 JsonPlusSerializer 序列化往返，集成测实证）。
- **结论透出语义（双 thread 分离 + 双回写，用户裁定）**：主控值班员对话（thread=`supervisor-consult`，frontend `X-Thread-Id` 传入，常量 `app/agent/main.py::SUPERVISOR_CONSULT_THREAD_ID`）与主控调度变体（thread=`supervisor-timer`，`SUPERVISOR_TIMER_THREAD_ID`）**彻底分离互不读写**（曾共用 supervisor-auto：并发 mid-run 快照靠孤儿清理中间件兜底、兄弟分叉丢轮、60 条记忆滑窗被高频调度轮冲刷）。研判结论 markdown 双路透出：①变体 thread 内以 `run_maritime_round` 工具返回 ToolMessage 存证（后续激活轮直接引用，无 4000 字符截断）；②situation_agent 成功轮 `_writeback_to_supervisor` 把 (当轮材料 Human, LLM 原始结论 AI) 问答对经主 graph 本尊（`get_main_agent`，lifespan 装配注入）`aupdate_state` 写入 supervisor-consult——值班员对话直接引用历轮研判结论；回写后 `prune_thread_memory`（limit=`tracks_supervisor_memory_max_messages` 60，与值班员对话轮共享滑窗）按完整轮裁剪；10s 超时 + 全异常仅 WARN 绝不阻塞研判（consult 回写同款旁路语义，双回写串行上界 20s < analyze_node 45s 预算）。**变体系统提示专用**：`build_scheduled_agent` 用 `SCHEDULED_AGENT_SYSTEM_PROMPT`（非值班员 SYSTEM_PROMPT——共享版 [输出约定]「tool_call 轮先输出说明」与变体零输出收尾设计反向冲突，E/I/J 路由与兜底段对单工具变体是死代码）；主 SYSTEM_PROMPT I/K 段机制描述同步改为「历轮研判结论自动回写进你的对话历史」。空 analysis_md 防御回退短摘要。
- **后台 task 无租户上下文**：海防智能体的 config 必须显式带 tenant 三元组（`tracks_system_tenant_id/user_id`）+ `propagate_tenant_context_from_config` 包裹——后台 create_task 无 HTTP 入口，contextvar 为空。
- **多 worker 防重复（锁归属 activator）**：Redis `tracks:subscriber_lock`（TTL `max(90, interval×3)`，每拍 acquire-or-keep 续期）；拿不到锁的进程降级 passive（只入队不研判）。Windows dev 清场必须按 PID 杀进程树，残留进程会持锁把新进程挤成 passive。**锁三操作全走 Lua**（`activator.py`）：acquire-or-keep（锁归我原子续期，不归才 NX 抢）+ 重建路径不释放锁（仅任务取消时 Lua 比对删除）——曾有「GET 比对 + DELETE 释放→重抢」写法，因 `str_redis_client` 实际返回 bytes（见坑列表）str 比对恒 False 释放哑掉，单实例看门狗重建后 NX 撞自己未过期的锁，active/passive 每 60s 交替。**锁维护必须周期执行**（`_maintain_worker_lock`，每拍调用，active/passive 一视同仁）：锁易主立即降级（防双 active 双跑）、passive 周期重抢（持有者崩溃后最坏 TTL+interval 内接管）——曾只在循环建立时判定一次 active，持续消息下循环永不重建，Windows 强杀 worker 残留锁（`finally` 释放不执行）后新进程永远 passive，症状：研判链死、重启才恢复。锁历史上在 subscriber 收包循环内维护，随激活方式改定时器而迁至 activator（key 名不变）。
- **`str_redis_client` 名不副实（bytes 陷阱）**：`app/db/redis/clients.py` 双客户端共享同一 connection pool，decode_responses 在 pool 建连接时已定型——`str_redis_client` 的 `decode_responses=True` 实际不生效，`get/hget` 返回 bytes。现有消费方恰好全 bytes 兼容（`int(b"...")` / `json.loads(bytes)` / EXISTS）；**禁止对它的返回值做 str 等值比对**——需要 value 比对（锁/信号量释放）一律放 Lua 里在服务端做。
- **thread_id 不用冒号**（`supervisor-consult` / `supervisor-timer` / `maritime-auto`）：chat history 文件持久化拿 thread_id 当文件名，冒号在 Windows 非法。
- 阈值归属：自动推方案参数（冷却 300s / 首轮档位 {high,severe}）在 `maritime/graph.py` 模块常量；运行参数（定时器 10s / 图墙钟 180s / Send 并发 20 / 智能体 45s / consult 60s / 记忆 40 条）在 config.py；**想定/知识库真相源在 `app/c2/knowledge.py`（永久资产，修改只改该文件，版本常量 SCENARIO_VERSION/KNOWLEDGE_VERSION 须人工递增；接口文档 V1.0 结构（全 camelCase、经纬度、**距离单位 m**）：Scenario 带 `name/enemySide(north|south)/borderLabel/border[[lon,lat]…]≥2` + assets`[{name 唯一, assetsCoordinates 多边形, importance[0,1]}]` + zones`[{name, kind 6 枚举, zonesCoordinates 多边形}]`（圆/带二分已删，多边形 ray-casting 判定）；知识库 units`{uid,name,kind(hard|soft),domain(air|sea),asset,capabilities[],range(m),reaction(s),interceptSpeed(m/s),magazine(-1 不限),simultaneous}` + capabilities`{名:{label,engages[uav|boat],pk,soft,layer 0~3}}` + featureRules`{特征:{label,degrade{能力:系数}}}` + intentPolicies`{意图:{intercept,soft,monitor,note}}`；单位换算（range m→内部 km）在 operator 加载侧；`SIMULATION_SCENARIO_FILE/SIMULATION_KNOWLEDGE_FILE` 可文件覆盖——配置项历史命名，由 app/c2 消费——坏文件 import 期 fail-fast 拒绝启动；getter 每次深拷贝防篡改）**。成本意识：每拍一轮智能体 LLM（**双实例均已禁 thinking**（公共 `get_llm_no_thinking()`：token_plan deepseek-v4 系是 reasoning 模型，80 字研判文案禁思考后单拍 13.7s→1.5s；原 `_analysis_model()` 已下沉为公共变体，咨询实例同禁）；实拍中位 ~2s，偶发 13s 服务端抖动由 45s 超时 + busy-lock 跳拍兜底），默认 2880 轮/天。
- 测试：`test_maritime.py`（Send 并行/barrier/单目标降级/每轮必推/AI 文案透传与降级/图 checkpointer 真 Redis 回看，V1.0 卡契约断言）/ `test_maritime_agent.py`（双字段 schema 校验/降级/prompt 记忆取材断言）/ `test_tracks_activation.py`（定时器四道闸 + 坏包不刷 ts + 锁维护四态）/ `test_tracks_direct_loop.py`（直连循环：build_matrix_from_summaries 四态 / defer_epilogue 双模式 / OperatorError 全降级推卡 / 非 OperatorError 冒泡丢轮 / 空窗返 0 / 推卡串行锁 / 循环闸门）/ `test_simulation_knowledge.py`（真相源端点免鉴权契约 + getter 深拷贝 + 文件覆盖 fail-fast + scenario GET 缓存 / knowledge 实时拉取 / GET 失败回退 app.c2.knowledge）/ `test_simulation.py`（剧本经纬度数学 + state 窗口 + situation/coa-result（三键+幂等短路）/report-result 端点免鉴权入 state 与 422 + target-history + 任务链 coa-post + report-review）/ `test_coa_agent.py`（新链路九态 + planText 填充三态 + in-flight 去重 + render 模板回退 + 上跳 auto-coa 正向用例）/ `test_operators_tool.py`（op_intent/op_threat 十二态）/ `test_situation_tool.py`（route_to_situation_agent 六态：正常/空窗与仅友方/算子降级仍跑 LLM/ainvoke None 确定性降级/未知异常/租户穿透——含 epilogue=False 回写去重守护）/ `test_situation_agent.py`（ainvoke 各态 + epilogue=False 跳过收尾守护）——全部打 `no_db_reset` marker（纯内存单测跳过 conftest 全表 TRUNCATE；maritime 图用例另有 autouse fixture 清图实例单例+auto-coa 打桩，跨测试不串味）。**ts 必须相对当前时间生成**（`_pt(ts=int(time.time())-N)` 工厂，t 是 int UTC 秒）——写死历史时间的测试点隔天被 TTL 窗口当过期点清掉，append 返回 0 断言全崩（写测试当天绿、跨天集体红的隐形陷阱）。**conftest `_isolate_c2` autouse 铁律（零真网）**：c2.push_*（push_situation/push_coa_result/push_report_result）+ aget_target_history 打桩 AsyncMock + scenario GET 缓存预填本地真相源（knowledge 无缓存走打桩 get_c2_client 失败回退本地）——生产者经模块属性访问（`from ... import client as c2` + `c2.push_*`）故打桩全链路生效；新生产者若 from-import 直绑函数名则打桩失效会发真 HTTP。

## 处置方案链路（窗口航迹 → 快速路径（算子四字段 + planText LLM 总结）/ 方案生成智能体完整链 → coa_result 帧 / 主控对话）

**tasks 契约（四方消费同构、产出分工）**：coa-result 帧 / coa-post body / override 落库——任务项五字段 `{targetUuids[](非空，组任务多项), taskType(monitor|"soft kill"|intercept|none), taskTypeLabel(确定性映射 TASK_TYPE_LABELS：监视/软杀伤/拦截/无), planText(任务级处置文本——**由 coa_agent 总结生成**，无人协同平台按行解析生成任务), equipments[]{equipmentType(units.name), equipmentTypeCode(uid 类编码原样透传如 UNIT-UAV), domain(air|surface), quantity}}`；**operator 算子输出严格四字段（无 planText）**——planText 生成职责在 backend coa_agent；coa-result 帧**三键** `{situationId, headline, targetPlans}`（无 source）。

**双路径**（service 单点路由）：suggestions 空 → `_generate` 快速路径（算子四字段 + `_fill_plan_texts` LLM 单次总结 planText，失败模板回退）；非空 → `_generate_agent` 完整智能体链（`agent.py` LLM 产五字段 tasks，失败 WARN 回退快速路径——最终落 planText 模板渲染，方案必达）。三入口共用 service 核心 `coa_agent/service.py::generate_and_dispatch(targets, suggestions="")`（**永不抛**，返 `summarize_plan` 单行摘要 + `plan_brief` 逐任务明细「目标/任务类型/装备与数量」或 ⚠️ 文案；返回文本仅 route_to_coa 消费——admin/auto-coa 入口 fire-and-forget 不取返回）：①admin 仿真页「生成方案」按钮——HTTP `POST /api/v1/agent/coa-request`（6.2 异构 targets：str=单目标 / list=目标组，validator 全局 uuid 去重；suggestions strip+截 500；`create_task` fire-and-forget 入 `_COA_TASKS` 防 GC）；②值班员对话（主控 J 段 `route_to_coa(targets, suggestion?)` @tool 文本回对话，扁平列表包 `[targets]` 单组共享弹药额度）；③威胁上跳自动（研判链 `_maybe_auto_coa` 逐目标各成一组——弹药额度独立核算，见「航迹研判链」）。结果经 c2 客户端推 `POST /api/v1/c2/coa-result` 入 state，admin 轮询自动弹方案模态框。

- **分组语义（`_as_groups`）**：str 包成单元素组——扁平列表 `["T-17","T-21"]` 是**两组各调一次算子**（出 4 任务）；单次算子调用（组内共享弹药额度）须显式传 `[["T-17","T-21"]]`。逐组调 `af_plan_generation` 拼接 tasks；全组 tasks 空时 error 帧三分支可诊断：**契约漂移**（响应含旧契约键 targetPlans/summary——算子 200 但跑旧版本，文案「方案算子返回契约不匹配（疑似运行旧版本，请重启算子服务）」；曾静默误报「未返回任务条目」，重启 :8005 即恢复）/ **单组异常聚合首因**（「方案算子调用失败（{组}：{异常类型}）」）/ 纯空（「方案算子未返回任务条目」）；scenario/knowledge 拉取炸 → error 帧「方案算子不可达」。
- **`_generate` 快速路径步（trace interface=`coa_round` stage 4）**：①`get_latest_card()` 取最新研判卡（无卡/无 sid → ⚠️ 文案不推帧）②逐组窗口重建航迹（missing 目标跳过 WARN；组内全 missing 丢组）③回灌（assess_situation 逐目标意图/威胁）+ 逐组调算子④`_fill_plan_texts`（见下条）⑤`update_coa(sid, {headline, targetPlans})` 同行回填 ⑥推帧三键；headline=「{uuid 串}的处置方案」截 60（完整链加「（智能体）」后缀）。
- **`_fill_plan_texts` planText 填充（快速路径核心，方案必达铁律）**：材料=任务清单四字段 + 逐目标 `_intent_summary`/`_threat_summary` 研判摘要（回灌失败入参 None 入口归一空 dict，材料段降级「（无）」）→ `ainvoke_plan_texts` **一次性 LLM 总结实例**（`agent.py`：无 checkpointer、thread_id="plan-text-once" 仅 trace 标识、`get_llm_no_thinking()` 禁思考提速、`coa_plan_text_timeout_sec=20` 超时；**禁止共享 plan-auto thread**——高频自动推送会冲刷完整链记忆）→ 契约 `PlanTextSummaries{plans:[{key=targetUuids逗号串, planText}]}` 按 key 回填（strip + 600 截断）；**逐任务粒度回退**：LLM 整体失败（异常/超时/校验拒）WARN 后全模板，部分 key 缺失仅缺项模板（`render.fallback_task_plan_text`——任务四字段+首目标研判数据确定性拼装，行式格式与 LLM 输出同构，无人平台按行解析不受影响）；span interface=`plan_text`（ok=无错且全命中）。
- **`_generate_agent` 完整链 LLM 路径（八段材料）**：知识图谱/想定/航迹/意图/威胁（**综合算子一次回灌**：3 步 `af_assess_situation` 一次调用、`targetSummaries` 逐目标拆 intent/threat 子对象——2N 次 HTTP → 1 次；**双口径**：材料口径键恒铺满（值 None → 材料段逐目标「（研判不可得）」行不缺位）、算子回灌口径滤 None 后空映射归一 None（operator 契约 `intentResults` 值非 Optional、null 值 422——曾直传含 None 映射致单目标失败时 3.5 段整体隐性丢失）；综合算子失败 WARN 降级全 None 链路不断）/**算子预案参考**（3.5 步取算子四字段任务注入——LLM 融合确定性建议与值班员指令，失败 WARN 材料降级无此段）/指令/处置目标注入 HumanMessage → `AgentPlanOutput {"tasks":[…]}`（schema 嵌 prompt，五字段自含 planText——**行式格式与快速路径同构**：首行态势→策略行（融合指令要点）→装备行，60~200 字，无人平台按行解析）→ 落库/推帧前 `taskTypeLabel` 确定性纠偏（`TASK_TYPE_LABELS` 重写 LLM 抖动标签）；`PlanAgentError` 失败 → WARN 回退 `_generate`（回退后指令不注入 planText——`_append_operator_section` 指令段尾部追加随行式化退役、已无调用点，函数保留备用）。
- **in-flight 去重键 = 分组元组**（`_as_groups` 归一后比对）：同目标集分组生成中重复请求直返「生成中」文案（防连点双算子）；不同目标集各自并行成帧。
- **指挥员修改 = coa-post 定稿（PUT/task 端点已退役删除）**：admin 编辑器改 headline/taskType/planText/equipments → 「任务生成」`POST /api/v1/agent/coa-post`（两步落卡不回环推帧，见「任务链与终结闭环」）；大屏刷新由 admin 提交成功后本地写帧承担（silent 不重弹）。
- **租户恒系统租户（写入方决定）**：态势卡由后台研判链产出（无用户请求上下文），`app/situation/repository.py` 读写一律固定 `tracks_system_tenant_id`，**不取调用方 contextvar**——曾按「写入 contextvar 回退 / 查询值班员租户」设计，值班员企业 ≠ 系统租户时查询恒空（实测踩坑：admin 在企业 2、卡落企业 1 → P0 刚推就报「不存在或已过期」）。`generate_and_dispatch` 无租户参数。
- **回填关联 = 后写赢**：`update_coa(sid, {"headline","targetPlans"})` 按 situation_id UPDATE 同行 `coa_structured_json`/`coa_generated_at`（coa_md 列停用不写）；不存在返回 False 仅 WARN。
- **envelope 归一化（`api/v1/simulation.py` 推送端点）**：coa_agent 经 c2 客户端 POST `/api/v1/c2/coa-result`——`CoaResultPush` 三键校验（error 帧与 headline/targetPlans 互斥；成功帧两键必填）+ **幂等短路**（`state._same_coa_frame` 剔 createTime 后 json 全等比对 → 跳过入环返现 seq 不消耗序号），重复帧不再污染 events 环；态势卡 POST `/situation` 入单卡槽；admin 轮询 `/api/v1/c2/state` 取帧，收方案帧自动弹模态框。推送零重试永不抛（方案真相源是 MySQL 回填）。
- **tools.py 断环**：route_to_coa 函数体内延迟 import service（tools→service→算子客户端三角环，顶层 import 必爆 partially initialized）；空白 targets（strip 后全空）前置拦截返 ⚠️「未给出目标 uuid」不触 service；成功包 `[处置方案已生成 · 目标 {串}]`；`CoaAgentError`→⚠️[C_COA_ERROR]、`RuntimeError`→⚠️[C_UNKNOWN]（@tool 永不抛铁律）。
- **render.py 纯函数序列化**：`format_plan` 三键方案 → 确定性纯文本（【方案标题】→ 逐任务块 taskTypeLabel·装备聚合·planText）——report_agent 简报材料；`summarize_plan` 单行计数摘要（「目标 n·拦截 x·监视 y」，目标数=展平 targetUuids 去重）；`plan_brief` 逐任务明细行（目标 uuid｜taskTypeLabel｜装备 类型×数量，无装备「无配置」——route_to_coa 对话回显明细段，主控 LLM 据此直接呈现方案内容，2026-12-28 用户裁定不再只回统计摘要）；`fallback_task_plan_text` 快速路径 planText 模板回退（行式：首行态势摘要→策略行→装备行，缺研判数据降级 uuid 裸行）。无外部依赖，report_agent 与 coa service 均可 import 无环。
- 落库失败不阻断推卡（assembly WARN 即过）；方案链失败不抛（error 帧 + ⚠️ 文案，Redis 故障不掩盖业务失败）。
- 测试：`test_coa_agent.py`（71 用例：分组语义/单组失败跳过/契约漂移与异常聚合 error 帧/多组逐组调算子/in-flight 分组键归一去重/成功三键帧精确断言/planText 填充三态（LLM 成功回填·整体失败全模板·部分 key 逐项模板）/fallback 模板行式格式/agent 路径八段材料·综合算子回灌恰一次覆盖全目标·滤 None 契约守护（单目标缺 threat 不进算子 payload）·label 纠偏与回退/完整链 prompt 行式段防回归/route_to_coa 六态/**TestAutoCoa 逐目标上跳语义**（首轮 {high,severe} 触发/首轮 moderate 不触发/恒 high 第二轮不触发/上跳（moderate→high、low→moderate）触发/冷却挡推但记忆推进/目标重现按首轮判——**冷却闸门 2026-12-28 用户裁定保持注释**（graph.py `_maybe_auto_coa` 内两行——演示期上跳即推不设 300s 冷却），`test_cooldown_blocks_but_memory_advances` 为已知失败基线非回归；`test_maritime.py` autouse fixture 把 `_maybe_auto_coa` no-op 打桩防 fire-and-forget 触真 service，auto-coa 正向用例归本文件——patch svc.generate_and_dispatch + `gather(*_AUTO_COA_TASKS)` 等待））。operator 侧 `test_operators.py`（tasks 严格四字段契约：四 taskType 态、equipments 类编码计数、none 语义、多目标组多 task、无 planText）。

## 任务链与终结闭环（coa-post 落卡 → task-complete → report_agent 简报 → expert_review 评审）

指控侧方案定稿后下发任务 → 执行完毕通知终结 → 简报回流 → 专家评审（接口文档 V1.0 6.4 修订/6.5，2026-12-23 **agent_tasks 表退役、任务链归一 situation_cards**）：admin 方案模态框「任务生成」（编辑定稿三键 → 本地取号 taskId 1~9999 循环 → `POST /api/v1/agent/coa-post`）→ admin 提交成功后**本地写帧**刷新大屏方案面板（silent 不重弹）→ 执行完毕 footer「任务终结」`GET /api/v1/agent/task-complete?taskId=`（免鉴权；按 task_id 查卡不存在 404 快速失败、查询故障 500；`create_task` fire-and-forget 恒返 `{ok}`，`_REPORT_TASKS` 防 GC）→ `report_agent` 产简报 md → `update_card_report` 回填卡行 + 推 report_result 帧 `{taskId, md, source:"generate"}`（POST `/api/v1/c2/report-result`，md|error 恰一由 `ReportResultPush` model_validator 锁定，report_by_taskId 保 50）→ admin 轮询自动弹 ReportDialog → 专家评审 `POST /api/v1/agent/situation/report-review` 落 `expert_review` 列。

- **task_id 落卡（迁移 `app.migrations.add_task_id_to_situation_cards`：task_id VARCHAR(64) NULL + 普通索引 ix_situation_cards_task_id，兜底补 report_md/report_generated_at 两列）**：**`POST /api/v1/agent/coa-post`（6.4 修订）两步**：①`get_coa_record(sid)` 预校验卡行存在（404——态势可能已被顶替；查询故障 500）②`update_coa_override(sid, {taskId,situationId,headline,targetPlans}, taskId)` 同行落 override（四键含 taskId 审计）+ task_id；**换 taskId 重推条件清简报列**（SQL 级 `case((task_id == 新taskId, 保留简报), else NULL)`——同 taskId 幂等重推保留简报对既往执行负责、换 taskId 清旧简报防串新任务）；落库失败 500 核心语义不静默；**不回环推帧**——大屏刷新由 admin 提交成功后本地写帧承担（接口语义收敛为纯落库）；响应 `{ok:true}`。agent_tasks 表已删除（drop_agent_tasks 迁移；defense_* 旧表仍按残留惯例不动）；旧 `POST /agent/task` 与 `PUT /situation/{sid}/coa` 已退役删除（GET 回读保留）。
- **report_agent service `generate_and_dispatch(task_id)` 永不抛**（api 层早已返回 {ok}；trace interface=`report_round` stage 6）：`get_card_by_task_id` 一次查询取全材（异常→error 帧「任务查询失败」；None→「任务 {taskId} 不存在」；无定稿方案（structured 与 override **双空**才判——单方在仍生成，未修改任务/未走 coa-post 均合法）→「无定稿方案，无法生成简报」）→ **三样材料并列注入单条 HumanMessage 四段**（6.3：任务终结按任务 id 取回全部材料，复盘须能对比指挥员修改要点）：①态势卡全卡 `card_json` 经 `_situation_card_md` 纯函数序列化（headline/createTime/targets 明细表（uuid/类型/敌我/意图/威胁指数/等级/最新位置）+ synthesis（算子综合+AI 研判）+ degradedTargets 标注；非 dict/空卡整体降级「（态势卡数据不可得）」不阻断）②`coa_structured_json` `format_plan` 序列化（系统初稿；缺失→agent 层占位「（无系统方案记录）」）③`coa_override_json` 同序列化（指挥员定稿；缺失→「（方案未经指挥员修改，以系统生成版为定稿）」）④航迹材料 → 各目标历史航迹（**两版方案 targetPlans 展平并集去重**——初稿含定稿已剔除目标，其执行期航迹仍是复盘材料；逐个 `c2.aget_target_history(uuid, last_minutes=5)`；失败/超窗 None 降级——`_tracks_md` 如实标注「航迹数据不可得」，缺失信息本身是材料，简报铁律禁编造）→ 简报 md → `update_card_report` 回填卡行（失败仅 WARN——简报已生成，推送不阻塞）→ 推帧（推送零重试永不抛）。
- **report_agent 是一次性任务智能体**（勿照搬常驻范式）：无 checkpointer（thread_id="report-once" 仅 trace 标识）、无工具（tools=[] 仍带 4 中间件）、无记忆滑窗；输出纯 md 简报（指挥端直读渲染，无结构化 JSON 契约），prompt 铁律数字取自材料禁编造、partial 不美化。超时 `report_agent_timeout_sec=120`（后台任务可比交互链宽）；模型禁 thinking（`get_llm_no_thinking()`，token_plan 下提速缓解超时压力）。失败（构建/LLM/超时/空输出）抛 `ReportAgentError` → service 转 error 帧 `{taskId, error}`，report_md 不落库。
- **in-flight 去重是静默跳过**（键=task_id；与 coa 返「生成中」文案不同）：调用方是 fire-and-forget，重复终结请求二次静默 return，不产双帧。
- **`report-review` 两层校验**：pydantic 层（score 1~5 / verdict 枚举 reasonable|unreasonable / 不合理须至少一条调整意见（tactic_note/equipment_note 二选一非空）/ uuid 去重 / extra=forbid——**战术关联字段已随战术库退役删除**）+ 端点层（卡片 404、评审 uuid ⊆ 实际方案展平 targetUuids（override 优先）未知 422 带明细、无方案 400）；**写库失败 500 不静默**（评审不可丢，与 service 层永不抛区分）。免鉴权期 reviewer_tenant_id/reviewer_user_id 置 null，认证启用后回填。`GET /api/v1/agent/situation/{sid}/coa` 回读四键直传（structured/override/expert_review 三态 None=未修改/未评审；评审 UI 方案展示取 override ?? structured 实际下发版）。
- **repository 租户恒系统租户**（镜像 coa 铁律）：`get_card_by_task_id`/`update_card_report`/`update_expert_review` 固定 `tracks_system_tenant_id`；task_id 非唯一（普通索引）——查询/回填均 `ORDER BY id DESC LIMIT 1` 防理论多行互踩；`save_card` upsert 顶替槽位时旧方案/override/task_id/简报/评审列一并置 NULL（槽位复用不带旧任务旧简报）。**admin 侧配套**：`useSimulationFeed.postCoaTask` 成功后本地构造 CoaResult 帧写 `coaBySid`（`createTime` 本地盖 `YYYY-MM-DD HH:MM:SS` 北京格式与服务端收帧一致；silent 不重弹；首拍合并语义 `!(sid in coaBySid)` 防轮询旧帧覆盖本地新帧）。
- 测试：`test_report_agent.py`（no_db_reset 全 mock：error 帧多态/success 帧/in-flight 去重/航迹降级「数据不可得」/card_json 畸形降级空标题/三键 format_plan 断言）+ `test_simulation.py` 增补（coa-post 两步 + **断言不回环推帧**（push_coa_result 零调用防回归守护）/task-complete 404·500·ok/report-result 帧入 state/report-review 契约）；conftest `_isolate_c2` 打桩 `push_report_result` + `aget_target_history`（生产者模块属性访问铁律同前）。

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

`PreferenceInjectionMiddleware` 每次 model call 注入 per-user 偏好 md（`{user_prefs_root}/enterprise-{eid}/user-{uid}/preferences.md`，幂等整体替换 + TTL 缓存）；`PreferenceSummarizationMiddleware` 水位机制——每满 N 条 user 消息后台 LLM 总结覆写 md + checkpoint 裁剪（保留最近 K 条，AI-Tool 配对完整）。**系统回写消息排除（勿回退）**：研判链 `_writeback_to_supervisor` 注入 supervisor-consult 的问答对带 `ba_system_writeback` 标记（常量 `PREF_EXCLUDE_FLAG`，写侧 situation_agent 延迟 import）——偏好水位/总结窗口/水位重对齐三处排除（曾出事故：研判材料 15s/轮回写 150s 内冲满阈值，画像被学成研判智能体行为特征并复述进主控回答）；存量污染靠 `watermark > user_count` 时写回修正水位自愈（跳过混着回写消息的旧窗口）。REST：GET/PUT `/v1/user-preferences`（手动编辑与后台总结「后写赢」，手动优先；空串=清空；超限 413）。**与 auth 的 `/v1/auth/me/preferences`（UI 主题，`auth_users.preferences` JSON 列 + `ThemeConfig` schema，与前端 `theme/schema.ts` 镜像）是两个独立体系**。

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
