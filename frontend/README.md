This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

所有修改尽量使用 async 代码；代码中原有正确的注释需保留。

## 项目定位

边海防智能助手 V3 的前端，Vue 3 + TypeScript + Vite 8 单包，**双形态构建**：

- **SPA 形态**（`vite dev` / `vite build`）：独立 demo 页，`dist-spa/`，用于本地调试
- **Library 形态**（`vite build --mode lib`）：UMD bundle `dist/defense-assistant.{js,css}`，供宿主平台 `<script>` 引入并 `new DefenseAssistant(opts)`

两个入口共享 `src/` 全部业务代码，区别仅在顶层装配：

| 入口 | 装配 | 渲染目标 |
|---|---|---|
| `src/app/main.ts` | `App.vue` 全屏 Panel（无 FAB） | `#app` |
| `src/app/embed.ts` | `DefenseAssistant` 类 → 自建容器 + FAB + Panel | 调用方传入的 mount（默认 `body`） |

## 模块化架构（镜像 backend 布局，先读这段再改代码）

```
src/
├── app/           # 装配壳（对应 backend main.py；可 import 一切，无人 import 它）
│   ├── main.ts / embed.ts / App.vue    # 双形态入口
│   ├── bootstrap.ts                     # bootstrapApp() 统一装配序（见下）
│   ├── types.ts / composables/useEmbedChannel.ts
│   └── components/{Panel,Sidebar,Fab}.vue
├── core/          # 跨切面（对应 app/core；禁止 import modules|app —— 架构测试守护）
│   ├── config.ts          # ★ .env → config 单例（见下方配置表）
│   ├── auth-context.ts    # ★ AuthContext 函数接口 + setAuthContext 注册制（依赖倒置，打断 auth↔client 环）
│   ├── notify.ts          # ★ Notifier 接口 + registerNotifier + 本地浮窗兜底
│   ├── http/{client,sse}.ts  # axios 单例 + SSE（token/threadId/401 全走 auth-context）
│   ├── errors/apiError.ts / utils/download.ts
│   └── stores/{settings,ui,sidebar}.ts   # 运行时可变设置 / 全局视图切换 / 侧边栏配置
│       # sidebar（需求十九动态化）：DEFAULT_SIDEBAR 预设 + SIDEBAR_ICON_OPTIONS 36 emoji
│       # + GET/PUT /v1/auth/me/sidebar。下沉 core 因编辑面板在 modules/knowledge/workspace
│       # 而渲染方在 app/components/Sidebar.vue（架构规则④：跨 app|modules 共享须进 core）。
│       # ui（需求二十三扩展）：除 activeView 外持有 panelMaximized / sidebarCollapsed——
│       # 自 Panel.vue 下沉（执行方 modules/chat 的 ui_action 消费与持有方 app/Panel.vue
│       # 跨树，同规则④）；几何逻辑（savedGeometry/panelStyle）留组件由 watch 驱动。
│       # sidebarCollapsed 例外持久化（其余视图态刷新即回默认）：初值吃 settings 的
│       # v3_settings（新用户/脏数据默认折叠，toggle 即落盘保持最后选择；设备级，
│       # 与 sidebarWidth 同语义——照 primaryColor「持久化载体在 core settings + 联动方
│       # 调 action」范式）。
└── modules/       # 业务域（跨树零 import —— 架构测试守护）
    ├── auth/               # api.ts store.ts jwt.ts types.ts（登录页已删：固定账号自动登录形态）
    ├── chat/               # api/{chat,voice,history}.ts store.ts types.ts imageStore.ts
    │   │                   # components/{ChatView,MessageList,MessageItem,InputBar,...}.vue
    │   │                   # composables/{useVoice,useScreenshot,useMarkdown,useFileUpload}.ts
    │   └── history/        # ★ 子模块：会话历史检索（store + HistorySearchPanel，镜像 backend app/chat/history/）
    ├── knowledge/          # ★ 知识库域（api.ts + types.ts = 兄弟共享端点上移父模块）
    │   ├── workspace/      # ★ 子模块：用户空间（store + WorkspacePanel 等 11 组件；
    │   │                   #   TabBar 四 tab：knowledge 知识库 CRUD / shortcuts 快捷访问
    │   │                   #   （ShortcutsPanel：侧边栏折叠菜单配置编辑器——分组/选项/emoji 图标
    │   │                   #   增删改，读写 core sidebar store，PUT 成功侧边栏立即生效）/
    │   │                   #   preferences 用户偏好画像（PreferencesPanel：展示/编辑/应用，
    │   │                   #   GET/PUT /v1/user-preferences，md 渲染用组件内 html:false 实例
    │   │                   #   ——用户可编辑文本禁 HTML）/ models 模型用量。
    │   │                   #   ★ preferences/models 两 tab 入口已按需求隐藏（代码保留，
    │   │                   #   恢复 = TabBar.vue 的 tabs 数组解注释））
    │   └── document/       # ★ 子模块：解析/上传弹窗（store + DocumentDialog 等）
    ├── settings/           # SettingsPanel/Toggle
    │   └── theme/          # ★ 子模块：外观主题（schema/color/integrity/api/store + ThemePanel）
    └── notifications/      # api/stream/store/types + notify-impl.ts（增强通知注册进 core/notify）
```

