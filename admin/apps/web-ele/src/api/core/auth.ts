import { baseRequestClient, requestClient } from '#/api/request';

export namespace AuthApi {
  /** 第一步登录参数（identifier: 用户名或邮箱） */
  export interface LoginParams {
    identifier: string;
    password: string;
  }

  export interface EnterpriseItem {
    id: number;
    name: string;
    role: null | string;
    slug: string;
  }

  /** 第一步登录返回：不发 token；无企业时 enterprises 为空数组 */
  export interface LoginResult {
    enterprises: EnterpriseItem[];
    user_id: number;
    username: string;
  }

  /** 第二步企业登录参数 */
  export interface EnterpriseLoginParams {
    enterprise_id: number;
    identifier: string;
    password: string;
  }

  /** 企业登录返回（roles 为字符串数组） */
  export interface EnterpriseLoginResult {
    access_token: string;
    expires_in: number;
    refresh_token: string;
    roles: string[];
    scopes: string[];
    token_type: string;
  }

  /** 用户注册参数 */
  export interface RegisterParams {
    email: string;
    password: string;
    username: string;
  }

  export interface RegisterResult {
    user_id: number;
    username: string;
  }

  /** 自助注册企业参数：密码即身份证明，无企业用户无 token 可用 */
  export interface EnterpriseRegisterParams {
    identifier: string;
    name: string;
    password: string;
    slug: string;
  }

  export interface EnterpriseOut {
    created_at: string;
    id: number;
    name: string;
    slug: string;
    updated_at: string;
  }

  /** 刷新返回（旋转刷新：旧 refresh_token 即刻作废） */
  export interface RefreshTokenResult {
    access_token: string;
    expires_in: number;
    refresh_token: string;
    roles: string[];
    scopes: string[];
    token_type: string;
  }

  /** bootstrap 一步建账 + 企业 + owner（dev / 首次部署用，生产环境 backend 关闭端点） */
  export interface BootstrapParams {
    email: string;
    enterprise_name: string;
    enterprise_slug: string;
    password: string;
    phone?: string;
    username: string;
  }

  /** bootstrap 返回同 TokenOut（与 EnterpriseLoginResult 同形状，可直接复用 applySession 链路） */
  export interface BootstrapResult {
    access_token: string;
    expires_in: number;
    refresh_token: string;
    roles: string[];
    scopes: string[];
    token_type: string;
  }
}

/** baseRequestClient 无响应拦截器，post 泛型须按原始响应形状声明 */
interface RawResponse<T> {
  data: T;
  status: number;
}

/** 用户注册 */
export async function registerApi(data: AuthApi.RegisterParams) {
  return requestClient.post<AuthApi.RegisterResult>('/auth/register', data);
}

/** 第一步登录：校验凭据并返回可进入的企业列表 */
export async function loginGetEnterprisesApi(data: AuthApi.LoginParams) {
  return requestClient.post<AuthApi.LoginResult>('/auth/login', data);
}

/** 自助注册企业（无企业用户专用，无需 token），创建者自动成为 owner */
export async function registerEnterpriseApi(
  data: AuthApi.EnterpriseRegisterParams,
) {
  return requestClient.post<AuthApi.EnterpriseOut>(
    '/auth/enterprises/register',
    data,
  );
}

/** 第二步企业登录：签发 token，snake→camel 单点适配 */
export async function loginApi(data: AuthApi.EnterpriseLoginParams) {
  const result = await requestClient.post<AuthApi.EnterpriseLoginResult>(
    '/auth/login/enterprise',
    data,
  );
  return {
    accessToken: result.access_token,
    refreshToken: result.refresh_token,
  };
}

/** 刷新 accessToken（旋转），返回新 access + 新 refresh */
export async function refreshTokenApi(refreshToken: string) {
  const resp = await baseRequestClient.post<
    RawResponse<AuthApi.RefreshTokenResult>
  >('/auth/refresh', {
    refresh_token: refreshToken,
  });
  return {
    accessToken: resp.data.access_token,
    refreshToken: resp.data.refresh_token,
  };
}

/** 退出登录（可选携带 refresh_token 使其服务端作废） */
export async function logoutApi(refreshToken?: null | string) {
  return baseRequestClient.post('/auth/logout', {
    ...(refreshToken ? { refresh_token: refreshToken } : {}),
  });
}

/** 按钮级权限码：本期无，后续可由 scopes 派生 */
export async function getAccessCodesApi() {
  return [];
}

/** 一键 bootstrap：注册账号 + 创建企业 + 签发 token，一步完成（dev / 首次部署） */
export async function bootstrapApi(data: AuthApi.BootstrapParams) {
  return requestClient.post<AuthApi.BootstrapResult>('/auth/bootstrap', data);
}
