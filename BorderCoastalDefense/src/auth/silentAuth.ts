// 静默认证 + token 生命周期宿主持有（embed 形态下 SDK 401 静默无自愈，宿主独占凭证循环）
//
// 状态机：
//   idle → loggingIn → authenticated ⇄ refreshing（提前刷新）
//                ├─ 4xx（凭据/参数错）→ authFailed（熔断，等人工 retry）
//                └─ 网络错 → backendDown（30s /health 轮询，恢复即自动重登）
//   refreshing：401（refresh 旋转错位）→ 全量重登（连续 3 次失败熔断）；
//               网络错 → 保留旧 token 指数退避（1/2/4…30s + jitter）
//
// 提前刷新三重触发：到期定时器 / visibilitychange 回前台且剩余 < 2×margin / 60s 巡检兜底
// （后台标签页 setTimeout 被浏览器节流时由后两者接住）；_refreshInflight 单飞锁防并发旋转互废。

import { readonly, ref, type Ref } from 'vue'
import { ApiError } from '../api/http'
import { config } from '../config'
import * as authApi from './api'
import type { TokenOut } from './types'

export type AuthState =
  | 'idle'
  | 'loggingIn'
  | 'authenticated'
  | 'refreshing'
  | 'backendDown'
  | 'authFailed'

export interface SilentAuth {
  readonly state: Readonly<Ref<AuthState>>
  /** 最近一次成功获取的 token（未复制，调用方只读） */
  readonly currentToken: TokenOut | null
  /** 登录（单飞）；authFailed 熔断态下直接 reject，须先 retry() */
  ensureAuthenticated(): Promise<TokenOut>
  /** 人工重试：清熔断计数后重新登录（authFailed/backendDown 均可用） */
  retry(): Promise<void>
  /** 订阅新 token（每次登录/刷新成功都会触发，含首帧） */
  onToken(cb: (t: TokenOut) => void): () => void
  dispose(): void
}

const MARGIN_MS = config.refreshMarginSec * 1000
const MIN_REFRESH_DELAY_MS = 15_000
const TICK_MS = 60_000
const BACKOFF_CAP_MS = 30_000
const HEALTH_INTERVAL_MS = 30_000
const MAX_RELOGIN_FAILURES = 3