### 依赖规则（`test/core/architecture.test.ts` 守护，改坏会红）

1. `modules/**` → `core/**`：✓ 永远合法
2. 子模块 → 祖先链：✓（`chat/history` → `chat`；`knowledge/workspace` → `knowledge/api`）
3. 父模块 → 自身子模块（组合）：✓（`settings/SettingsPanel` → `settings/theme/ThemePanel`）
4. **跨树（兄弟/非祖先）：✗**（`chat` ✗ `knowledge`、`knowledge/workspace` ✗ `knowledge/document`；兄弟共享端点上移父模块）
5. `core/**` ✗ `modules|app`（core 需要业务能力时走依赖倒置：auth-context / notify 注册制）
6. `@/app` 仅 app 自身可 import

**跨树协作统一走 app 胶水**（事件上行 / 回调下行）：InputBar 打开解析弹窗走 props `onOpenParser`，ChatView 透传，Panel.vue 接线 `() => documentDialog.openDialog('parse')`（见 Panel.vue 的 `currentViewProps`）。

**模块根 index.ts**：每模块导出公共面（store hook + 主组件 + 类型），app 与消费方优先从模块根 import。

### 装配序（`app/bootstrap.ts::bootstrapApp`，SPA/embed 共用）

`bootstrapApp(opts)` 须在 **setup 顶层同步调用**（子组件 Panel 的 onMounted 早于父组件，auth-context 注册必须先于其网络请求）：
① settings 应用（baseURL 优先级：embed opts > localStorage > config）→ ② `installAuthContext` → ③ `installNotifications`（增强通知）→ ④ `installSessionWatcher`（watch `isAuthed` 翻转：true→拉主题+chat.initPersistence（幂等护栏）；false→重置主题。覆盖登录/登出/401/多 tab 全路径，auth store 因此零跨域依赖）→ ⑤ embed 注入（primaryColor / token）→ ⑥ `tryAutoLogin`（refresh 续期，失败后固定账号 `autoLogin()`，fire-and-forget）

### 统一配置入口（`core/config.ts`，镜像 backend pydantic-settings）

`.env`（gitignore）+ `.env.example`（9 变量中文注释）→ `config: Readonly<AppConfig>` 模块加载时解析一次。**DEV 非法值 throw（启动即失败）/ PROD+TEST warn + 回退默认**；测试见 `test/core/config.test.ts`：

| 变量 | 默认 | 说明 |
|---|---|---|
| `VITE_API_URL` | `''` | API 基地址，空 = 同源（vite proxy） |
| `VITE_DEBUG_MODE` | `false` | 调试日志 |
| `VITE_CHAT_HISTORY_ENABLED` | `true` | 聊天历史持久化初始值 |
| `VITE_CHAT_HISTORY_RETENTION_DAYS` | `7` | 保留天数 [0,365] |
| `VITE_UPLOAD_MAX_IMAGE_MB` | `10` | 图片上限 [1,100] |
| `VITE_UPLOAD_MAX_DOC_MB` | `50` | 文档上限 [1,500] |
| `VITE_SSE_TIMEOUT_MS` | `60000` | SSE 超时 [1000,600000] |
| `VITE_AUTO_LOGIN_USERNAME` | `''` | 自动登录账号（VITE_ 前缀打进 bundle，仅限演示环境） |
| `VITE_AUTO_LOGIN_PASSWORD` | `''` | 自动登录密码；两变量空 = 功能关闭 |

