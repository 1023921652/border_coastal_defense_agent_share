<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue'
import { confirmBox } from '@/core/confirm-box'
import LoginView from '@/modules/auth/LoginView.vue'
import Panel from './components/Panel.vue'
import Fab from './components/Fab.vue'
import { useChatStore } from '@/modules/chat/store'
import { useAuthStore } from '@/modules/auth/store'
import { useNotify } from '@/core/notify'
import { bootstrapApp } from './bootstrap'
import { installEmbedChannel } from './composables/useEmbedChannel'

const chat = useChatStore()
const auth = useAuthStore()
const notify = useNotify()

// 装配（setup 顶层同步执行：子组件 Panel 的 onMounted 早于本组件，
// auth-context 注册必须先于它的任何网络请求）
bootstrapApp()

// 多 tab 同步：localStorage 被其他 tab 清除时本 tab 也退出
function onStorage(e: StorageEvent) {
  if (e.key === 'v3_refresh_token' && e.newValue === null && auth.accessToken) {
    auth.clearAuth()
  }
}

// 全局认证错误 watch：触发 ElMessage（避免每个调用点重复提示）
watch(
  () => auth.lastAuthError,
  (msg) => {
    if (msg) {
      notify.warning(msg, { category: 'auth', code: 'auth.session.expired' })
      auth.setLastAuthError(null)
    }
  },
)

// 登录态翻转时的主题加载/重置 + 聊天历史初始化已由 installSessionWatcher 统一接管

async function handleLogout() {
  try {
    await confirmBox('确定退出登录吗？', '提示', { type: 'warning' })
  } catch {
    return
  }
  // 清内存（保留 localStorage 历史，下次登录可恢复）；后端 logout 失败不阻塞本地清理
  chat.clearMemory()
  await auth.logout()
}

onMounted(() => {
  window.addEventListener('storage', onStorage)
  // 装上 embed channel 便于在 iframe 里调试
  installEmbedChannel()
})

onUnmounted(() => {
  window.removeEventListener('storage', onStorage)
})
</script>

<template>
  <LoginView v-if="!auth.isAuthed" />
  <div v-else class="ba-v3-spa-shell">
    <!-- SPA demo 顶部 banner（类似 v3 demo 页） -->
    <header class="ba-v3-spa-header">
      <h1>边海防智能助手</h1>
      <span>独立演示页面</span>
      <span class="ba-v3-user-badge">
        {{ auth.user?.username || '未命名' }}
        <template v-if="auth.enterprise?.name">@ {{ auth.enterprise.name }}</template>
      </span>
      <button class="ba-v3-logout-btn" @click="handleLogout">退出</button>
    </header>

    <!-- 主区域：卡片引导（仿 v3 demo） -->
    <main class="ba-v3-spa-body">
      <div class="ba-v3-spa-card">
        <h2>助手已就绪</h2>
        <p>
          点击右下角按钮打开助手面板。<br />
          支持态势分析、威胁评估、数据查询、应急响应等功能。
        </p>
        <div class="ba-v3-spa-features">
          <div class="ba-v3-spa-feature">
            <strong>态势分析</strong>
            综合态势、边防/海防/空防、威胁评估
          </div>
          <div class="ba-v3-spa-feature">
            <strong>数据查询</strong>
            目标探测、设备状态、告警记录
          </div>
          <div class="ba-v3-spa-feature">
            <strong>态势预测</strong>
            威胁趋势、明日预测、季节性提醒
          </div>
          <div class="ba-v3-spa-feature">
            <strong>应急响应</strong>
            分级预警、响应策略、设备诊断
          </div>
        </div>
      </div>
    </main>

    <!-- FAB + Panel（embed 模式形态） -->
    <Fab />
    <Panel />
  </div>
</template>

<style scoped lang="scss">
.ba-v3-spa-shell {
  width: 100%;
  height: 100vh;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  background: var(--ba-spa-bg);
}

.ba-v3-spa-header {
  background: var(--ba-spa-header-bg);
  padding: 16px 24px;
  border-bottom: 1px solid var(--ba-spa-header-border);
  display: flex;
  align-items: center;
  gap: 12px;
}

.ba-v3-spa-header h1 {
  font-size: var(--ba-font-xl);
  color: var(--ba-spa-header-title);
  margin: 0;
}

.ba-v3-spa-header span {
  font-size: 13px;
  color: var(--ba-spa-header-text);
}

.ba-v3-user-badge {
  margin-left: auto;
  color: var(--ba-spa-header-text);
  font-size: 13px;
}

.ba-v3-logout-btn {
  background: transparent;
  border: 1px solid var(--ba-spa-header-border);
  color: var(--ba-spa-header-text);
  padding: 4px 12px;
  border-radius: var(--ba-radius-sm);
  cursor: pointer;
  font-size: 12px;
  &:hover {
    border-color: var(--ba-spa-danger);
    color: var(--ba-spa-danger);
  }
}

.ba-v3-spa-body {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px;
}

.ba-v3-spa-card {
  background: var(--ba-spa-card-bg);
  border: 1px solid var(--ba-spa-card-border);
  border-radius: var(--ba-radius-lg);
  padding: 48px;
  max-width: 600px;
  text-align: center;
}

.ba-v3-spa-card h2 {
  font-size: 24px;
  margin: 0 0 16px;
  color: var(--ba-spa-card-title);
}

.ba-v3-spa-card p {
  font-size: var(--ba-font-base);
  color: var(--ba-spa-card-text);
  line-height: 1.8;
  margin: 0 0 24px;
}

.ba-v3-spa-features {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  text-align: left;
}

.ba-v3-spa-feature {
  background: var(--ba-spa-feature-bg);
  border-radius: var(--ba-radius-sm);
  padding: 12px;
  font-size: 13px;
  color: var(--ba-spa-card-text);
}

.ba-v3-spa-feature strong {
  color: var(--ba-spa-accent);
  display: block;
  margin-bottom: 4px;
}
</style>
