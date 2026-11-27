<script setup lang="ts">
// 自动登录门：登录页已删（演示形态），未认证态的唯一 UI——
// pending 显示全屏 loading；失败显示 autoLoginError + 人工重试按钮
// （不自动重试：login 族端点限流 20 次/分钟，连打会 429 风暴）
import { useAuthStore } from '@/modules/auth/store'

const auth = useAuthStore()

async function retry() {
  await auth.autoLogin()
}
</script>

<template>
  <div class="ba-v3-autologin-gate">
    <div v-if="auth.autoLoginPending" class="gate-loading">
      <span class="gate-spinner" aria-hidden="true" />
      <p>正在自动登录…</p>
    </div>
    <div v-else class="gate-error">
      <p class="gate-error-msg">{{ auth.autoLoginError || '自动登录失败' }}</p>
      <button class="gate-retry-btn" :disabled="auth.autoLoginPending" @click="retry">
        重试
      </button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.ba-v3-autologin-gate {
  width: 100%;
  height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--ba-spa-bg);
}

.gate-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
  color: var(--ba-spa-card-text);

  p {
    margin: 0;
    font-size: 14px;
  }
}

.gate-spinner {
  width: 32px;
  height: 32px;
  border: 3px solid var(--ba-spa-card-border);
  border-top-color: var(--ba-spa-accent);
  border-radius: 50%;
  animation: gate-spin 0.9s linear infinite;
}

@keyframes gate-spin {
  to {
    transform: rotate(360deg);
  }
}

.gate-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 20px;
  max-width: 480px;
  padding: 32px 40px;
  background: var(--ba-spa-card-bg);
  border: 1px solid var(--ba-spa-card-border);
  border-radius: var(--ba-radius-lg);
}

.gate-error-msg {
  margin: 0;
  font-size: 14px;
  line-height: 1.8;
  color: var(--ba-spa-card-text);
  text-align: center;
}

.gate-retry-btn {
  background: var(--ba-spa-accent);
  border: none;
  color: #fff;
  padding: 8px 32px;
  border-radius: var(--ba-radius-sm);
  cursor: pointer;
  font-size: 14px;

  &:hover {
    opacity: 0.9;
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
}
</style>
