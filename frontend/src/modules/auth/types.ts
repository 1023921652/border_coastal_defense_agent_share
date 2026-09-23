// 认证域类型（/v1/auth/*；与 backend/app/auth/schemas.py 对齐）
// AuthUser/AuthState 等 store 内部类型在 store.ts 内定义（不跨文件消费）

export interface EnterpriseBrief {
  id: number
  name: string
  slug: string
  role: string | null
}

export interface LoginRequest {
  identifier: string  // username / email / phone
  password: string
}

export interface LoginResponse {
  user_id: number
  username: string
  enterprises: EnterpriseBrief[]
}

export interface EnterpriseLoginRequest {
  enterprise_id: number
  identifier: string
  password: string
  device_info?: string
}

export interface TokenOut {
  access_token: string
  refresh_token: string
  token_type: 'Bearer'
  expires_in: number  // 秒
  scopes: string[]
  roles: string[]
}

export interface RefreshRequest {
  refresh_token: string
}

export interface LogoutRequest {
  refresh_token?: string
}

export interface MeRole {
  id: number
  name: string
  is_builtin: boolean
}

// 与 backend/app/auth/schemas.py::MeOut 对齐
// JWT payload 仅含 user_id/tenant_id/roles/scopes，其余显示字段（username/enterprise_name 等）需通过 /me 拉取
export interface MeOut {
  user_id: number
  username: string
  email: string | null
  display_name: string | null
  avatar_url: string | null
  email_verified: boolean
  phone_verified: boolean
  status: string
  last_login_at: string | null
  enterprise_id: number
  enterprise_name: string
  roles: MeRole[]
  scopes: string[]
}

export interface BootstrapRequest {
  username: string
  email: string
  password: string
  phone?: string
  enterprise_name: string
  enterprise_slug: string  // 正则 ^[a-z0-9][a-z0-9-]*$
}