export function createSilentAuth(): SilentAuth {
  const state = ref<AuthState>('idle')
  const listeners = new Set<(t: TokenOut) => void>()

  let token: TokenOut | null = null
  let expireAt = 0
  let disposed = false
  let loginPromise: Promise<TokenOut> | null = null
  let refreshInflight: Promise<void> | null = null
  let refreshTimer = 0
  let backoffTimer = 0
  let tickTimer = 0
  let healthTimer = 0
  let backoffAttempt = 0
  let reloginFailures = 0

  function emit(t: TokenOut): void {
    for (const cb of listeners) {
      try {
        cb(t)
      } catch (e) {
        console.error('[silentAuth] onToken 回调异常', e)
      }
    }
  }

  function applyToken(t: TokenOut): void {
    token = t
    expireAt = Date.now() + t.expires_in * 1000
    emit(t)
  }

  function stopHealthPolling(): void {
    if (healthTimer) {
      clearInterval(healthTimer)
      healthTimer = 0
    }
  }

  /** 全量重登：两步登录 + 错误分流（4xx 熔断 / 网络错转离线轮询） */
  function performLogin(): Promise<TokenOut> {
    state.value = 'loggingIn'
    stopHealthPolling()
    const run = (async () => {
      const res = await authApi.login(config.authIdentifier, config.authPassword)
      // 企业按 .env 名称匹配；失配回退第一家（eid 不硬编码）
      const ent = res.enterprises.find((e) => e.name === config.authEnterprise) ?? res.enterprises[0]
      if (!ent) throw new ApiError('账号未关联任何企业', 400)
      const t = await authApi.loginEnterprise({
        enterprise_id: ent.id,
        identifier: config.authIdentifier,
        password: config.authPassword,
        device_info: config.authDeviceInfo,
      })
      reloginFailures = 0
      backoffAttempt = 0
      applyToken(t)
      state.value = 'authenticated'
      scheduleRefresh()
      return t
    })()
    run.catch((err) => {
      const e = err instanceof ApiError ? err : new ApiError(String(err))
      if (e.isClientError) {
        // 凭据错/账号问题：重试无意义，熔断
        console.error('[silentAuth] 登录被拒绝，熔断等待人工重试:', e.message)
        state.value = 'authFailed'
      } else {
        // 网络错/5xx/超时：后端不可达，转存活轮询
        console.warn('[silentAuth] 后端不可达，进入离线轮询:', e.message)
        state.value = 'backendDown'
        startHealthPolling()
      }
    })
    return run
  }

  function startHealthPolling(): void {
    stopHealthPolling()
    healthTimer = window.setInterval(() => {
      void (async () => {
        await authApi.checkHealth()
        stopHealthPolling()
        await performLogin()
      })().catch(() => {
        /* 仍不可达：下个周期继续 */
      })
    }, HEALTH_INTERVAL_MS)
  }

  function scheduleRefresh(): void {
    if (disposed) return
    clearTimeout(refreshTimer)
    clearInterval(tickTimer)
    const delay = Math.max(expireAt - Date.now() - MARGIN_MS, MIN_REFRESH_DELAY_MS)
    refreshTimer = window.setTimeout(() => void doRefresh('timer'), delay)
    tickTimer = window.setInterval(() => {
      // 定时器被后台节流迟滞时的兜底：临近过期即触发
      if (token && expireAt - Date.now() <= MARGIN_MS * 2) void doRefresh('tick')
    }, TICK_MS)
  }

  function scheduleBackoffRefresh(): void {
    if (disposed) return
    clearTimeout(backoffTimer)
    const base = Math.min(1000 * 2 ** backoffAttempt, BACKOFF_CAP_MS)
    backoffAttempt++
    const delay = base + base * 0.2 * Math.random() // 20% jitter 防同步风暴
    backoffTimer = window.setTimeout(() => void doRefresh('backoff'), delay)
  }

  function doRefresh(trigger: string): Promise<void> {
    if (refreshInflight) return refreshInflight
    if (!token || disposed) return Promise.resolve()
    console.debug(`[silentAuth] 刷新触发: ${trigger}`)
    refreshInflight = (async () => {
      const prev = token
      state.value = 'refreshing'
      try {
        const t = await authApi.refreshToken(prev.refresh_token)
        backoffAttempt = 0
        applyToken(t)
        state.value = 'authenticated'
        scheduleRefresh()
      } catch (err) {
        const e = err instanceof ApiError ? err : new ApiError(String(err))
        if (e.isClientError) {
          // 401 旋转错位 / refresh 格式坏：旧凭证作废，全量重登
          token = null
          await reloginAfterRefreshFailure()
        } else {
          // 网络错/5xx/429 限流：旧 token 仍在有效期，退避后重试
          state.value = 'authenticated'
          scheduleBackoffRefresh()
        }
      } finally {
        refreshInflight = null
      }
    })()
    return refreshInflight
  }

  async function reloginAfterRefreshFailure(): Promise<void> {
    reloginFailures++
    if (reloginFailures > MAX_RELOGIN_FAILURES) {
      console.error('[silentAuth] 刷新后重登连续失败达上限，熔断')
      state.value = 'authFailed'
      return
    }
    try {
      await performLogin() // 成功时内部会清零计数并重排刷新
    } catch {
      /* performLogin 已置 backendDown/authFailed；离线轮询会接手 */
    }
  }

  function onVisible(): void {
    if (
      document.visibilityState === 'visible' &&
      token &&
      expireAt - Date.now() <= MARGIN_MS * 2
    ) {
      void doRefresh('visibility')
    }
  }
  document.addEventListener('visibilitychange', onVisible)

  function ensureAuthenticated(): Promise<TokenOut> {
    if (state.value === 'authFailed') {
      return Promise.reject(new ApiError('认证已熔断，等待人工重试', 401))
    }
    if (token && (state.value === 'authenticated' || state.value === 'refreshing')) {
      return Promise.resolve(token)
    }
    if (!loginPromise) {
      loginPromise = performLogin().finally(() => {
        loginPromise = null
      })
    }
    return loginPromise
  }

  async function retry(): Promise<void> {
    reloginFailures = 0
    state.value = 'idle'
    try {
      await ensureAuthenticated()
    } catch {
      /* 失败态已写入 state，由 UI 呈现 */
    }
  }

  function dispose(): void {
    disposed = true
    clearTimeout(refreshTimer)
    clearTimeout(backoffTimer)
    clearInterval(tickTimer)
    stopHealthPolling()
    document.removeEventListener('visibilitychange', onVisible)
    listeners.clear()
  }

  return {
    state: readonly(state),
    get currentToken() {
      return token
    },
    ensureAuthenticated,
    retry,
    onToken(cb) {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    dispose,
  }
}
