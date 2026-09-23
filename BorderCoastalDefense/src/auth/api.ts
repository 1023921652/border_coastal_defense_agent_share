// 认证 API 薄层（backend :8000，经同源反代）：
// login（step1 用户名密码）→ loginEnterprise（step2 选企业换 token）→ refresh（旋转式）
import { apiRequest } from '../api/http'
import type { LoginResponse, TokenOut } from './types'

export function login(identifier: string, password: string): Promise<LoginResponse> {
  return apiRequest<LoginResponse>('/v1/auth/login', {
    method: 'POST',
    body: { identifier, password },
    // 登录接口有 slowapi 限流，超时放宽
    timeoutMs: 20_000,
  })
}

export function loginEnterprise(params: {
  enterprise_id: number | string
  identifier: string
  password: string
  device_info?: string
}): Promise<TokenOut> {
  return apiRequest<TokenOut>('/v1/auth/login/enterprise', {
    method: 'POST',
    body: params,
    timeoutMs: 20_000,
  })
}

/** 旋转式刷新：成功即作废旧 refresh_token（调用方须原子替换存储） */
export function refreshToken(refresh_token: string): Promise<TokenOut> {
  return apiRequest<TokenOut>('/v1/auth/refresh', {
    method: 'POST',
    body: { refresh_token },
    timeoutMs: 15_000,
  })
}

/** 后端存活探测（liveness：agent 未就绪也返回 ok） */
export function checkHealth(): Promise<unknown> {
  return apiRequest<unknown>('/health', { method: 'GET', timeoutMs: 8_000 })
}
