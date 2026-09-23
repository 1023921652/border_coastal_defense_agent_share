// 认证数据结构（镜像 frontend/src/modules/auth/types.ts，字段名逐一核对）

export interface Enterprise {
  id: number | string
  name: string
  slug: string
  role: string
}

/** POST /v1/auth/login 响应（step1：拿用户与企业列表，无 token） */
export interface LoginResponse {
  user_id: number | string
  username: string
  enterprises: Enterprise[]
}

/** POST /v1/auth/login/enterprise 与 /v1/auth/refresh 响应（完整凭证对） */
export interface TokenOut {
  access_token: string
  refresh_token: string
  token_type: 'Bearer'
  /** access 有效期（秒） */
  expires_in: number
  scopes?: string[]
  roles?: string[]
}
