// 主题持久化 API 错误解释器：把 PUT /v1/auth/me/preferences/theme 的失败
// 转成用户可诊断的中文消息（区分网络 / 401 / 422 字段错 / 5xx）。
// 422 时 FastAPI 返 {detail: [{loc, msg, type}]}；fromAxiosError 把完整
// 响应体存到 ApiError.details（detail 数组上无 code/message 属性，会走兜底分支）。
import { ApiError } from '@/core/errors/apiError'

export interface ThemeFieldError {
  path: string
  reason: string
}

export interface ThemeApiErrorDetail {
  status: number // 0 = 网络错；422 = 校验；5xx = 服务器
  code: string // 后端 code 或 'network' / 'validation_error' / 'server_error'
  message: string // 中文友好消息，直接拼到 toast
  fieldErrors: ThemeFieldError[] // 422 时的字段错误（可能为空）
}

/** 从 unknown error 提取主题保存失败的可诊断信息 */
export function explainThemeApiError(e: unknown): ThemeApiErrorDetail {
  if (e instanceof ApiError) {
    if (e.status === 422) {
      const fieldErrors = extractFieldErrors(e.details)
      return {
        status: 422,
        code: e.code || 'validation_error',
        message: fieldErrors.length
          ? `字段校验失败（${fieldErrors[0].path}：${fieldErrors[0].reason}）`
          : '字段校验失败，请检查主题配置',
        fieldErrors,
      }
    }
    if (e.status === 401) {
      return { status: 401, code: 'unauthorized', message: '登录已过期，请重新登录', fieldErrors: [] }
    }
    if (e.status >= 500) {
      return { status: e.status, code: e.code || 'server_error', message: '服务器错误，请稍后重试', fieldErrors: [] }
    }
    return { status: e.status, code: e.code || 'unknown', message: e.message || '请求失败', fieldErrors: [] }
  }
  if (e instanceof Error) {
    return { status: 0, code: 'network', message: '网络错误或服务不可达', fieldErrors: [] }
  }
  return { status: 0, code: 'unknown', message: '未知错误', fieldErrors: [] }
}

/** 解析 FastAPI 422 标准格式：details = {detail: [{loc: [...], msg, type}]} */
function extractFieldErrors(details: unknown): ThemeFieldError[] {
  if (!details || typeof details !== 'object') return []
  const detail = (details as { detail?: unknown }).detail
  if (!Array.isArray(detail)) return []
  return detail.map((err) => {
    const e = err as { loc?: unknown; msg?: unknown }
    const loc = Array.isArray(e.loc) ? e.loc.filter((p) => p !== 'body') : [String(e.loc ?? '?')]
    return {
      path: loc.join('.') || '?',
      reason: String(e.msg ?? ''),
    }
  })
}
