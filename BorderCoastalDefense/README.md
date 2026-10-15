# 边海防智能指控平台（BorderCoastalDefense）

边海防指控平台演示主页（Vue 3 + TypeScript + Element Plus，军事深蓝风格），并通过 UMD 库形态把 `frontend` 智能助手嵌入本页——页面上只出现 **FAB 悬浮球**，点击展开助手面板。不引入 frontend 的 SPA 演示页与登录页。

## 启动顺序

```bash
# 1. 后端（:8000，无热重载——改代码后须手动重启）
cd backend && uv run fastapi dev

# 2. frontend 构建一次 UMD 库产物（frontend 代码变更后重跑）
cd frontend && npm run build -- --mode lib

# 3. 本项目（:5174；predev 钩子自动执行 sync 同步 SDK 产物）
cd BorderCoastalDefense && npm install && npm run dev
```

首次使用请复制 `.env.example` 为 `.env.development`（或直接使用已内置的演示配置：`admin / admin123`，**仅限本地演示，禁止用于生产**）。

其他命令：

```bash
npm run sync:assistant   # 手动重跑 SDK 产物同步（scripts/sync-assistant.mjs）
npm run typecheck        # vue-tsc 类型检查
npm run build            # 生产构建（prebuild 自动 sync）
```

## 嵌入方式详解（frontend → 本页）

frontend 是 Vue 3 单包双形态项目：SPA 形态（独立 demo）与 **Library 形态**（`vite build --mode lib` 产出 UMD bundle）。本页采用 Library 形态，整体链路如下。

### 1. 产物与同步（scripts/sync-assistant.mjs）

lib 构建产物（`frontend/dist/`）经零依赖 Node 脚本同步到 `public/`：

| 产物 | 去向 | 说明 |
|---|---|---|
| `defense-assistant.js`（~1.8MB） | `public/assistant/` | UMD bundle，**仅 external vue**（要求全局 `Vue` 存在）；内含全量 Element Plus、Pinia、业务代码 |
| `defense-assistant{2,3,...}.css` 中**字节数最大者**（~453KB） | `public/assistant/defense-assistant.css` | 主样式 = 全量 EP css + 主题 + SFC scoped。前端重建后数字后缀会漂移，脚本按字节数自动识别并**规范化重命名** |
| 其余 ~1KB 小 css | `public/` 根 | hljs 代码高亮浅/深主题。SDK 运行时会以**根绝对路径** `/defense-assistant.css` 自动 `<link>` 注入，故必须放在根 |
| `vue.global.prod.js` | `public/assistant/` | 从本项目 `node_modules/vue/dist/` 拷贝（版本与 frontend 同 minor 对齐，内网无需 CDN） |

### 2. 运行时加载时序（src/assistant/loader.ts）

SDK 类暴露为 UMD 全局名双写形态：`new window.DefenseAssistant.DefenseAssistant(opts)`（或 `window.DefenseAssistant` 直接是构造函数，loader 做了解包防御）。加载严格按序：

```
注入 process shim（window.process = { env: { NODE_ENV:'production' } }，见下方备注）
  → 注入 vue.global.prod.js（window.Vue 就绪）
  → 注入 defense-assistant.js（此刻仅定义类，无副作用）
  → <link> 主样式 → 注入宿主样式还原层（见 §5）
  → 注册 ready 监听（必须先于 new：ready 随构造同步 postMessage，且 message 事件异步派发）
  → new DefenseAssistant({ apiUrl:'/', tenant, primaryColor, mount:'#assistant-root' })
  → await ready → handle 就绪
```

> **process shim 备注**：SDK bundle 内嵌的依赖（pinia / element-plus 等）在产物里保留了裸 `process.env.NODE_ENV` 引用。frontend 的 lib 构建已通过顶层 `define` 替换根因修复，但宿主侧 shim 作为双保险保留——防未来依赖更新再次引入 Node 全局引用时，SDK 在浏览器当场 `ReferenceError` 且 UMD 全局名赋值中断（表现为 FAB 不出现 + 顶部「智能助手加载失败」横幅）。

`mount: '#assistant-root'` 是 `main.ts` 动态创建并直接挂在 `<body>` 下的空 div——FAB 是 `position: fixed`，**挂载容器若存在 transform/filter/perspective 祖先，fixed 定位基准会被劫持**，故必须避开。

### 3. 强制同源与 `apiUrl` 陷阱

SDK 的 axios 全部请求走 `settings.apiUrl + /v1/*`，语音 WebSocket 走 `/api/v3/voice/session`。本项目 `vite.config.ts` 把 `/v1` 与 `/api`（`ws: true`）反代到 `http://localhost:8000`，与 frontend 开发配置同构。

