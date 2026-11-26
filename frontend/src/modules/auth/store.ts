// 认证 store：token 管理 + 两步式登录 + 自动续期 + 多 tab 同步
// access token 内存态（XSS 暴露面最小），refresh token localStorage（7 天免重登）
import { defineStore, acceptHMRUpdate } from 'pinia'
import * as authApi from './api'
import { decodeJwt } from './jwt'
import type {
  TokenOut,
  EnterpriseBrief,
  LoginResponse,
  MeOut,
} from './types'

const REFRESH_KEY = 'v3_refresh_token'

/**
 * 主控值班员对话 thread（backend `app/agent/main.py::SUPERVISOR_CONSULT_THREAD_ID`
 * 同值跨项目同步）——与调度变体 supervisor-timer 分离；历轮研判结论经
 * situation_agent 回写注入本 thread，值班员对话可直接引用。
 * 跨项目无共享机制，须与 backend 侧字面量同步修改。
 */
export const SUPERVISOR_THREAD_ID = 'supervisor-consult'

interface AuthUser {
  user_id: number
  username: string
}

interface AuthEnterprise {
  id: number
  name: string
  slug: string
  role: string | null
}

interface AuthState {
  accessToken: string | null
  refreshToken: string | null
  accessExpiresAt: number  // 毫秒
  user: AuthUser | null
  enterprise: AuthEnterprise | null
  roles: string[]
  scopes: string[]
  // step1 → step2 中间态
  pendingEnterprises: EnterpriseBrief[]
  pendingIdentifier: string
  pendingPassword: string
  // 全局认证错误（用于 UI 全局 ElMessage 提示）
  lastAuthError: string | null
}

