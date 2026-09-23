<template>
  <div class="ba-v3-login-wrap">
    <div class="ba-v3-login-card">
      <header class="ba-v3-login-header">
        <h1 class="ba-v3-login-title">边海防智能助手</h1>
        <p class="ba-v3-login-subtitle">{{ step === 1 ? '请登录以继续' : '选择登录的企业' }}</p>
      </header>

      <!-- Step 1: 凭证 -->
      <el-form
        v-if="step === 1"
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        class="ba-v3-login-form"
        @submit.prevent="handleLogin"
      >
        <el-form-item label="账号" prop="identifier">
          <el-input
            ref="identifierInputRef"
            v-model="form.identifier"
            placeholder="用户名 / 邮箱 / 手机号"
            :disabled="loading"
            autocomplete="username"
            size="large"
          />
        </el-form-item>
        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="至少 8 位"
            show-password
            :disabled="loading"
            autocomplete="current-password"
            size="large"
            @keyup.enter="handleLogin"
          />
        </el-form-item>
        <el-button
          type="primary"
          :loading="loading"
          :disabled="retryCountdown > 0"
          class="ba-v3-login-btn"
          size="large"
          @click="handleLogin"
        >
          {{ retryCountdown > 0 ? `${retryCountdown}s 后重试` : '登 录' }}
        </el-button>

        <div v-if="isDev" class="ba-v3-login-dev">
          <el-divider>开发调试</el-divider>
          <el-button plain size="default" class="ba-v3-login-btn" :disabled="loading" @click="handleBootstrap">
            一键 bootstrap（demo）
          </el-button>
        </div>
      </el-form>

      <!-- Step 2: 选企业 -->
      <div v-else-if="step === 2" class="ba-v3-login-enterprise">
        <div class="ba-v3-enterprise-list">
          <div
            v-for="ent in auth.pendingEnterprises"
            :key="ent.id"
            class="ba-v3-enterprise-item"
            :class="{ active: selectedEntId === ent.id }"
            role="button"
            tabindex="0"
            :aria-pressed="selectedEntId === ent.id"
            @click="selectedEntId = ent.id"
            @dblclick="onEnterpriseDblClick(ent.id)"
            @keydown.enter.prevent="onEnterpriseDblClick(ent.id)"
            @keydown.space.prevent="onEnterpriseDblClick(ent.id)"
          >
            <div class="ba-v3-enterprise-name">{{ ent.name }}</div>
            <div class="ba-v3-enterprise-meta">
              <span class="ba-v3-enterprise-slug">{{ ent.slug }}</span>
              <span v-if="ent.role" class="ba-v3-enterprise-role">{{ ent.role }}</span>
            </div>
          </div>
        </div>
        <div class="ba-v3-login-actions">
          <el-button :disabled="loading" size="large" @click="backToStep1">返回</el-button>
          <el-button
            type="primary"
            :loading="loading"
            :disabled="!selectedEntId"
            size="large"
            @click="handleLoginEnterprise"
          >
            确认登录
          </el-button>
        </div>
        <p class="ba-v3-login-tip">双击企业卡片可快速登录</p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onUnmounted } from 'vue'
import { type FormInstance, type FormRules, type InputInstance } from 'element-plus'
import { useAuthStore } from './store'
import { useNotify } from '@/core/notify'
import * as authApi from './api'
import { ApiError, friendlyMessage } from '@/core/errors/apiError'

const notify = useNotify()

const auth = useAuthStore()
const isDev = import.meta.env.DEV
const formRef = ref<FormInstance>()
const identifierInputRef = ref<InputInstance>()
const step = ref<1 | 2>(1)
const loading = ref(false)
const selectedEntId = ref<number | null>(null)
const retryCountdown = ref(0)
let retryTimer: ReturnType<typeof setInterval> | null = null

const form = reactive({ identifier: '', password: '' })
const rules: FormRules = {
  identifier: [{ required: true, message: '请输入账号', trigger: 'blur' }],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 8, message: '密码至少 8 位', trigger: 'blur' },
  ],
}

function startRetryCountdown(sec: number) {
  retryCountdown.value = sec
  if (retryTimer) clearInterval(retryTimer)
  retryTimer = setInterval(() => {
    retryCountdown.value--
    if (retryCountdown.value <= 0 && retryTimer) {
      clearInterval(retryTimer)
      retryTimer = null
    }
  }, 1000)
}