**`apiUrl` 传 `window.location.origin` 是刻意选择**：SDK 对 `opts.apiUrl` 做 truthy 判断（`if (opts.apiUrl)`），传 `''` 会被完全忽略、实际落到 `localStorage['v3_settings']` 里持久化的旧地址；而传 `'/'` 会撞上 SDK 的 fetch/SSE/WS **裸字符串拼接**（`baseURL + '/v1/x'` → `//v1/x` 被浏览器解析为协议相对 URL，请求必败、表现为「网络异常，请检查连接」；axios 路径因内部 `combineURLs` 归一而正常，极易误诊）。origin 对 axios（内部归一）/ fetch（直接拼接）/ WS（`http→ws` 替换）三路皆正确，且每次构造覆盖持久化旧值、自愈漂移。（SDK 侧三处裸拼已同步修复并走 `resolveApiUrl` 归一，见 frontend `core/http/client.ts`。）

### 4. 认证与 token 生命周期（src/auth/，宿主独占）

embed 组件树只有 Fab + Panel，**天然没有登录页**；但未认证时 SDK 对 401 静默、无运行期自愈，所以 token 生命周期必须由宿主持有：

- **静默认证**（`silentAuth.ts` 状态机）：两步登录（`/v1/auth/login` → 按 `.env` 企业名匹配 → `/v1/auth/login/enterprise` 拿完整 `TokenOut`），主页加载即自动完成，全程无感。
- **注入**：登录成功 → `postMessage({source:'host', type:'setToken', payload: TokenOut})`（直嵌形态 `window.parent === window`，宿主给自己发消息即进入 SDK channel）。SDK 收到后 `applyTokens + fetchMe + initPersistence`。
- **提前刷新**：access 到期前 120s（可配）自动 `/v1/auth/refresh`（**旋转式**：旧 refresh token 用一次即作废）。三重触发兜底后台标签页节流：到期定时器 / `visibilitychange` 回前台 / 60s 巡检；并发由单飞锁约束。每次刷新成功都重发 `setToken`，SDK 永远持有新鲜 access。
- **旋转冲突防线**：SDK 自带的 `tryAutoLogin` 会读同源 `localStorage['v3_refresh_token']` 自行 refresh，与宿主并发旋转会互相作废——宿主在 SDK 构造**之前**删除该 key，独占凭证循环。
- **失败语义**：凭据 4xx → 熔断（`authFailed`，横幅 + 人工重试）；后端不可达 → `backendDown`，30s `/health` 轮询自动恢复重登；refresh 401 → 全量重登（连续 3 次熔断）；refresh 网络错 → 保留旧 token 指数退避（1/2/4…30s + jitter）。

### 5. 样式还原层（src/styles/sdk-override.css）

SDK 主样式**不是纯 scoped**，含全局层：`html,body,#app` 深色底、`html:root`（特异性 0-1-1）整套 `--el-*` 深色映射、全局 4px 滚动条。loader 在主样式 `<link>` 之后动态注入还原层（同特异性，后加载者赢），把 body 背景/字体/`--el-*` 关键变量还原为本平台 `--bcd-*` 色板。EP 弹层 z-index（100000+）被 SDK 接管属已知项，恰好保证弹层在面板（99998）之上，不干预。

### 6. 单例纪律与故障恢复

SDK 内部存在模块级共享单例（axios 实例、auth-context 注册表、IndexedDB 连接、channel `_installed` 守卫），二次 `new` 会互踩；`destroy()` 不彻底（不注销 message 监听、单例残留）。因此：

- loader **单例幂等**：全页仅构造一次，加载中共享同一 Promise；
- 任何 SDK 层故障（脚本加载失败 / ready 超时 / 全局名形态漂移）的恢复手段一律是 **`location.reload()` 整页刷新**，禁止运行期 destroy + 重建；
- 主页永不因助手故障白屏：失败只置状态，由顶栏降级横幅呈现。

### 7. 共存约定

- **z-index 阶梯**：页面元素 ≤ 100 < Panel 99998 < FAB 99999 < EP overlay 100000+ < toast 100002；
- **localStorage 前缀**：SDK 家族 `v3_*`（其聊天清理会遍历删除 `v3_chat_*`），宿主自有 key 一律 `bcd_` 前缀防撞车；
- **快捷键**：Panel 的 Ctrl+B/F/1-5/ESC 经焦点门控分发，焦点在主页时不被面板误吞（已知边界：隐藏面板按 Tab 仍可能聚焦进去，SDK 侧设计如此）。

## AI 协同作战（1Hz 航迹 → 研判 → 三通道态势）

本页既是智能助手宿主，也是**指控平台模拟器 + 态势大屏**（与 backend `app/agent/tracks|subagent/maritime` 链路对齐）。入口：主页「AI 协同作战」控制条 →「启动协同模拟」。

**链路**：剧本状态机（`src/api/tracks.ts`，1s/次 POST `/api/v3/tracks/publish`，payload 为 `UpstreamEventStream`——`{batch_timestamp, targets:[{timestamp,target_id,name,type,iff,rcs,position,motion,domain}]}`，**剧本只推原始航迹、无预打标签**（几何判定全在 operator），token 每秒现取 `silentAuth.currentToken`）→ backend 时间窗 Registry → 海防研判 StateGraph（30s 定时节拍、近端有推送才跑；Send 并行直调 operator :8005 确定性规则算子——D-S 证据融合意图 / C1-C4 加权威胁（threat_index 0-1）/ 态势综合）→ 海防智能体 LLM 产文案并判 P0/P1/P2 → **每轮必推卡** → WS `/api/v3/situation/stream`（`src/api/situationWs.ts`，30s 上行 ping / 断线 5s 重连）→ store（`src/store/situation.ts` 模块级 reactive 单例）三通道渲染：