「编译期配置（.env）vs 运行期状态（embed opts / localStorage / UI）」二分：运行时可变项走 `core/stores/settings`，初始值吃 `config.*`。

## 常用命令

```bash
npm install              # 安装依赖
npm run dev              # SPA 开发：http://localhost:5173（/v1 与 /api 反代到 backend :8000）
npm run build            # SPA 生产构建 → dist-spa/
npm run build -- --mode lib   # UMD 库构建 → dist/defense-assistant.{js,css}
npm run preview          # 预览 dist-spa 构建
npm run test             # vitest 单次跑（test/ 目录下所有 *.test.ts）
npm run test:watch       # vitest watch 模式
```

无 lint 脚本。类型检查：`npx vue-tsc --noEmit -p tsconfig.app.json --ignoreDeprecations 6.0`（`baseUrl` 在 TS 7.0+ 已过时，需加 `--ignoreDeprecations 6.0`；因此 `npm run build` 内置的 `vue-tsc -b` 会报 TS5101，用本命令替代跑类型后再 `npx vite build`）。`noUnusedLocals` / `noUnusedParameters` / `erasableSyntaxOnly` 全开——未用变量或参数属性会 build 失败。

**测试**（vitest + jsdom + @vue/test-utils）：`test/` 目录结构镜像 `src/`（`test/core/`、`test/modules/<域>/`），`vitest.config.ts` include `test/**/*.test.ts`；测试文件用 `@/...` 绝对 import。`tsconfig.app.json` 只 include `src/**`，vue-tsc 不检查测试文件。**架构守护**：`test/core/architecture.test.ts` 扫描全 src 断言依赖规则（跨树 / core 纯净 / 旧前缀禁用 / @/app 私有 / HMR 保留）——改动模块结构前先读它。

## 与后端的契约

后端把 LangChain Agent 包装成 **OpenAI 标准 `/v1/chat/completions`**（详见上级 `backend/CLAUDE.md`），前端按 OpenAI SDK 协议对接。

- **反代规则**（`vite.config.ts`）：`/v1` 与 `/api` 都反代到 `http://localhost:8000`。chat 走 `/v1/...`，voice 走 `/api/v3/...`，knowledge 走 `/v1/mineru_rag/*`，notifications 走 `/v1/notifications/*`
- **认证**：JWT Bearer。`core/http/client.ts` 请求拦截器经 `getAuthContext().getAccessToken()` 取 token（跳过 `/v1/auth/login` 与 `/v1/auth/refresh`）；SSE 路径在 `core/http/sse.ts` 同样注入。401 → `getAuthContext().onUnauthorized()`（app/bootstrap 注册的真实实现 = setLastAuthError + clearAuth + **自动重登恰一次**，见「认证状态机」）。access token 内存态，refresh token 持久化到 `localStorage['v3_refresh_token']`
- **多轮 thread_id**：`X-Thread-Id` header，值 = `supervisor-consult`（`auth store SUPERVISOR_THREAD_ID` 常量——主控值班员对话 thread，与 backend `app/agent/main.py::SUPERVISOR_CONSULT_THREAD_ID` 同值跨项目同步，和调度变体 supervisor-timer 彻底分离互不读写；backend 研判链每轮把研判结论问答对回写进本 thread，值班员对话可直接引用；未登录 threadId 仍为空，`threadIdOrThrow` 抛 ApiError）。注入点 `modules/chat/api/chat.ts`。持久化 namespace `v3_chat_supervisor-consult`，IndexedDB 图片前缀 `img_supervisor-consult_`
- **错误格式**：`/v1/auth/*` 返 `{"detail":{code,message}}`；`/v1/chat/*` 返 OpenAI `{"error":{...}}`；`core/errors/apiError.ts::fromAxiosError` 标准化为 `ApiError` 子类