async function handleLogin() {
  if (!formRef.value) return
  try {
    await formRef.value.validate()
  } catch {
    return
  }
  loading.value = true
  try {
    const resp = await auth.login(form.identifier.trim(), form.password)
    if (!resp.enterprises.length) {
      // 前端兜底：login() 已抛 no_enterprise，理论上不会走到这
      notify.error('未加入任何企业，请联系管理员', { category: 'auth', code: 'auth.login.no_enterprise' })
      return
    }
    selectedEntId.value = resp.enterprises[0].id
    step.value = 2
  } catch (e) {
    handleError(e)
    // 提交失败：焦点回账号输入框，便于直接修改重试（键盘用户无需重新定位）
    identifierInputRef.value?.focus()
  } finally {
    loading.value = false
  }
}

async function handleLoginEnterprise() {
  if (!selectedEntId.value) return
  await doLoginEnterprise(selectedEntId.value)
}

async function onEnterpriseDblClick(entId: number) {
  if (loading.value) return
  selectedEntId.value = entId
  await doLoginEnterprise(entId)
}

async function doLoginEnterprise(entId: number) {
  loading.value = true
  try {
    await auth.loginEnterprise(entId)
    const entName = auth.enterprise?.name || ''
    notify.success(entName ? `欢迎，${entName}` : '登录成功', { category: 'auth', code: 'auth.login.success' })
  } catch (e) {
    handleError(e)
  } finally {
    loading.value = false
  }
}

function backToStep1() {
  step.value = 1
  selectedEntId.value = null
  auth.pendingEnterprises = []
}

async function handleBootstrap() {
  loading.value = true
  try {
    // bootstrap 直接拿 TokenOut（无 step1）；先把 identifier 塞进 pending，让 applyTokens 能解析 username
    auth.pendingIdentifier = 'admin'
    const tokenOut = await authApi.bootstrap({
      username: 'admin',
      email: 'admin@example.com',
      password: 'admin123',
      enterprise_name: '天和防务',
      enterprise_slug: 'tianhe',
    })
    auth.applyTokens(tokenOut, undefined)
    notify.success('bootstrap 成功', { category: 'auth', code: 'auth.bootstrap.success' })
  } catch (e) {
    handleError(e)
  } finally {
    loading.value = false
  }
}

function handleError(e: unknown) {
  if (e instanceof ApiError) {
    if (e.retryAfter && e.retryAfter > 0) {
      startRetryCountdown(e.retryAfter)
      notify.error(`请求过于频繁，${e.retryAfter} 秒后重试`, { category: 'auth', code: 'auth.rate_limit.exceeded' })
      return
    }
    notify.error(friendlyMessage(e), { category: 'auth', code: 'auth.login.failed' })
  } else if (e instanceof Error) {
    if (e.message === 'no_enterprise') {
      notify.error('未加入任何企业，请联系管理员', { category: 'auth', code: 'auth.login.no_enterprise' })
      return
    }
    notify.error(e.message, { category: 'auth', code: 'auth.login.unknown_error' })
  } else {
    notify.error('未知错误', { category: 'auth', code: 'auth.login.unknown_error' })
  }
}

onUnmounted(() => {
  if (retryTimer) clearInterval(retryTimer)
})
</script>

<style scoped lang="scss">
.ba-v3-login-wrap {
  position: fixed;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--ba-spa-bg);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  // 与 Panel 一致的毛玻璃背景（弱网格）
  background-image:
    radial-gradient(circle at 20% 20%, var(--ba-brand-dim), transparent 40%),
    radial-gradient(circle at 80% 80%, var(--ba-accent-dim), transparent 40%);
}

.ba-v3-login-card {
  position: relative;
  width: 380px;
  max-width: calc(100vw - 32px);
  background: var(--ba-dialog-bg);
  border: 1px solid var(--ba-dialog-border);
  border-radius: var(--ba-radius-lg);
  box-shadow: var(--ba-shadow-md);
  padding: 32px 28px 24px;
  overflow: hidden;
}

// 顶部彩虹线（与 Panel 完全一致）
.ba-v3-login-card::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 2px;
  background: linear-gradient(90deg, transparent, var(--ba-accent-brand), var(--ba-accent-accent), transparent);
  z-index: 10;
  pointer-events: none;
}

