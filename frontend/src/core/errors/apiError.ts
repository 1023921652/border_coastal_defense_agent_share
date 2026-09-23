// 统一错误类型：覆盖后端三种格式（OpenAI error / FastAPI detail dict / FastAPI detail str）
// 所有 axios/fetch 错误标准化为 ApiError 子类，便于上层 switch 处理

export class ApiError extends Error {
  status: number
  code: string | null
  type: string | null
  retryAfter: number | null
  details: unknown

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    type: string | null = null,
    retryAfter: number | null = null,
    details: unknown = null,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.type = type
    this.retryAfter = retryAfter
    this.details = details
  }
}

export class NetworkError extends ApiError {
  constructor(message = '网络异常，请检查连接') {
    super(message, 0, 'network_error')
    this.name = 'NetworkError'
  }
}

export class TimeoutError extends ApiError {
  constructor(message = '请求超时') {
    super(message, 0, 'timeout')
    this.name = 'TimeoutError'
  }
}

export class AuthError extends ApiError {}
export class RateLimitError extends ApiError {}
export class ValidationError extends ApiError {}
export class ServerError extends ApiError {}

interface AxiosErrorResponse {
  response?: {
    status: number
    data?: any
    headers?: Record<string, string>
  }
  code?: string
  message?: string
}

/** 从 axios 错误提取标准化 ApiError */
export function fromAxiosError(err: AxiosErrorResponse | unknown): ApiError {
  const e = err as AxiosErrorResponse
  // 网络层 / 超时
  if (!e.response) {
    if (e.code === 'ECONNABORTED' || e.code === 'ETIMEDOUT') return new TimeoutError()
    return new NetworkError()
  }
  const { status, data, headers } = e.response
  const retryAfter = headers?.['retry-after'] ? parseInt(headers['retry-after'], 10) : null

  // OpenAI 格式：{error: {message, type, code, param}}
  if (data?.error?.message) {
    return new ApiError(data.error.message, status, data.error.code ?? null, data.error.type ?? null, retryAfter, data)
  }
  // FastAPI detail dict：{detail: {code, message}}
  if (data?.detail && typeof data.detail === 'object') {
    const d = data.detail as { code?: string; message?: string }
    return new ApiError(d.message ?? '未知错误', status, d.code ?? null, null, retryAfter, data)
  }
  // FastAPI detail str
  if (typeof data?.detail === 'string') {
    return new ApiError(data.detail, status, null, null, retryAfter, data)
  }
  return new ApiError(`HTTP ${status}`, status, null, null, retryAfter, data)
}

/** 友好中文消息（用户可见） */
export function friendlyMessage(err: ApiError): string {
  if (err instanceof NetworkError) return '网络异常，请检查网络连接'
  if (err instanceof TimeoutError) return '请求超时，请重试'
  if (err.retryAfter) {
    return `请求过于频繁，请 ${err.retryAfter} 秒后重试`
  }
  // 按后端 code 映射（键须与 app/auth/service.py 的 AuthError code 一致；
  // 登录链路（login / loginEnterprise）可能透出的码全覆盖，其余按需追加）
  const codeMap: Record<string, string> = {
    invalid_credentials: '用户名或密码错误',
    user_disabled: '账号已禁用，请联系管理员',
    email_not_verified: '邮箱未验证，请先完成验证',
    enterprise_not_found: '企业不存在',
    enterprise_frozen: '企业已被冻结，请联系管理员',
    not_member: '你不是该企业的成员',
    no_enterprise: '未加入任何企业，请联系管理员',
    no_thread_id: '会话未初始化，请重新登录',
    invalid_token: '登录已失效，请重新登录',
    token_revoked: '登录已失效，请重新登录',
    malformed_token: '登录凭证格式错误',
    wrong_token_type: '登录凭证类型错误',
    insufficient_scope: '权限不足',
    cross_tenant: '无权访问该企业',
    user_already_exists: '用户名已存在',
    enterprise_slug_conflict: '企业标识已存在',
  }
  if (err.code && codeMap[err.code]) return codeMap[err.code]
  if (err.status >= 500) return '服务异常，请稍后重试'
  if (err.status === 404) return '请求的资源不存在'
  return err.message || '请求失败'
}