## 架构要点

### 认证状态机（`modules/auth/` + `app/App.vue`）

**两步登录 UI 已删（LoginView 退役），固定账号自动登录演示形态**：凭据 `.env` 的 `VITE_AUTO_LOGIN_USERNAME/PASSWORD`（VITE_ 前缀会打进 bundle，仅限演示环境）→ 启动 `tryAutoLogin()`：isAuthed 已真（embed token 注入优先，注入成功即跳过）直接返回；否则 refresh 续期，失败/无 refresh 后 `auth.autoLogin()`（Step1 login(identifier) → `enterprises[0]` 多企业取第一家 → Step2 loginEnterprise → applyTokens）。**401 自动重登恰一次**：`onUnauthorized` 清态后 fire-and-forget `autoLogin()`；失败不自动重试（login 族端点限流 20 次/分钟防 429 风暴），落 `AutoLoginGate` 错误态人工点「重试」。未登录态由 `app/components/AutoLoginGate.vue` 门组件渲染（pending 全屏 loading / 失败错误 + 重试按钮；`autoLoginError` 与 `lastAuthError` 分离——后者被 App.vue watch 消费即清零，门组件需常驻错误）。登出按钮随登录页删除；多 tab storage watch 防御性保留。auth store **零跨域依赖**（主题加载/重置、聊天历史初始化全部由 `installSessionWatcher` 的 isAuthed 翻转接管）。单测 `test/modules/auth/store.test.ts`。

### 通知网关（`core/notify.ts` 接口 + `modules/notifications/notify-impl.ts` 增强）

`useNotify()` 是唯一消费入口（13+ 消费方）。默认实现 = 纯本地 ElNotification（无 Pinia 依赖，测试安全）；`installNotifications()` 在装配期注册增强实现：登录态 POST `/v1/notifications` 落库 → 201 响应立即喂 `store._onPush` 零延迟显示 → SSE 推回同 id 时 `_seenIds` 去重；失败/未登录兜底本地浮窗。三层防御（POST 即显 / SSE 实时 / 60s 周期增量补漏）见 `modules/notifications/store.ts` 头注释。

**弹出协议（displayed_at 真相源，修「一次性弹出全部历史」bug）**：后端 `notifications.displayed_at` 记录首次 toast 弹出时间，前端 toast 弹出 / 面板打开时列表可见均视为已触达 → `_reportDisplayed` 乐观置本地字段 + `POST /displayed` 批量落库（fire-and-forget，失败仅 warn——幂等重弹优于漏弹）。登录 catch-up `_popPending(true)`（`_catchupDone` 每会话一次守卫，disconnect 重置；SSE onError 降级路径也补一次）：`GET /pending-popups?include_severe_undismissed=true&limit=5` 弹 SEVERE 未人工处理重弹 + 从未弹过的，limit 5 防轰炸。`refreshIncremental` 只对 `displayed_at IS NULL` 的新条目弹 toast（历史弹过的只进列表——根因修复：降级循环无 since_id 全量拉回时空 `_seenIds` 曾让历史全变「新鲜」）。登出 `_closeAllToasts(true)` 抑制 severe toast 的 onClose markRead（token 已失效必败；自动关闭≠人工处理，保持 unread 下次登录重弹）。会话级 toast 幂等 `_toastedIds`：`_showToast` 内存集合保证本会话每条至多弹一次——防「POST 201 即显 × 登录 catch-up」在后端 displayed 上报落库前的毫秒竞态双弹；`disconnect` 清空（SEVERE 跨会话重弹不受影响）。单测 `test/modules/notifications/store.test.ts`。

**code 标签协议（需求十五命名治理）**：通知业务码命名规范 `域.动作.结果`；消息中心标签字典单一真相源 `modules/notifications/codeLabels.ts`（`codeToLabel` 未映射兜底原样显示，组件层 `:title` 保留原码可诊断）。新增 useNotify 调用**必须传 code 并同步字典**——漂移守护测试 `test/modules/notifications/codeLabels.test.ts` 扫描 src 全部静态码断言已翻译，漏传会红；`notify-impl.ts` 对漏传 code 的调用 DEV 下 console.warn（落库 `*.unknown` 即时暴露）。

