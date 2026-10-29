<script lang="ts" setup>
import type { VbenFormSchema } from '@vben/common-ui';

import type { AuthApi } from '#/api';

import { computed, ref } from 'vue';
import { useRoute } from 'vue-router';

import { AuthenticationLogin, z } from '@vben/common-ui';

import { loginGetEnterprisesApi } from '#/api';
import { useAuthStore } from '#/store';

import CreateEnterprise from './create-enterprise.vue';
import EnterpriseSelect from './enterprise-select.vue';

defineOptions({ name: 'Login' });

/**
 * 两步登录状态机：
 * login（账号密码）→ 0 家企业 create（注册企业）/ 多家 select（选择企业）
 */
type LoginStep = 'create' | 'login' | 'select';

const route = useRoute();
const authStore = useAuthStore();

const step = ref<LoginStep>('login');
// 第一步输入的凭据透传给第二步（自助建企业需密码作身份证明），只存内存不落持久化
const identifier = ref('');
const password = ref('');
const enterprises = ref<AuthApi.EnterpriseItem[]>([]);

// 注册成功后跳转登录页时通过 query 预填用户名
const presetUsername =
  typeof route.query?.username === 'string' ? route.query.username : '';

const formSchema = computed((): VbenFormSchema[] => {
  return [
    {
      component: 'VbenInput',
      componentProps: {
        placeholder: '请输入用户名或邮箱',
      },
      defaultValue: presetUsername,
      fieldName: 'identifier',
      label: '账号',
      rules: z.string().min(1, { message: '请输入账号' }),
    },
    {
      component: 'VbenInputPassword',
      componentProps: {
        placeholder: '请输入密码',
      },
      fieldName: 'password',
      label: '密码',
      rules: z.string().min(1, { message: '请输入密码' }),
    },
  ];
});

async function handleLogin(value: Record<string, any>) {
  const idf = String(value.identifier ?? '');
  const pwd = String(value.password ?? '');
  try {
    const result = await loginGetEnterprisesApi({
      identifier: idf,
      password: pwd,
    });
    identifier.value = idf;
    password.value = pwd;

    if (result.enterprises.length === 0) {
      // 新用户未关联任何企业 → 引导自助注册企业
      step.value = 'create';
    } else if (result.enterprises.length === 1) {
      await authStore.authLogin({
        enterprise_id: result.enterprises[0]!.id,
        identifier: idf,
        password: pwd,
      });
    } else {
      enterprises.value = result.enterprises;
      step.value = 'select';
    }
  } catch {
    // 错误提示已由全局响应拦截器统一弹出，这里吞掉防止 unhandled rejection
  }
}

async function handleEnterpriseCreated(enterpriseId: number) {
  try {
    await authStore.authLogin({
      enterprise_id: enterpriseId,
      identifier: identifier.value,
      password: password.value,
    });
  } catch {
    // 同上
  }
}

async function handleEnterpriseSelected(enterprise: AuthApi.EnterpriseItem) {
  try {
    await authStore.authLogin({
      enterprise_id: enterprise.id,
      identifier: identifier.value,
      password: password.value,
    });
  } catch {
    // 同上
  }
}

function handleBackToLogin() {
  enterprises.value = [];
  step.value = 'login';
}
</script>

<template>
  <CreateEnterprise
    v-if="step === 'create'"
    :identifier="identifier"
    :password="password"
    @back="handleBackToLogin"
    @created="handleEnterpriseCreated"
  />
  <EnterpriseSelect
    v-else-if="step === 'select'"
    :enterprises="enterprises"
    @back="handleBackToLogin"
    @select="handleEnterpriseSelected"
  />
  <AuthenticationLogin
    v-else
    :form-schema="formSchema"
    :loading="authStore.loginLoading"
    :show-code-login="false"
    :show-forget-password="false"
    :show-qrcode-login="false"
    :show-remember-me="false"
    :show-third-party-login="false"
    @submit="handleLogin"
  />
</template>
