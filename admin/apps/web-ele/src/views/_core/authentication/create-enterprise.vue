<script lang="ts" setup>
import { reactive, ref } from 'vue';

import type { FormInstance, FormRules } from 'element-plus';

import { ElButton, ElForm, ElFormItem, ElInput } from 'element-plus';

import { registerEnterpriseApi } from '#/api';

/**
 * 自助注册企业（无企业用户专用）：
 * 后端端点为密码证明式（identifier+password 即身份证明，无需 token），
 * 创建者自动成为企业 owner。凭据由登录页透传，不在本组件落任何持久化。
 */
defineOptions({ name: 'CreateEnterprise' });

const props = withDefaults(
  defineProps<{
    /** 返回链接文案：从选择页进入时传「返回选择企业」 */
    backText?: string;
    identifier: string;
    password: string;
  }>(),
  { backText: '返回重新登录' },
);

const emit = defineEmits<{
  back: [];
  created: [enterpriseId: number];
}>();

const SLUG_PATTERN = /^[a-z0-9][a-z0-9-]*$/;

const formRef = ref<FormInstance>();
const loading = ref(false);
const formData = reactive({
  name: '',
  slug: '',
});

const rules: FormRules = {
  name: [
    { required: true, message: '请输入企业名称', trigger: 'blur' },
    { max: 128, message: '企业名称不能超过 128 个字符', trigger: 'blur' },
  ],
  slug: [
    { required: true, message: '请输入企业标识', trigger: 'blur' },
    { max: 64, message: '企业标识不能超过 64 个字符', trigger: 'blur' },
    {
      message: '仅小写字母、数字与中划线，且以字母或数字开头',
      pattern: SLUG_PATTERN,
      trigger: 'blur',
    },
  ],
};

async function handleSubmit() {
  const valid = await formRef.value?.validate().catch(() => false);
  if (!valid) {
    return;
  }
  try {
    loading.value = true;
    const enterprise = await registerEnterpriseApi({
      identifier: props.identifier,
      name: formData.name,
      password: props.password,
      slug: formData.slug,
    });
    emit('created', enterprise.id);
  } catch {
    // 错误提示已由全局响应拦截器统一弹出（如 409 企业标识已存在）
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div>
    <div class="mb-2 text-2xl font-bold">注册企业</div>
    <div class="mb-6 text-muted-foreground">
      当前账号尚未关联任何企业，注册后将以其所有者（owner）身份创建并加入
    </div>
    <ElForm ref="formRef" :model="formData" :rules="rules" label-position="top">
      <ElFormItem label="企业名称" prop="name">
        <ElInput
          v-model="formData.name"
          :maxlength="128"
          placeholder="请输入企业名称"
        />
      </ElFormItem>
      <ElFormItem label="企业标识" prop="slug">
        <ElInput
          v-model="formData.slug"
          :maxlength="64"
          placeholder="小写字母、数字与中划线，如 my-company"
        />
      </ElFormItem>
    </ElForm>
    <ElButton
      :loading="loading"
      class="w-full"
      type="primary"
      @click="handleSubmit"
    >
      创建企业并进入
    </ElButton>
    <div class="mt-3 text-center text-sm">
      <span class="vben-link font-normal" @click="emit('back')">{{
        props.backText
      }}</span>
    </div>
  </div>
</template>