### SSE 流式（`core/http/sse.ts`）

- **不用 EventSource**（为了能主动 abort）：fetch + ReadableStream + AbortController，超时 `config.sseTimeoutMs`
- 泛型 `streamChat<T>`：chunk 类型由调用方实例化（core 不依赖业务域）
- 错误标准化：网络断 → `NetworkError`；超时 → `TimeoutError`；init 401 → auth-context + 抛 `ApiError`

### 聊天持久化（`modules/chat/store.ts` + `imageStore.ts`）

文本 `localStorage['v3_chat_<user_id>']` 按 ts 过期清理（开关/天数初始值吃 config）；图片 IndexedDB `v3_chat_db.images`；防抖 800ms + unmount flush。

### embed channel（`app/composables/useEmbedChannel.ts`）

宿主页与 SDK `window.postMessage` 通信：宿主→助手 `open/close/send/setTenant/setToken`；助手→宿主 `ready/panelToggled/messageReceived/error`。`setToken` 兼容 string 与 `TokenOut`；`installEmbedChannel()` 有 `_installed` 守卫。

### 主题（`modules/settings/theme/`）

schema 54 字段（`schema.ts`），`applyTheme()` 写 `:root` 的 `--ba-*` CSS 变量；组件一律消费 `var(--ba-*)`，禁止硬编码颜色（「跨主题恒定」场景除外，需注释）。`theme.setPrimaryColor()` 链式调 `core settings.setPrimaryColor`（持久化载体在 core settings store，v3_settings JSON 兼容）。视觉令牌静态默认值在 `styles/tokens.scss`；hljs 按 page.bg 亮度切 github/github-dark（`syncCodeTheme`）。markdown 安全：`useMarkdown.ts` 禁用 HTML 输入、强制 `target=_blank rel=noopener`。

### Tool 徽章协议（`modules/chat/`）

assistant 消息 ThinkingBlock 折叠框 body 上部渲染工具调用状态（振荡字符 + 中文 label；迁自气泡顶部，随折叠框展开/折叠）。后端经 OpenAI chunk 自定义字段 **`delta.tool_status`** 推送（必须放 delta 内）；`run_id` 索引并行 tool；`MAX_TOOL_HISTORY=20` 截断；中断兜底 `finalizeInterruptedToolStatus`（abort→「已取消」绿✓ / 异常→「中断」红✗）；持久化过滤 start 态。视觉细节见 `ToolStatusBadge.vue`。

**ui_action 消费协议（需求二十三）**：后端 main agent 的 `ui_*` 工具成功后经 **`delta.ui_action`** 带外帧下发（`{action, view?}`，action = open_panel/close_panel/toggle_maximize/minimize_panel/toggle_sidebar）；chat store `onStreamChunk` 分支调 `_execUiAction` 白名单执行真实面板操作（open_panel→`ui.setView(view)` 校验白名单 / close_panel→`ui.setView('chat')` / toggle_maximize→`ui.toggleMaximize()` / minimize_panel→`settings.setPanelOpen(false)` / toggle_sidebar→`ui.toggleSidebar()`），未知 action console.warn 向前兼容 no-op。**不写 msg 任何字段**（不进消息文本、不持久化）。单测 `test/modules/chat/store.uiAction.test.ts` + `test/core/stores/ui.test.ts`。

### 思考过程折叠协议（`modules/chat/`）

