# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 仓库结构

这是一个五项目工作区（**非 monorepo 工具链**，根目录无构建系统），包含两个 Python 服务和三个独立的前端：

| 目录 | 角色 | 技术栈 | 工具链 |
|---|---|---|---|
| `backend/` | FastAPI 服务，把 LangChain Agent 包装成 OpenAI 兼容 `/v1/chat/completions` 接口，含 RAG / MinerU / MCP 工具 / RBAC / 航迹研判链（tracks→定时器激活 maritime 图→海防智能体分级→每轮推送，见其 CLAUDE.md「航迹研判链」） | Python 3.13，FastAPI，LangGraph，pymilvus，FastMCP | `uv`（见 `backend/pyproject.toml`） |
| `operator/` | 独立算子服务（:8005，模拟「其他系统提供的 http 算子」）：意图识别 / 威胁评估 / 态势综合三个确定性规则算子端点（纯函数、毫秒级、无 LLM 依赖）+ 方案生成规则模板 + **想定/防御知识库真相源**（`app/knowledge.py`，经 `GET /v1/operators/scenario\|knowledge` 分发——**修改想定/知识库数据只改 operator 侧**；`OPERATOR_SCENARIO_FILE/OPERATOR_KNOWLEDGE_FILE` 可文件覆盖，坏文件启动期拒绝启动）；backend 只 httpx 调用不 import 其代码（backend 常量仅为降级 fallback） | Python，FastAPI | `uv`（见 `operator/pyproject.toml`） |
| `frontend/` | 边海防智能助手 V3 前端，**双形态构建**：SPA demo + UMD library（`new DefenseAssistant(opts)`）供宿主平台嵌入 | Vue 3 + TypeScript + Vite 8 | npm（见 `frontend/package.json`） |
| `BorderCoastalDefense/` | 宿主平台演示主页（边海防智能指控平台，军事深蓝风格），以 UMD Library 形态嵌入 frontend 助手（页面上只有 FAB 悬浮球 + Panel，**无 SPA demo 页与登录页**）；兼指控平台模拟器 + 三通道态势大屏（剧本推航迹 / 中央单卡槽显示最新 P0/P1 / 研判流水全记录 / P2 静默刷新，见其 README「AI 协同作战」节） | Vue 3 + TypeScript + Element Plus + Vite 8 | npm（见 `BorderCoastalDefense/package.json`） |

| `admin/` | **智能体运维管理平台**（Vben Admin 5.7 官方 monorepo 裁剪版，只保留 `apps/web-ele` Element Plus 变体；其余变体/mock/docs/playground 已删）：注册用户 → 两步登录（`/v1/auth/login` 拿企业列表；0 家→自助注册企业 `/v1/auth/enterprises/register`、1 家直进、多家→选择）→ 管理后台；proxy `/api`→`:8000 /v1`；refresh token 旋转持久化 `localStorage['ops-refresh-token']` | Vue 3 + TypeScript + Element Plus + Vite（pnpm workspace + turbo） | pnpm（corepack shim 已入用户 PATH 全局可用；build 须 `--concurrency=1` 防并行 OOM） |

根目录只有 `.idea/`（JetBrains 工作区）、`.claude/` 和这五个子目录，**没有顶层 package.json / pyproject.toml**。所有命令必须在对应子目录里执行。

## 子模块详细文档（必读）

backend 与 frontend 各有详尽的 `CLAUDE.md`，BorderCoastalDefense 的文档在其 `README.md`（含加载时序 / token 生命周期 / 样式还原层）。**修改对应模块前先读它**——这里不重复细节：

- **`backend/CLAUDE.md`**：FastAPI lifespan 启动链、Agent + MCP + RAG 降级策略、Redis checkpointer 约定、RAG/MinerU 子包结构、`.env` 配置规则、踩过的坑
- **`frontend/CLAUDE.md`**：SPA vs Library 双入口装配、Pinia store 拓扑、embed channel（`postMessage` 协议）、截图/语音/主题色注入约定
- **`BorderCoastalDefense/README.md`**：SDK 产物同步机制（`scripts/sync-assistant.mjs`）、运行时加载时序（process shim → Vue → SDK → 样式还原层）、宿主独占 token 生命周期（silentAuth + 提前刷新 + 旋转冲突防线）、z-index 阶梯与 localStorage 前缀共存约定

冲突时以子模块的 `CLAUDE.md` 为准。

## 跨模块协作约定

