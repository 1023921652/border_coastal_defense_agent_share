// axios 实例 + 拦截器：
// - 请求注入 Authorization: Bearer（跳过 /v1/auth/login 与 /v1/auth/refresh 公开接口）+ X-Request-ID + Idempotency-Key（写接口）
// - 响应统一错误：axios error → ApiError（见 core/errors/apiError.ts）
// - 401 拦截：经 auth-context 通知清 token + 设全局错误消息（UI 通过 watch lastAuthError 触发 ElMessage + v-if 切登录页）
// - 默认 baseURL：''（走 vite proxy）；embed 模式下由宿主 init 时指定
import axios from 'axios'
import type { AxiosInstance, AxiosError, InternalAxiosRequestConfig } from 'axios'
import { getAuthContext } from '@/core/auth-context'
import { fromAxiosError } from '@/core/errors/apiError'

// 公开接口：不注入 Bearer（避免用旧 access token 干扰登录/续期）
const AUTH_PATHS = ['/v1/auth/login', '/v1/auth/refresh']

export interface ClientConfig {
  baseURL?: string
}

let _instance: AxiosInstance | null = null
let _config: ClientConfig = {}

export function configureClient(cfg: ClientConfig): void {
  _config = { ..._config, ...cfg }
  if (_instance) {
    _instance.defaults.baseURL = _config.baseURL || ''
  }
}

/** baseURL 与路径安全拼接（语义同 axios combineURLs：base 去尾斜杠）。
 *  axios 请求由实例内部归一，但 fetch/SSE/WS 等裸拼场景必须走这里——
 *  baseURL 以 / 结尾（如宿主传 apiUrl:'/'）时裸拼会产生 //path，
 *  被浏览器解析为协议相对 URL（域名=path 首段）导致请求必败 */
export function resolveApiUrl(path: string): string {
  const base = _config.baseURL || ''
  return base.replace(/\/+$/, '') + path
}

export function getClient(): AxiosInstance {
  if (!_instance) {
    _instance = axios.create({
      baseURL: _config.baseURL || '',
      timeout: 60_000,
      headers: {
        'Content-Type': 'application/json',
      },
    })

    _instance.interceptors.request.use((config: InternalAxiosRequestConfig) => {
      // X-Request-ID（每请求生成；用于跨服务追踪）
      if (!config.headers['X-Request-ID']) {
        config.headers['X-Request-ID'] = genRequestId()
      }
      // Bearer 注入（跳过 auth 公开接口）
      const url = config.url || ''
      if (!AUTH_PATHS.some((p) => url.startsWith(p))) {
        const token = getAuthContext().getAccessToken()
        if (token) {
          config.headers.Authorization = `Bearer ${token}`
        }
      }
      return config
    })

    _instance.interceptors.response.use(
      (r) => r,
      (err: AxiosError) => {
        const apiErr = fromAxiosError(err)
        // 401：通知 auth 上下文清 token，UI 自动切登录（v-if 响应式）
        if (apiErr.status === 401) {
          getAuthContext().onUnauthorized('登录已失效，请重新登录')
        }
        return Promise.reject(apiErr)
      },
    )
  }
  return _instance
}

export function genIdempotencyKey(): string {
  // 16 字节随机 hex；后端 Redis key=idem:{tenant}:{key}
  const arr = new Uint8Array(16)
  crypto.getRandomValues(arr)
  return Array.from(arr).map((b) => b.toString(16).padStart(2, '0')).join('')
}

function genRequestId(): string {
  return genIdempotencyKey().slice(0, 12)
}