assistant 气泡内正文之上渲染 `ThinkingBlock.vue` 折叠区（内部 body 上部含 tool 徽章堆叠），消费 OpenAI chunk 自定义字段 **`delta.thinking`**（后端 `app/chat/service.py` 推送，flag `CHAT_THINKING_STREAM_ENABLED`）。挂载条件（MessageItem `showThinking` computed）：`status==='streaming'`（发送瞬间 assistant 占位即挂载空折叠框作 loading 指示）|| thinkingHistory || thinking || toolHistory（持久化，刷新后折叠态可展开回看徽章）；纯 content 流（flag off）结束即消失不留痕。store `onStreamChunk` 消费优先级：**thinking 分支最先**（同帧双发 content+thinking 时消费 thinking 后 return，忽略 content 防双显）> tool_status > content。三信号：① 非空 string → 追加进 `msg.thinking`（首帧记录 `thinkingStartTs` 用时起点，后续不覆盖）；② `''` → 当前段归档进 `msg.thinkingHistory`（一段=一次工具调用轮的原因说明；该信号与 tool_status **同帧**，归档后须继续走 tool_status 分支，不能 return 吞掉状态帧）；③ `null` → 搬家=**双写**：最终轮文本归档进 thinkingHistory（折叠区保留完整生成过程，不从折叠区移除）+ `msg.content = thinking + content`（content 仅在后端 8192 预算耗尽省略 thinking 字段时累积过文本，拼接即完整正文）+ `thinkingDone=true` + 计算 `thinkingElapsedMs`。中断兜底：abort/异常时未归档的 thinking 收进 thinkingHistory + `thinkingDone=true` + elapsed 按中断时刻计算（折叠区保留已生成思考）。标题状态机：流式中「正在思考」（三点振荡）；完成后「已思考（用时 N 秒）」（`Math.max(1, Math.round(ms/1000))`，elapsedMs 缺失防御性仅显「已思考」）。展开逻辑：流式中自动展开实时显示（发送瞬间空折叠框即挂载），thinkingDone 后自动折叠，用户点击可手动覆盖（`userToggled` 组件 local state 不进 store）。当前段渲染走**打字机平滑**（ThinkingBlock 组件层：`displayed` ref 以 30ms/2 字追赶 `msg.thinking` 目标文本，落后 >60 字自适应加速；缓冲清零时 `startsWith` 检测重置；watch `immediate` 覆盖挂载时已有内容；不受 prefers-reduced-motion 影响——内容呈现节奏非装饰动画；store 数据流不变）——防短句 + 快输出时整句瞬间出现无流式感。streaming 占位期（首 chunk 前）气泡**照常挂载**，空折叠框即 loading 指示（旧 TypingIndicator 占位机制已随需求移除，组件文件已删）。thinking **不持久化**（ChatMessage 的 thinking* 字段不进 localStorage / 后端 DTO），刷新后历史消息折叠框仅靠 toolHistory 维持（无思考分段）。流式贴底滚动（MessageList 流式 watch）用 `scrollToBottomInstant`（'instant' 绕过容器 CSS smooth——平滑动画追赶过期 scrollHeight 快照导致新文字被输入框挡住）；监听源含 content / toolHistory / thinking / thinkingHistory。单测 `test/modules/chat/store.thinking.test.ts`。

## 约定

- **路径别名**：`@/*` → `src/*`（tsconfig + vite.config 都配）
- **自动导入**：unplugin-auto-import（vue/pinia）+ unplugin-vue-components（Element Plus）。`src/types/auto-imports.d.ts` / `components.d.ts` 插件生成，**不要手改**
- **不引 vue-router**：视图切换用 `core/stores/ui.ts` 的 activeView + `v-if`，保持 SPA 与 embed 对称
- **库模式 external**：lib 构建只 external `['vue']`，element-plus 打进 bundle；UMD 全局名 `DefenseAssistant`
- **构建产物**：`dist/`（lib ~1.8MB js）与 `dist-spa/` 都在 `.gitignore`

## 已知历史包袱（修改时留意）

- `app/components/Panel.vue` 的 `const h = parseFloat(panelStyle.height)` 是死代码（vue-tsc 报 unused），已与团队约定忽略
- `core/stores/settings.ts` 的 `token` 字段保留兼容（部分 embed 旧调用方仍读 settings.token），但 client.ts 不消费——token 流转统一走 auth store
- 冗余依赖：`vue-router` 与 `vue-virtual-scroller` 在 `package.json` 中但业务代码不使用。`package.json` 写 `vue-router: ^5.2.0`，但 Vue 3 官方稳定主版本是 4.x——清理前先 `npm ls vue-router` 核对