- **API 契约**：frontend `vite.config.ts` 把 `/v1` 与 `/api` 都反代到 `http://localhost:8000`（FastAPI）。**路径前缀**：chat 走 `/v1/chat/completions`（OpenAI 兼容，已对齐）；exports/slices/voice/knowledge 仍走 `/api/v3/*`（后端这些业务尚未迁到 OpenAI 路径）。
- **认证（已统一）**：两侧都是 JWT `Authorization: Bearer <access_token>`。前端 access token 内存态（`auth.accessToken`），refresh token 持久化到 `localStorage['v3_refresh_token']`；axios 请求拦截器注入（`core/http/client.ts`，跳过 `/v1/auth/login` 与 `/v1/auth/refresh`），SSE 在 `core/http/sse.ts` 手动注入。401 → 响应拦截器 `auth.clearAuth()` + `lastAuthError`，UI `v-if` 切回 LoginView。
- **会话身份（thread_id）**：前端在 chat 请求里注入 `X-Thread-Id: <user_id>` header，值 = `auth.user.user_id`（来自 JWT `sub`，MySQL `auth_users.id`）。**按用户隔离 LangGraph checkpoint**（每用户独立 Redis 流），不是按企业。后端 `_resolve_thread_id`（`backend/app/api/v1/chat.py:75-111`）把 `X-Thread-Id` 列为第 4 优先级，响应头 `X-Thread-Id` 回传实际命中值便于校验。前端持久化 key 同步切到 `v3_chat_<user_id>` + IndexedDB image id 前缀 `img_<user_id>_`；旧 `v3_chat_<tenant>` key 在 `chat.initPersistence` 一次性迁移。
- **企业隔离（contextvar）**：与 thread_id 正交。后端从 JWT 解析 `tenant_id` → `app/core/tenant.py::with_tenant_context` 设进 contextvar → repository WHERE 自动按企业过滤；前端无感知。
- **SSE 流式**：frontend 用 fetch + ReadableStream + AbortController（**不用 EventSource**，为了能主动中断），双换行分块；backend `stream_chat` 必须 `Cache-Control: no-cache` + `X-Accel-Buffering: no`，否则反代会缓冲。LLM 异常时后端发 SSE error chunk（`[stream error] ...`）+ 正常 stop + `[DONE]` 收尾，前端 chat store 把它当成 assistant 消息文本渲染。
- **宿主嵌入链（BorderCoastalDefense ↔ frontend）**：frontend lib 产物（`dist/defense-assistant.{js,css}`）经 `BorderCoastalDefense/scripts/sync-assistant.mjs` 同步到其 `public/`（`predev` / `prebuild` 钩子自动执行）——**frontend 业务代码变更后须重跑 lib 构建**，宿主才会拿到新 SDK。宿主的 `vite.config.ts` 同样把 `/v1` 与 `/api`（`ws: true`）反代到 `:8000`。
- **宿主独占 token 生命周期**：embed 形态无登录页，认证由宿主 `silentAuth` 状态机持有（静默认证 → `postMessage setToken` 注入 SDK → access 到期前 120s 旋转刷新）；宿主在 SDK 构造**之前**删除 `localStorage['v3_refresh_token']`，防止与 SDK 自带的 `tryAutoLogin` 并发旋转互相作废 refresh token。
- **并行开发**：backend / operator / frontend / BorderCoastalDefense / admin 是独立进程，分别 `cd backend && uv run fastapi dev`（:8000，**无热重载——改代码后须手动重启**）、`cd operator && uv run fastapi dev --port 8005`（算子服务）、`cd frontend && npm run dev`（:5173 SPA demo）、`cd BorderCoastalDefense && npm run dev`（:5174 宿主页，须先完成上述 SDK 构建同步）、`cd admin && pnpm dev:ele`（:5777 运维管理平台，依赖 backend :8000 在线）。AI 协同作战全链路须 backend + operator + redis/mysql/milvus 同时在线。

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
- **SDK `apiUrl` 只能传完整 origin**：传 `''` 会被 truthy 判断忽略（落到 `localStorage` 旧值）；传 `'/'` 撞上 SDK fetch/SSE/WS 的裸字符串拼接产生 `//v1/x` 协议相对 URL 必败（axios 路径因内部归一反而正常，极易误诊）。宿主一律传 `window.location.origin`。
- **SDK 是模块级单例、`destroy()` 不彻底**：宿主页对助手只能整页 `location.reload()` 恢复，禁止运行期 destroy + 重建；任何 SDK 层故障只置状态显示降级横幅，不许白屏。
- **宿主挂载点须避开 transform/filter/perspective 祖先**：FAB 是 `position: fixed`，容器存在这些 CSS 会劫持 fixed 定位基准；`#assistant-root` 直接挂 `<body>` 下。
