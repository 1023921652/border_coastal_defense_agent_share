// 认证 API：/v1/auth/*
import { getClient } from '@/core/http/client'
import type {
  LoginRequest,
  LoginResponse,
  EnterpriseLoginRequest,
  TokenOut,
  RefreshRequest,
  LogoutRequest,
  MeOut,
  BootstrapRequest,
} from './types'

const PREFIX = '/v1/auth'

export async function login(req: LoginRequest): Promise<LoginResponse> {
  const { data } = await getClient().post<LoginResponse>(`${PREFIX}/login`, req)
  return data
}

export async function loginEnterprise(req: EnterpriseLoginRequest): Promise<TokenOut> {
  const { data } = await getClient().post<TokenOut>(`${PREFIX}/login/enterprise`, req)
  return data
}

export async function refresh(req: RefreshRequest): Promise<TokenOut> {
  const { data } = await getClient().post<TokenOut>(`${PREFIX}/refresh`, req)
  return data
}

export async function logout(req: LogoutRequest): Promise<void> {
  await getClient().post(`${PREFIX}/logout`, req)
}

export async function getMe(): Promise<MeOut> {
  const { data } = await getClient().get<MeOut>(`${PREFIX}/me`)
  return data
}

export async function bootstrap(req: BootstrapRequest): Promise<TokenOut> {
  const { data } = await getClient().post<TokenOut>(`${PREFIX}/bootstrap`, req)
  return data
}