.ba-v3-login-header {
  margin-bottom: 24px;
  text-align: center;
}

.ba-v3-login-title {
  margin: 0 0 6px;
  font-size: 18px;
  font-weight: 600;
  color: var(--ba-card-text);
  letter-spacing: 0.3px;
}

.ba-v3-login-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--ba-card-muted);
}

.ba-v3-login-form {
  :deep(.el-form-item__label) {
    color: var(--ba-card-text);
    font-size: 13px;
    padding-bottom: 4px;
  }
  :deep(.el-input__wrapper) {
    // 跨主题恒定：登录凭证输入框所有主题统一纯白底（用户指定，不随 input 主题令牌走）
    background: #ffffff;
    border: 1px solid var(--ba-input-border);
    box-shadow: none;
    &:hover {
      border-color: var(--ba-button-primary);
    }
    &.is-focus {
      border-color: var(--ba-button-primary);
      // 焦点光晕随浅实心描边档（glow 派生已退役）
      box-shadow: 0 0 0 2px var(--ba-button-light-border, rgba(59, 130, 246, 0.3));
    }
  }
  :deep(.el-input__inner) {
    // 跨主题恒定：底色恒白后文字恒深墨色（深色主题原 #e2e8f0 在白底不可读）
    color: #0f172a;
    &::placeholder {
      color: var(--ba-input-placeholder);
    }
  }
  // 浏览器 autofill 底色（Edge 淡蓝 / Chrome 淡黄）与恒白设计冲突：
  // -webkit-autofill 的 UA 底色用 background-color 覆盖不掉，唯一可靠手段是
  // 大偏移 inset box-shadow 垫白；文字/光标色被 UA 改写也一并对齐恒定深墨色
  :deep(.el-input__inner:-webkit-autofill) {
    box-shadow: 0 0 0 1000px #ffffff inset !important;
    -webkit-text-fill-color: #0f172a;
    caret-color: #0f172a;
    // 冻结 autofill 动画期间 UA 底色的短暂回弹（经典 9999s 手法）
    transition: background-color 9999s ease-out;
  }
}

.ba-v3-login-btn {
  width: 100%;
  margin-top: 4px;
}

.ba-v3-login-dev {
  margin-top: 18px;
  :deep(.el-divider__text) {
    background: var(--ba-dialog-bg);
    color: var(--ba-card-muted);
    font-size: 12px;
  }
  .ba-v3-login-btn {
    margin-top: 4px;
  }
}

.ba-v3-login-enterprise {
  display: flex;
  flex-direction: column;
}

.ba-v3-enterprise-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 16px;
  max-height: 280px;
  overflow-y: auto;
}

.ba-v3-enterprise-item {
  padding: 12px 14px;
  background: var(--ba-card-hover-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: var(--ba-radius-sm);
  cursor: pointer;
  transition: all 0.15s var(--ba-transition);
  &:hover {
    background: var(--ba-card-bg);
    border-color: var(--ba-button-light-border, var(--ba-button-primary));
  }
  // 企业选中卡归浅实心级：tint 底 + 浅实心描边，随浅实心配置联动
  &.active {
    border-color: var(--ba-button-light-border, var(--ba-button-primary));
    background: var(--ba-button-light-bg, rgba(59, 130, 246, 0.1));
  }
}

.ba-v3-enterprise-name {
  color: var(--ba-card-text);
  font-size: 14px;
  font-weight: 500;
}

.ba-v3-enterprise-meta {
  margin-top: 4px;
  display: flex;
  gap: 8px;
  align-items: center;
}

.ba-v3-enterprise-slug {
  color: var(--ba-card-muted);
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}

.ba-v3-enterprise-role {
  color: var(--ba-accent-accent);
  font-size: 11px;
  padding: 1px 6px;
  background: var(--ba-accent-dim);
  border-radius: var(--ba-radius-sm);
}

.ba-v3-login-actions {
  display: flex;
  gap: 8px;
  .el-button {
    flex: 1;
  }
}

.ba-v3-login-tip {
  margin: 12px 0 0;
  text-align: center;
  font-size: 11px;
  color: var(--ba-card-muted);
}
</style>
