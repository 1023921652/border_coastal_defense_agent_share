<script lang="ts" setup>
import { computed } from 'vue';

import { useUserStore } from '@vben/stores';

import { ElCard, ElTag } from 'element-plus';

defineOptions({ name: 'HomePage' });

const userStore = useUserStore();

const roles = computed(() => userStore.userInfo?.roles ?? []);
</script>

<template>
  <div class="p-4">
    <ElCard>
      <template #header>
        <span class="text-lg font-semibold">智能体运维管理平台</span>
      </template>
      <div class="flex flex-col gap-3">
        <div>
          欢迎，<span class="font-medium">{{ userStore.userInfo?.realName }}</span>
          （{{ userStore.userInfo?.username }}）
        </div>
        <div v-if="userStore.userInfo?.desc">
          当前企业：{{ userStore.userInfo.desc }}
        </div>
        <div v-if="roles.length > 0" class="flex items-center gap-2">
          <span>角色：</span>
          <ElTag v-for="role in roles" :key="role" size="small">{{ role }}</ElTag>
        </div>
        <div class="text-muted-foreground mt-2 text-sm">
          本平台用于智能体的运行维护管理，包括用户注册、企业开通与登录认证。
          更多管理功能将在后续阶段提供。
        </div>
      </div>
    </ElCard>
  </div>
</template>
