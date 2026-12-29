// app 装配层：SPA 与 embed 双形态共用的启动接线
//
// 职责（依赖倒置的「注册」侧）：
// - bootstrapApp：统一装配序（两入口共用，见函数内注释）
// - installAuthContext：把 auth store 适配器注册进 core/auth-context（core/http 消费）
// - installNotifications：把增强通知实现（落库 + SSE 去重）注册进 core/notify 网关
// - installSessionWatcher：监听 isAuthed 翻转，统一触发主题加载/重置 + 聊天历史初始化
//   （auth store 因此零跨域依赖：登录/登出/401/多 tab 同步全部经 isAuthed 翻转覆盖）
import { watch } from 'vue'
import { useAuthStore } from '@/modules/auth/store'
import { useChatStore } from '@/modules/chat/store'
import { useThemeStore } from '@/modules/settings/theme/store'
import { installNotifications } from '@/modules/notifications/bootstrap'
import { useSettingsStore } from '@/core/stores/settings'
import { useSidebarStore } from '@/core/stores/sidebar'
import { setAuthContext } from '@/core/auth-context'

export { installNotifications }

/**
 * 注册认证上下文适配器：core/http 经 auth-context 取 token / threadId / 401 处理。
 * 依赖倒置，打断 core → auth store 的静态依赖；须在任何网络请求前调用。
 */
export function installAuthContext(): void {
  const auth = useAuthStore()
  setAuthContext({
    getAccessToken: () => auth.accessToken,
    getThreadId: () => auth.threadId,
    isAuthed: () => auth.isAuthed,
    onUnauthorized: (msg) => {
      if (auth.accessToken) {
        auth.setLastAuthError(msg ?? '登录已失效，请重新登录')
        auth.clearAuth()
        // 登录页已删：401 清态后固定账号自动重登（恰一次；失败落门组件错误态
        // 人工重试，不自动重试——login 族端点限流 20 次/分钟防 429 风暴）
        void auth.autoLogin()
      }
    },
  })
}

/**
 * 会话翻转 watcher：
 * - false → true：拉用户主题偏好 + 侧边栏配置 + 聊天历史持久化初始化（幂等护栏防重复）
 * - true → false：重置默认主题（避免下个用户看到上个用户的主题）+ 侧边栏回预设
 *
 * 覆盖全部登入/登出路径：autoLogin 自动登录 / tryAutoLogin / embed setToken /
 * 401 拦截 / 多 tab storage 同步——都表现为 isAuthed 翻转。
 */
export function installSessionWatcher(): void {
  const auth = useAuthStore()
  const chat = useChatStore()
  const theme = useThemeStore()
  const sidebar = useSidebarStore()

  watch(
    () => auth.isAuthed,
    (authed) => {
      if (authed) {
        // 主题加载失败 fallback 默认，不阻塞登录（theme store 内部已兜底）
        void theme.loadThemeFromBackend()
        // 侧边栏配置：失败保持预设（store 内部已兜底），fire-and-forget
        void sidebar.loadFromServer()
        // sessionInitialized 幂等护栏：refresh / 多次 setToken 场景不重复拉取
        if (!chat.sessionInitialized) {
          void chat.initPersistence()
        }
      } else {
        theme.resetTheme()
        // 下个用户未登录期不残留上个用户的侧边栏
        sidebar.resetToDefault()
      }
    },
  )
}

/** 启动注入项（embed 宿主构造参数；SPA 传空对象） */
export interface AppBootOptions {
  apiUrl?: string
  tenant?: string
  primaryColor?: string
  token?: string
}

/**
 * 统一装配序（SPA 与 embed 双形态唯一入口，须在 Pinia 激活后、任何网络请求前调用）：
 * ① 运行时设置应用（baseURL 优先级：opts > localStorage 持久化值 > .env config）
 * ② 认证上下文注册（core/http 经它取 token / threadId / 401 处理）
 * ③ 增强通知注册（core/notify 网关替换为落库 + SSE 去重实现）
 * ④ 会话翻转 watcher（主题加载/重置 + 聊天历史初始化）
 * ④.5 登录页主题快照应用（localStorage 快照，早于未登录首帧 AutoLoginGate；embed 品牌色随后可覆盖）
 * ⑤ embed 专属注入（品牌色走 theme 体系；token 直注 auth store，无 refresh 过期需宿主重发）
 * ⑥ refresh 续期（fire-and-forget；成功后的主题/历史初始化由 ④ 的 watcher 接管）
 */
export function bootstrapApp(opts: AppBootOptions = {}): void {
  const settings = useSettingsStore()
  const auth = useAuthStore()
  const theme = useThemeStore()

  // ①
  if (opts.apiUrl) settings.setApiUrl(opts.apiUrl)
  if (opts.tenant) settings.setTenant(opts.tenant)
  settings.applyToClient()

  // ②③④
  installAuthContext()
  installNotifications()
  installSessionWatcher()

  // ④.5 登录页主题快照：同步应用（须早于未登录首帧 AutoLoginGate；tryAutoLogin 异步
  // 等不到）。embed primaryColor 在其后注入，宿主品牌色可覆盖快照——显式意图优先
  theme.initLoginTheme()

  // ⑤
  if (opts.primaryColor) theme.setPrimaryColor(opts.primaryColor)
  if (opts.token) {
    auth.applyTokens({
      access_token: opts.token,
      refresh_token: '',
      token_type: 'Bearer',
      expires_in: 1800,
      roles: [],
      scopes: [],
    })
  }

  // ⑥
  void auth.tryAutoLogin()
}
