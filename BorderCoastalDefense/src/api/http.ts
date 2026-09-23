// fetch 封装：超时（AbortController）/ 错误标准化（ApiError）/ JSON 泛型
// 同源相对路径（开发与生产都经反代到 backend:8000），不带 baseURL

export class ApiError extends Error {
  /** HTTP 状态码；网络层失败（断网/DNS/超时）时为 undefined */
  readonly status?: number
  /** 后端错误体（FastAPI 惯例 { detail }），保留原始结构便于排查 */
  readonly detail: unknown

  constructor(message: string, status?: number, detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }

  /** 4xx（凭据错/参数错）——客户端问题，重试无意义；429 限流除外（可退避重试） */
  get isClientError(): boolean {
    return (
      this.status !== undefined &&
      this.status >= 400 &&
      this.status < 500 &&
      this.status !== 429
    )
  }

  /** 认证类错误（token 过期/旋转失效） */
  get isUnauthorized(): boolean {
    return this.status === 401
  }
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: unknown
  /** Bearer token；缺省不发 Authorization 头 */
  token?: string
  /** 请求超时毫秒数，默认 15s */
  timeoutMs?: number
  /** 外部取消源（与内部超时合并） */
  signal?: AbortSignal
}

const DEFAULT_TIMEOUT_MS = 15_000

function buildHeaders(opts: RequestOptions): Record<string, string> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  return headers
}

/** 组合外部 signal 与超时：任一触发即 abort */
function mixTimeoutSignal(timeoutMs: number, external?: AbortSignal): { signal: AbortSignal; cancel: () => void } {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(new DOMException('request timeout', 'TimeoutError')), timeoutMs)
  const forward = () => ctrl.abort(external?.reason)
  if (external) {
    if (external.aborted) forward()
    else external.addEventListener('abort', forward, { once: true })
  }
  return { signal: ctrl.signal, cancel: () => { clearTimeout(timer); external?.removeEventListener('abort', forward) } }
}

async function parseErrorBody(res: Response): Promise<unknown> {
  try {
    const text = await res.text()
    return text ? JSON.parse(text) : undefined
  } catch {
    return undefined
  }
}

function extractMessage(status: number, detail: unknown): string {
  if (detail && typeof detail === 'object' && 'detail' in detail) {
    const d = (detail as { detail: unknown }).detail
    if (typeof d === 'string') return d
    if (d) return JSON.stringify(d)
  }
  return `HTTP ${status}`
}

/**
 * 发起 JSON API 请求。
 * 网络失败/超时/非 2xx 一律抛 ApiError（status 为空表示网络层失败）。
 */
export async function apiRequest<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS
  const { signal, cancel } = mixTimeoutSignal(timeoutMs, opts.signal)
  let res: Response
  try {
    res = await fetch(path, {
      method: opts.method ?? 'GET',
      headers: buildHeaders(opts),
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal,
    })
  } catch (err) {
    // abort 归因：外部取消 vs 超时 vs 断网
    if (opts.signal?.aborted) throw new ApiError('请求已取消')
    if (err instanceof DOMException && err.name === 'TimeoutError') {
      throw new ApiError(`请求超时（${timeoutMs}ms）`)
    }
    throw new ApiError(`网络请求失败：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    cancel()
  }

  if (!res.ok) {
    const detail = await parseErrorBody(res)
    throw new ApiError(extractMessage(res.status, detail), res.status, detail)
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  if (!text) return undefined as T
  try {
    return JSON.parse(text) as T
  } catch {
    throw new ApiError('响应不是合法 JSON', res.status)
  }
}
