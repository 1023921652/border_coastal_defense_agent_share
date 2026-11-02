import type { UserInfo } from '@vben/types';

import { ref } from 'vue';
import { useRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { preferences } from '@vben/preferences';
import { resetAllStores, useAccessStore, useUserStore } from '@vben/stores';

import { ElNotification } from 'element-plus';
import { defineStore } from 'pinia';

import type { AuthApi } from '#/api';

import {
  getAccessCodesApi,
  getUserInfoApi,
  loginApi,
  logoutApi,
} from '#/api';
import { getRefreshToken, setRefreshToken } from '#/api/request';
import { $t } from '#/locales';

export const useAuthStore = defineStore('auth', () => {
  const accessStore = useAccessStore();
  const userStore = useUserStore();
  const router = useRouter();

  const loginLoading = ref(false);

  /**
   * 应用 token 并加载用户信息/权限码、跳首页、弹成功通知——
   * 第二步登录 / bootstrap 共用此路径（拿到 token 后的后续流程一致）。
   */
  async function applySession(
    accessToken: string,
    refreshToken: string,
    onSuccess?: () => Promise<void> | void,
  ): Promise<UserInfo | null> {
    let userInfo: null | UserInfo = null;
    if (!accessToken) return userInfo;

    // accessToken 内存态；refresh 持久化（旋转刷新）
    accessStore.setAccessToken(accessToken);
    setRefreshToken(refreshToken);

    // 获取用户信息并存储到 accessStore 中
    const [fetchUserInfoResult, accessCodes] = await Promise.all([
      fetchUserInfo(),
      getAccessCodesApi(),
    ]);
    userInfo = fetchUserInfoResult;
    userStore.setUserInfo(userInfo);
    accessStore.setAccessCodes(accessCodes);

    if (accessStore.loginExpired) {
      accessStore.setLoginExpired(false);
    } else {
      onSuccess
        ? await onSuccess?.()
        : await router.push(
            userInfo.homePath || preferences.app.defaultHomePath,
          );
    }

    if (userInfo?.realName) {
      ElNotification({
        message: `${$t('authentication.loginSuccessDesc')}:${userInfo?.realName}`,
        title: $t('authentication.loginSuccess'),
        type: 'success',
      });
    }
    return userInfo;
  }

  /**
   * 异步处理登录操作（第二步企业登录，签发 token）
   * @param params 企业登录表单数据
   */
  async function authLogin(
    params: AuthApi.EnterpriseLoginParams,
    onSuccess?: () => Promise<void> | void,
  ) {
    let userInfo: null | UserInfo = null;
    try {
      loginLoading.value = true;
      const { accessToken, refreshToken } = await loginApi(params);
      userInfo = await applySession(accessToken, refreshToken, onSuccess);
    } finally {
      loginLoading.value = false;
    }
    return { userInfo };
  }

  /**
   * 一键 bootstrap 直登：bootstrap 已返完整 token，跳过第二步 loginApi，
   * 直接走 applySession 后续链路（fetchUserInfo + setAccessCodes + 跳首页）。
   * 失败由调用方 catch（全局响应拦截器统一弹错）。
   */
  async function applyBootstrapResult(params: {
    accessToken: string;
    refreshToken: string;
  }) {
    let userInfo: null | UserInfo = null;
    try {
      loginLoading.value = true;
      userInfo = await applySession(params.accessToken, params.refreshToken);
    } finally {
      loginLoading.value = false;
    }
    return { userInfo };
  }

  async function logout(redirect: boolean = true) {
    try {
      await logoutApi(getRefreshToken());
    } catch {
      // 不做任何处理
    }
    setRefreshToken(null);
    resetAllStores();
    accessStore.setLoginExpired(false);

    // 回登录页带上当前路由地址
    await router.replace({
      path: LOGIN_PATH,
      query: redirect
        ? {
            redirect: encodeURIComponent(router.currentRoute.value.fullPath),
          }
        : {},
    });
  }

  async function fetchUserInfo() {
    const userInfo = await getUserInfoApi();
    userStore.setUserInfo(userInfo);
    return userInfo;
  }

  function $reset() {
    loginLoading.value = false;
  }

  return {
    $reset,
    applyBootstrapResult,
    authLogin,
    fetchUserInfo,
    loginLoading,
    logout,
  };
});
