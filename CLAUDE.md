# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 仓库结构

这是一个四项目工作区（**非 monorepo 工具链**，根目录无构建系统），包含两个 Python 服务和两个独立的前端：

| 目录 | 角色 | 技术栈 | 工具链 |
|---|---|---|---|
| `backend/` | FastAPI 服务，把 LangChain Agent 包装成 OpenAI 兼容 `/v1/chat/completions` 接口，含 RAG / MinerU / MCP 工具 / RBAC / 航迹研判链（tracks→定时器激活 maritime 图→算子确定性定级+海防智能体 AI 文案→每轮推送+逐目标威胁上跳自动推方案，见其 CLAUDE.md「航迹研判链」）+ **想定/知识库真相源**（`app/c2/knowledge.py`，经 `GET /api/v1/c2/scenario\|knowledge` 分发——**修改想定/知识库数据只改 backend 侧**；`SIMULATION_SCENARIO_FILE/SIMULATION_KNOWLEDGE_FILE` 可文件覆盖，坏文件启动期拒绝启动）+ **指控平台（C2）接口**（`/api/v1/c2/*` 免鉴权 HTTP：态势卡/方案结果/简报结果推送 POST + 目标历史航迹 + 想定/知识库 GET；客户端 `app/c2/client.py` 是**永久 agent 侧资产**——真实指控系统对接只改 `c2_base_url`；服务端 `app/simulation` 为**可删模拟件**）+ **任务链**（`/api/v1/agent/coa-post` 方案任务下发（6.4 修订：落卡行 task_id + coa_override_json 两步不回环推帧，同 taskId 重推幂等）/ `task-complete` 触发简报智能体（按 task_id 查卡，简报回填卡行 report_md；agent_tasks 表已删除）；旧 `POST /agent/task` 与 `PUT situation/{sid}/coa` 已退役删除） | Python 3.13，FastAPI，LangGraph，pymilvus，FastMCP | `uv`（见 `backend/pyproject.toml`） |
| `operator/` | 独立算子服务（:8005，模拟「其他系统提供的 http 算子」）：意图研判（E1~E6 六证据 BPA + Dempster 融合，意图 8 类）/ 威胁评估（AHP 判断矩阵 + 模糊综合评判）/ 态势综合 / 方案生成四个确定性规则算子端点（`/api/v1/operators/*` 下划线路径 + 统一错误体 `{"error":{code,message,operator}}`；纯函数、毫秒级、无 LLM 依赖；算子接口规范 V1.0 契约：type 收窄 uav/boat 两值、航迹经纬度(度)+altitude m+speed m/s、多边形 zones/assets、输入输出全 camelCase——内部几何 km 制由入口投影换算；knowledge 三级加载：直传 > knowledgeDir > 内置 `operator/data/knowledge/`）；backend 只 httpx 调用不 import 其代码 | Python，FastAPI | `uv`（见 `operator/pyproject.toml`） |
| `frontend/` | 边海防智能助手 V3 前端，**双形态构建**：SPA demo + UMD library（`new DefenseAssistant(opts)`，独立产品形态供外部平台调用） | Vue 3 + TypeScript + Vite 8 | npm（见 `frontend/package.json`） |
| `admin/` | **智能体运维管理平台**（Vben Admin 5.7 官方 monorepo 裁剪版，只保留 `apps/web-ele` Element Plus 变体；其余变体/mock/docs/playground 已删）：注册用户 → 两步登录（`/v1/auth/login` 拿企业列表；0 家→自助注册企业 `/v1/auth/enterprises/register`、≥1 家→统一进「选择企业」页，含创建新企业入口）→ 管理后台；侧边栏「指控平台仿真」页（`views/simulation/`）以 1s HTTP 轮询消费 backend `app/simulation`（单卡槽态势面板/处置方案面板/研判流水通栏固定面板，上二下一布局、无地图）；proxy 两条：`'^/api/v1'` 不重写直连 `:8000`（**须列在 `'/api'` 之前**，否则被 `/api` 重写吃掉变 /v1/v1/* → 404）+ `'/api'`→`:8000 /v1`（生产 nginx/网关须同步等价 location）；`/api/v1/c2|agent` 统一响应信封 `{code,message,data}`（见 `backend/docs/api-envelope.md`）由 axios 拦截器解包返回 data；refresh token 旋转持久化 `localStorage['ops-refresh-token']` | Vue 3 + TypeScript + Element Plus + Vite（pnpm workspace + turbo） | pnpm（corepack shim 已入用户 PATH 全局可用；build 须 `--concurrency=1` 防并行 OOM） |

根目录只有 `.idea/`（JetBrains 工作区）、`.claude/` 和这四个子目录，**没有顶层 package.json / pyproject.toml**。所有命令必须在对应子目录里执行。

## 子模块详细文档（必读）

backend 与 frontend 各有详尽的 `CLAUDE.md`。**修改对应模块前先读它**——这里不重复细节：

- **`backend/CLAUDE.md`**：FastAPI lifespan 启动链、Agent + MCP + RAG 降级策略、Redis checkpointer 约定、RAG/MinerU 子包结构、`.env` 配置规则、踩过的坑
- **`frontend/CLAUDE.md`**：SPA vs Library 双入口装配、Pinia store 拓扑、embed channel（`postMessage` 协议）、截图/语音/主题色注入约定

冲突时以子模块的 `CLAUDE.md` 为准。

## 跨模块协作约定

- **API 契约**：frontend `vite.config.ts` 把 `/v1` 与 `/api` 都反代到 `http://localhost:8000`（FastAPI）。**路径前缀**：chat 走 `/v1/chat/completions`（OpenAI 兼容，已对齐）；voice WS 走 `/api/v3/voice/session`（voice 单独保留该前缀）；admin 消费 `/api/v1/c2|agent/*`（统一信封，backend 侧见 `backend/docs/api-envelope.md`）。
- **认证（已统一）**：两侧都是 JWT `Authorization: Bearer <access_token>`。前端 access token 内存态（`auth.accessToken`），refresh token 持久化到 `localStorage['v3_refresh_token']`；axios 请求拦截器注入（`core/http/client.ts`，跳过 `/v1/auth/login` 与 `/v1/auth/refresh`），SSE 在 `core/http/sse.ts` 手动注入。401 → 响应拦截器 `auth.clearAuth()` + `lastAuthError`，UI `v-if` 切回 LoginView。
- **会话身份（thread_id）**：前端在 chat 请求里注入 `X-Thread-Id: supervisor-consult` header（值 = `auth store` 的 `SUPERVISOR_THREAD_ID` 常量，登录态下恒定，与 backend `app/agent/main.py::SUPERVISOR_CONSULT_THREAD_ID` 同值跨项目同步）。**主控双 thread 分离**：值班员对话走 `supervisor-consult`，主控调度变体（`build_scheduled_agent` 定时激活轮）走 `supervisor-timer`——两 thread 彻底分离互不读写；backend 研判链每轮把研判结论问答对（situation_agent `_writeback_to_supervisor`）回写进 supervisor-consult，值班员对话可直接引用历轮研判结论。不再按用户/企业隔离会话；JWT 认证与企业隔离不受影响（正交）。后端 `_resolve_thread_id`（`backend/app/api/v1/chat.py:75-111`）把 `X-Thread-Id` 列为第 4 优先级（前端不填 metadata，无抢先），响应头 `X-Thread-Id` 回传实际命中值便于校验。前端持久化 key 同步为 `v3_chat_supervisor-consult` + IndexedDB image id 前缀 `img_supervisor-consult_`。
- **企业隔离（contextvar）**：与 thread_id 正交。后端从 JWT 解析 `tenant_id` → `app/core/tenant.py::with_tenant_context` 设进 contextvar → repository WHERE 自动按企业过滤；前端无感知。
- **SSE 流式**：frontend 用 fetch + ReadableStream + AbortController（**不用 EventSource**，为了能主动中断），双换行分块；backend `stream_chat` 必须 `Cache-Control: no-cache` + `X-Accel-Buffering: no`，否则反代会缓冲。LLM 异常时后端发 SSE error chunk（`[stream error] ...`）+ 正常 stop + `[DONE]` 收尾，前端 chat store 把它当成 assistant 消息文本渲染。
- **并行开发**：backend / operator / frontend / admin 是独立进程，分别 `cd backend && uv run fastapi dev`（:8000，**无热重载——改代码后须手动重启**）、`cd operator && uv run fastapi dev --port 8005`（算子服务）、`cd frontend && npm run dev`（:5173 SPA demo）、`cd admin && pnpm dev:ele`（:5777 运维管理平台，依赖 backend :8000 在线）。AI 协同作战全链路须 backend + operator + redis/mysql/milvus 同时在线。

## 通用约定

- **语言**：使用中文回复；代码注释用中文。
- **优先 async**：各模块修改尽量使用 async 代码（backend 已基本全 async 化；frontend 在 store / composable 层用 async 交互 API）。
- **保留正确注释**：原有代码中正确的注释需保留，不要无意义删除。
- **不要在根目录创建全局 `schemas/` / `services/`**：backend 按业务模块组织（见 `backend/CLAUDE.md` 的「关键代码约定」段），frontend 按 composable / store / api 分层。
- **backend 配置单一真相源**：运行配置统一在 `backend/app/core/config.py`（pydantic-settings），子模块不建 config.py，纯代码常量按性质归业务文件（详见 `backend/CLAUDE.md` 的「配置单一真相源」条目）。

## 已踩过的坑（跨模块）

- **前端 `decodeJwt` 不能用 `escape()` 包裹 `atob()`**：会二次 percent-encode 把 `%` 编成 `%25`，导致 JSON.parse 失败、`auth.user` 始终为 null、`threadId` getter 返空、chat 入口报「会话未初始化」。正确写法见 `frontend/src/utils/jwt.ts`。
- **`with_tenant_context` 拼写**：`backend/app/chat/service.py` 流式与非流式两条路径都要包 `with_tenant_context`（双 n 是 typo，会触发 NameError → SSE error chunk）。
- **Element Plus 默认 locale 是英文**：`main.ts` / `embed.ts` 装载时必须传 `{ locale: zhCn }`，否则 ElMessageBox 等组件按钮显示 Cancel/OK。
- **SDK `apiUrl` 只能传完整 origin**：传 `''` 会被 truthy 判断忽略（落到 `localStorage` 旧值）；传 `'/'` 撞上 SDK fetch/SSE/WS 的裸字符串拼接产生 `//v1/x` 协议相对 URL 必败（axios 路径因内部归一反而正常，极易误诊）。调用方一律传 `window.location.origin`。
- **SDK 是模块级单例、`destroy()` 不彻底**：调用方对助手只能整页 `location.reload()` 恢复，禁止运行期 destroy + 重建；任何 SDK 层故障只置状态显示降级横幅，不许白屏。
- **调用方挂载点须避开 transform/filter/perspective 祖先**：FAB 是 `position: fixed`，容器存在这些 CSS 会劫持 fixed 定位基准；`#assistant-root` 直接挂 `<body>` 下。
