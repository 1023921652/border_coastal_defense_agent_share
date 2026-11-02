<script lang="ts" setup>
import type { VbenFormSchema } from '@vben/common-ui';

import type { AuthApi } from '#/api';

import { computed, ref } from 'vue';
import { useRoute } from 'vue-router';

import { AuthenticationLogin, z } from '@vben/common-ui';

import { ElButton, ElNotification } from 'element-plus';

import { bootstrapApi, loginGetEnterprisesApi } from '#/api';
import { useAuthStore } from '#/store';

import CreateEnterprise from './create-enterprise.vue';
import EnterpriseSelect from './enterprise-select.vue';

defineOptions({ name: 'Login' });

/**
 * 两步登录状态机：
 * login（账号密码）→ 0 家企业 create（注册企业）/ 多家 select（选择企业）
 */
type LoginStep = 'create' | 'login' | 'select';

// dev 模式显示一键 bootstrap（与 frontend 同参数同端点；prod/lib 构建自动剔除）
const isDev = import.meta.env.DEV;

const route = useRoute();
const authStore = useAuthStore();

const step = ref<LoginStep>('login');
// 第一步输入的凭据透传给第二步（自助建企业需密码作身份证明），只存内存不落持久化
const identifier = ref('');
const password = ref('');
const enterprises = ref<AuthApi.EnterpriseItem[]>([]);

// bootstrap 进行中（与 authStore.loginLoading 互斥，按钮 disabled 双锁）
const bootstrapping = ref(false);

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
    } else {
      // 已有企业（含仅 1 家）→ 统一进入选择页，可进入既有企业或另建新企业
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

/** 由选择页「创建新企业」入口进入创建步（保留企业列表供返回） */
function handleGoCreate() {
  step.value = 'create';
}

/** 创建页返回：有既有企业回选择页，否则回登录 */
function handleCreateBack() {
  step.value = enterprises.value.length > 0 ? 'select' : 'login';
}

/** 选择页返回登录（同时清空企业列表） */
function handleBackToLogin() {
  enterprises.value = [];
  step.value = 'login';
}

/**
 * 一键 bootstrap：硬编码 admin/admin123/天和防务/tianhe（与 frontend 对齐），
 * 成功 → applyBootstrapResult 直接登入主面板；失败由全局响应拦截器弹错。
 */
async function handleBootstrap() {
  bootstrapping.value = true;
  try {
    const r = await bootstrapApi({
      username: 'admin',
      email: 'admin@example.com',
      password: 'admin123',
      enterprise_name: '天和防务',
      enterprise_slug: 'tianhe',
    });
    await authStore.applyBootstrapResult({
      accessToken: r.access_token,
      refreshToken: r.refresh_token,
    });
    ElNotification({ message: 'bootstrap 成功', type: 'success' });
  } catch {
    // 全局响应拦截器统一弹错（rate_limit / 已有企业 / 校验失败等）
  } finally {
    bootstrapping.value = false;
  }
}
</script>

<template>
  <CreateEnterprise
    v-if="step === 'create'"
    :back-text="enterprises.length > 0 ? '返回选择企业' : '返回重新登录'"
    :identifier="identifier"
    :password="password"
    @back="handleCreateBack"
    @created="handleEnterpriseCreated"
  />
  <EnterpriseSelect
    v-else-if="step === 'select'"
    :enterprises="enterprises"
    @back="handleBackToLogin"
    @create="handleGoCreate"
    @select="handleEnterpriseSelected"
  />
  <div v-else class="login-wrap">
    <AuthenticationLogin
      :form-schema="formSchema"
      :loading="authStore.loginLoading || bootstrapping"
      :show-code-login="false"
      :show-forget-password="false"
      :show-qrcode-login="false"
      :show-remember-me="false"
      :show-third-party-login="false"
      @submit="handleLogin"
    />
    <div v-if="isDev" class="dev-bootstrap">
      <ElButton
        plain
        size="small"
        :disabled="bootstrapping || authStore.loginLoading"
        :loading="bootstrapping"
        @click="handleBootstrap"
      >
        一键 bootstrap（dev）
      </ElButton>
    </div>
  </div>
</template>

<style scoped>
.login-wrap {
  display: flex;
  flex-direction: column;
  align-items: stretch;
}

.dev-bootstrap {
  margin-top: 12px;
  text-align: center;
}
</style>