| 通道 | 触发 | 渲染 |
|---|---|---|
| **P0** 中央警报卡 | 海防智能体分级 P0（准则：越核心禁区/hostile 且威胁指数 ≥0.75/攻击突防意图；智能体失败时规则兜底同阈值） | 页面中央**半屏大卡**（`min(50vw,1100px)` 宽、远距可读大字号、目标数据 8 列表格，`CardTargetTable.vue`）+ **全屏红色氛围光**（`bcd-alarm-glow`，z-index 89 与卡同频脉冲、不拦截交互）+ **人工关闭**，卡头显示态势 id，`处置方案`/`关闭` 按钮 + ElNotification |
| **P1** 研判看板 | 海防智能体分级 P1（威胁指数 ≥0.60/机动突变/TCPA<300s 紧迫抵近） | **黄色提示卡（10s 自动隐藏，无按钮）** + `AlertTimeline` 增量流水（每条右侧带处置方案按钮：生成/生成中/显示/重新生成四态） |
| **P2** 静默刷新 | 30s 心跳保底 | `TargetTable` / `SituationMap` 数据面刷新（值班员点击才展开） |

**P0 处置方案链路**：每张研判卡片带态势 id（**1~999 纯数字**，backend `situation_cards` 表落库，号池满 999 循环复用最旧槽位）。生成入口两处：P0 卡「处置方案」按钮、研判流水条目「生成处置方案」按钮（P0/P1 通用）——均弹**加宽确认对话框**（640px），内含两个可编辑输入：**处置建议 textarea**（预填系统研判建议——综合研判/高危目标/降级提示——作为初值，值班员增删改形成人工指令，≤500 字、可留空：空则按态势数据直接生成）与**处置约束 textarea**（预填军事规范文案+归档条，≤300 字、同样可编辑）→「确认下发」经 WS 上行 `coa_request`（含 `suggestion`/`constraints` 字段，后端防御性截断 500/300 字）→ backend 方案生成智能体（subagent `coa_agent`，两段式：operator `plan_generation` 规则算子产**四段底稿**（态势综述/逐目标策略与梯次分配/统一步调时间线/资源占用与审计）→ LLM 凭历次方案记忆按「值班员处置指令」段采纳体现、「值班员处置约束」段严格遵守润色定稿，禁止编造底稿之外的梯次或弹药数据）→ 方案经 WS 下行 `coa_result` 帧 → 蓝色**处置方案卡**（P0 卡下方同屏共显，含关联态势回显——数据由后端从 MySQL 组装，目标以 compact 表格展示）+ 回填库中同一态势记录；流水条目按钮转为「显示处置方案」（本次会话内可随时回看，数据缓存在前端 store）。对话入口同样可用：助手面板输入「给态势 \<id\> 生成处置方案」（主控 J 段路由，口头指令如「派艇前出查证，保持安全距离」经 `suggestion`、口头约束如「夜间不开探照灯」经 `constraints` 参数透传注入智能体）。

剧本（笛卡尔坐标，原点 = 指挥所 (121.62, 31.20)，x 东 y 北 km；speed m/s、1 kn=0.5144）：T-09 我方海巡巡逻艇（背景，8kn 巡逻）／T-17 主线（导弹快艇自 (9.5,-5) 航向 300°，**t≥40s 切 hostile + 40kn 高速突防**，约 75s 后突入 r10km 核心禁区，触发 P0）／T-21 渔船（30~45s RCS 降至 0.05 静默期，其余 0.8，P1 观察）。页面隐藏时剧本暂停（不推进 tick，防后端时间窗空洞）。

**运维注意**：后端研判 30s 一拍（operator 算子毫秒级确定性 + 每拍一轮海防智能体 LLM 约 12s），首卡在启动模拟后约 30-60s；研判矩阵同时进入主控记忆（thread `supervisor-auto`），可在助手面板直接追问「刚才 T-17 什么情况」；处置方案生成一轮约 10-60s（plan_generation 底稿 + 智能体 LLM 润色）。

## 已知限制（演示级，未修补）

- 语音功能需安全上下文（HTTPS 或 localhost；内网 http 下 `getUserMedia` 不可用），且语音 WS 的 token 走 URL query；
- 截图功能只截助手面板自身，不能截指控大屏；
- 面板拖拽/缩放仅支持鼠标事件（无触屏、无小屏响应式）；FAB 触屏可用——桌面指控平台场景可接受；
- postMessage `targetOrigin: '*'` 且 channel 无 origin 校验（内网演示可接受，公网部署需收敛）。

## 生产部署形态

`npm run build` 产物自包含（`dist/assistant/` 三件 + 根 hljs css）：nginx 静态 root + `/v1`、`/api`（WebSocket）反代到 uvicorn:8000 即可；同源部署下 `apiUrl:'/'` 语义零漂移。