export const useAuthStore = defineStore('auth', {
  state: (): AuthState => ({
    accessToken: null,
    refreshToken: localStorage.getItem(REFRESH_KEY) || null,
    accessExpiresAt: 0,
    user: null,
    enterprise: null,
    roles: [],
    scopes: [],
    pendingEnterprises: [],
    pendingIdentifier: '',
    pendingPassword: '',
    lastAuthError: null,
  }),
  getters: {
    isAuthed: (s) => !!(s.accessToken && s.accessExpiresAt > Date.now()),
    /** 会话身份：主控值班员对话 thread=supervisor-consult（与调度变体 supervisor-timer 分离，研判结论经回写注入本 thread；header/持久化 namespace/历史 API 全链路同身位）；空表未登录 */
    threadId(s): string {
      const uid = s.user?.user_id
      return typeof uid === 'number' && Number.isFinite(uid) && uid > 0
        ? SUPERVISOR_THREAD_ID
        : ''
    },
  },
  actions: {
    /** Step 1: 验证密码拿企业列表 */
    async login(identifier: string, password: string): Promise<LoginResponse> {
      const resp = await authApi.login({ identifier, password })
      this.pendingEnterprises = resp.enterprises
      this.pendingIdentifier = identifier
      this.pendingPassword = password
      if (!resp.enterprises.length) {
        // 前端兜底；后端 /login 通常会直接拒绝无企业用户
        const err = new Error('no_enterprise') as Error & { code?: string }
        err.code = 'no_enterprise'
        throw err
      }
      return resp
    },

    /** Step 2: 选企业拿 token */
    async loginEnterprise(enterpriseId: number): Promise<void> {
      const tokenOut = await authApi.loginEnterprise({
        enterprise_id: enterpriseId,
        identifier: this.pendingIdentifier,
        password: this.pendingPassword,
        device_info: navigator.userAgent,
      })
      this.applyTokens(tokenOut, enterpriseId)
      // 清中间态（密码不留在内存）
      this.pendingEnterprises = []
      this.pendingPassword = ''
      // 主题加载由 app/bootstrap.ts::installSessionWatcher 监听 isAuthed 翻转统一触发
    },

    /** 启动时调用：有 refresh token 则续期，失败静默清理 */
    async tryAutoLogin(): Promise<void> {
      if (!this.refreshToken) return
      try {
        const tokenOut = await authApi.refresh({ refresh_token: this.refreshToken })
        this.applyTokens(tokenOut, undefined)
        // JWT payload 不含 username / enterprise_name，需单独拉 /me 补全显示字段
        // 失败仅 warn：access token 仍可调 API，UI fallback 显示「未命名」但不强制 logout
        await this.fetchMe()
      } catch {
        this.clearAuth()
      }
    },

    /** 拉取当前用户完整信息（含 enterprise_name 等 JWT 没有的字段），填充 store */
    async fetchMe(): Promise<void> {
      if (!this.accessToken) return
      try {
        const me: MeOut = await authApi.getMe()
        this.user = { user_id: me.user_id, username: me.username }
        this.enterprise = {
          id: me.enterprise_id,
          name: me.enterprise_name,
          // /me 不返 slug，保留空串（UI 仅消费 name）
          slug: '',
          role: me.roles[0]?.name ?? null,
        }
        // roles / scopes 以 /me 为准（后端 service.get_me 是最新真值，可能比 JWT 签发时刻更新）
        this.roles = me.roles.map(r => r.name)
        this.scopes = me.scopes
      } catch (e) {
        // 非致命：access token 仍有效，仅顶部 banner 显示信息缺失
        console.warn('[auth] fetchMe failed (non-fatal):', e)
      }
    },

    /** logout：通知后端 + 清本地（失败静默） */
    async logout(): Promise<void> {
      try {
        if (this.refreshToken) {
          await authApi.logout({ refresh_token: this.refreshToken })
        }
      } catch {
        // 后端失败不阻塞本地清理
      } finally {
        this.clearAuth()
      }
    },

    /** 仅清本地（401 拦截器 / 多 tab 同步调用） */
    clearAuth(): void {
      this.accessToken = null
      this.refreshToken = null
      this.accessExpiresAt = 0
      this.user = null
      this.enterprise = null
      this.roles = []
      this.scopes = []
      this.pendingEnterprises = []
      this.pendingIdentifier = ''
      this.pendingPassword = ''
      localStorage.removeItem(REFRESH_KEY)
      // 主题重置由 app/bootstrap.ts::installSessionWatcher 监听 isAuthed 翻转统一触发
    },

    /** 内部：应用 TokenOut 全量字段（login/refresh/bootstrap 共用） */
    applyTokens(tokenOut: TokenOut, enterpriseId?: number): void {
      this.accessToken = tokenOut.access_token
      this.refreshToken = tokenOut.refresh_token
      this.accessExpiresAt = Date.now() + tokenOut.expires_in * 1000
      this.roles = tokenOut.roles
      this.scopes = tokenOut.scopes
      // 持久化 refresh token（启动时可用 refresh 免重登）
      if (tokenOut.refresh_token) {
        localStorage.setItem(REFRESH_KEY, tokenOut.refresh_token)
      }
      // 解析 JWT 拿 user_id / tenant_id
      const payload = decodeJwt(tokenOut.access_token)
      if (payload) {
        const userId = parseInt(payload.sub, 10)
        // 从 pendingEnterprises 找 enterprise 详情；refresh 路径无详情，仅留 id
        const ent = enterpriseId !== undefined
          ? this.pendingEnterprises.find(e => e.id === enterpriseId)
          : null
        if (ent) {
          this.enterprise = { ...ent }
          this.user = { user_id: userId, username: this.pendingIdentifier }
        } else {
          // refresh / bootstrap 路径：只有 tenant_id，详情缺失
          this.enterprise = payload.tenant_id
            ? { id: payload.tenant_id, name: '', slug: '', role: null }
            : null
          this.user = this.user?.user_id === userId
            ? this.user
            : { user_id: userId, username: this.pendingIdentifier || '' }
        }
      }
    },

    setLastAuthError(msg: string | null): void {
      this.lastAuthError = msg
    },
  },
})

// Pinia HMR：store 文件改动后热更新到已存在的实例
// 缺失这段会导致新增 action 在 dev 模式不生效（与 workspace.ts 同样的坑）
if (import.meta.hot) {
  import.meta.hot.accept(acceptHMRUpdate(useAuthStore, import.meta.hot))
}
