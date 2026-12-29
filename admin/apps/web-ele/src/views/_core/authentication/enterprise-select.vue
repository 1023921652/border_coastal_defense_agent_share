<script lang="ts" setup>
import type { AuthApi } from '#/api';

/**
 * 多企业账号的企业选择步骤：点击某企业即以其上下文完成第二步登录
 */
defineOptions({ name: 'EnterpriseSelect' });

defineProps<{
  enterprises: AuthApi.EnterpriseItem[];
}>();

const emit = defineEmits<{
  back: [];
  create: [];
  select: [enterprise: AuthApi.EnterpriseItem];
}>();
</script>

<template>
  <div>
    <div class="mb-2 text-2xl font-bold">选择企业</div>
    <div class="mb-6 text-muted-foreground">该账号关联了多个企业，请选择要进入的企业</div>
    <div class="flex flex-col gap-3">
      <button
        v-for="enterprise in enterprises"
        :key="enterprise.id"
        class="hover:border-primary w-full cursor-pointer rounded-lg border p-4 text-left transition-colors"
        type="button"
        @click="emit('select', enterprise)"
      >
        <div class="flex items-center justify-between">
          <span class="text-base font-medium">{{ enterprise.name }}</span>
          <span class="text-muted-foreground text-xs">{{ enterprise.slug }}</span>
        </div>
        <div class="text-muted-foreground mt-1 text-xs">
          角色：{{ enterprise.role ?? '未分配' }}
        </div>
      </button>
    </div>
    <button
      class="hover:border-primary mt-4 w-full cursor-pointer rounded-lg border border-dashed p-3 text-sm transition-colors"
      type="button"
      @click="emit('create')"
    >
      + 创建新企业
    </button>
    <div class="mt-3 text-center text-sm">
      <span class="vben-link font-normal" @click="emit('back')">返回重新登录</span>
    </div>
  </div>
</template>
