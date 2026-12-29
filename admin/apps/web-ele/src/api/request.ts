/**
 * 请求层：对接 backend（FastAPI）
 * - /api/v1/c2|agent 为统一信封 {code,msg,data}（成功 code=200，与真实
 *   指控信封对齐）：拦截器解包返回 data
 * - 其余 /v1 为裸 JSON 契约：2xx 直接透传 body
 * - 错误格式：信封 {msg} 或 FastAPI 的 {detail: "..." | {code, message}}
 * - refresh token 旋转：后端每次刷新作废旧 refresh，须立即写回 localStorage
 */
import type { RequestClientOptions } from '@vben/request';

import { useAppConfig } from '@vben/hooks';
import { preferences } from '@vben/preferences';
import {
  authenticateResponseInterceptor,
  errorMessageResponseInterceptor,
  RequestClient,
} from '@vben/request';
import { useAccessStore } from '@vben/stores';

import { ElMessage } from 'element-plus';

import { useAuthStore } from '#/store';

import { refreshTokenApi } from './core';

const { apiURL } = useAppConfig(import.meta.env, import.meta.env.PROD);

const REFRESH_TOKEN_KEY = 'ops-refresh-token';

function getRefreshToken(): null | string {
  return localStorage.getItem(REFRESH_TOKEN_KEY);
}

function setRefreshToken(token: null | string) {
  if (token) {
    localStorage.setItem(REFRESH_TOKEN_KEY, token);
  } else {
    localStorage.removeItem(REFRESH_TOKEN_KEY);
  }
}

function createRequestClient(baseURL: string, options?: RequestClientOptions) {
  const client = new RequestClient({
    ...options,
    baseURL,
  });

  /**
   * 重新认证逻辑
   */
  async function doReAuthenticate() {
    console.warn('Access token or refresh token is invalid or expired. ');
    const accessStore = useAccessStore();
    const authStore = useAuthStore();
    accessStore.setAccessToken(null);
    setRefreshToken(null);
    if (
      preferences.app.loginExpiredMode === 'modal' &&
      accessStore.isAccessChecked
    ) {
      accessStore.setLoginExpired(true);
    } else {
      await authStore.logout();
    }
  }

  /**
   * 刷新 token 逻辑：后端为旋转刷新（旧 refresh 作废），
   * 成功后必须同时更新 access 与持久化的 refresh
   */
  async function doRefreshToken() {
    const accessStore = useAccessStore();
    const refreshToken = getRefreshToken();
    // 无 refresh 可用视为刷新失败，交由 doReAuthenticate 处理
    if (!refreshToken) {
      throw new Error('No refresh token available');
    }
    const { accessToken, refreshToken: newRefreshToken } =
      await refreshTokenApi(refreshToken);
    setRefreshToken(newRefreshToken);
    accessStore.setAccessToken(accessToken);
    return accessToken;
  }

  function formatToken(token: null | string) {
    return token ? `Bearer ${token}` : null;
  }

  // 请求头处理
  client.addRequestInterceptor({
    fulfilled: async (config) => {
      const accessStore = useAccessStore();

      config.headers.Authorization = formatToken(accessStore.accessToken);
      config.headers['Accept-Language'] = preferences.app.locale;
      return config;
    },
  });

  // /api/v1/c2|agent 统一信封：2xx 解包返回 data 字段（业务层拿到的仍是
  // 原业务体，零改动；成功码 200，键名 msg，与真实指控信封对齐）；
  // 其余 /v1 裸 JSON 路径直接透传 body。
  // config.url 为相对路径（如 /v1/c2/state），baseURL(/api) 不拼入
  client.addResponseInterceptor({
    fulfilled: (response) => {
      if (response.status >= 200 && response.status < 300) {
        const body = response.data;
        const url: string = response.config?.url ?? '';
        if (
          (url.startsWith('/v1/c2') || url.startsWith('/v1/agent')) &&
          body &&
          typeof body === 'object' &&
          'code' in body &&
          'data' in body
        ) {
          if (body.code !== 200) {
            // 2xx 但业务失败（防御，正常失败走 4xx/5xx 错误拦截器）
            throw new Error(body.msg || '请求失败');
          }
          return body.data;
        }
        return body;
      }
      throw new Error(`Request failed with status ${response.status}`);
    },
  });

  // token过期的处理
  client.addResponseInterceptor(
    authenticateResponseInterceptor({
      client,
      doReAuthenticate,
      doRefreshToken,
      enableRefreshToken: preferences.app.enableRefreshToken,
      formatToken,
    }),
  );

  // 通用的错误处理,如果没有进入上面的错误处理逻辑，就会进入这里
  client.addResponseInterceptor(
    errorMessageResponseInterceptor((msg: string, error) => {
      // backend 错误格式：信封 {msg}（/api/v1/c2|agent）或
      // {detail: "text"} / {detail: {code, message}}（/v1）
      const responseData = error?.response?.data ?? {};
      const detail = responseData?.detail;
      let errorMessage = '';
      if (typeof responseData?.msg === 'string' && responseData.msg) {
        errorMessage = responseData.msg;
      } else if (typeof detail === 'string') {
        errorMessage = detail;
      } else if (detail && typeof detail === 'object') {
        errorMessage = detail.message ?? detail.code ?? '';
      }
      // 没有业务错误信息时回退到内置按状态码生成的 msg（含断网/超时文案）
      ElMessage.error(errorMessage || msg);
    }),
  );

  return client;
}

export { getRefreshToken, setRefreshToken };

export const requestClient = createRequestClient(apiURL, {
  responseReturn: 'body',
});

export const baseRequestClient = new RequestClient({ baseURL: apiURL });
