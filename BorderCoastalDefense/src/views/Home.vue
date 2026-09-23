<script setup lang="ts">
// 主页装配：布局壳 + 智能助手启动接线 + 降级横幅
import { computed, onMounted } from 'vue'
import AppHeader from './components/AppHeader.vue'
import SideNav from './components/SideNav.vue'
import StatCards from './components/StatCards.vue'
import SituationMap from './components/SituationMap.vue'
import TargetTable from './components/TargetTable.vue'
import AlertTimeline from './components/AlertTimeline.vue'
import { useAssistantIntegration } from '../assistant/integration'

const { sdkPhase, authState, serviceOk, assistantReady, startup, retryAuth, openAssistant } =
  useAssistantIntegration()

onMounted(() => {
  void startup()
})

// 降级横幅（最高优先级仅一条：SDK 失败 > 认证熔断 > 后端离线）
type Banner = 'none' | 'sdkFailed' | 'authFailed' | 'backendDown'
const banner = computed<Banner>(() => {
  if (sdkPhase.value === 'failed') return 'sdkFailed'
  if (authState.value === 'authFailed') return 'authFailed'
  if (authState.value === 'backendDown') return 'backendDown'
  return 'none'
})

function reloadPage(): void {
  window.location.reload()
}
</script>

<template>
  <el-container class="bcd-shell">
    <el-header height="64px" class="bcd-header">
      <AppHeader
        :service-ok="serviceOk"
        :assistant-ready="assistantReady"
        @open-assistant="openAssistant"
      />
    </el-header>

    <el-container class="bcd-body">
      <el-aside width="200px" class="bcd-aside">
        <SideNav />
      </el-aside>

      <el-main class="bcd-main">
        <el-alert
          v-if="banner === 'sdkFailed'"
          type="error"
          show-icon
          :closable="false"
          class="bcd-banner"
          title="智能助手加载失败"
          description="SDK 产物缺失或版本不匹配；运行期不可热重建，请刷新页面重试（刷新前请确认已运行 npm run sync:assistant）。"
        >
          <el-button size="small" type="primary" @click="reloadPage">刷新页面重试</el-button>
        </el-alert>

        <el-alert
          v-else-if="banner === 'authFailed'"
          type="error"
          show-icon
          :closable="false"
          class="bcd-banner"
          title="智能助手认证失败"
          description="静默认证凭据被拒绝（连续重登达上限已熔断）。请核对 .env 中的账号配置后重试。"
        >
          <el-button size="small" type="primary" @click="retryAuth">重试</el-button>
        </el-alert>

        <el-alert
          v-else-if="banner === 'backendDown'"
          type="warning"
          show-icon
          :closable="false"
          class="bcd-banner"
          title="后端服务离线"
          description="正在每 30 秒自动重连；恢复后将自动完成登录。主页态势数据为演示占位，不受影响。"
        />

        <StatCards />

        <div class="bcd-row">
          <SituationMap class="bcd-row-map" />
          <TargetTable class="bcd-row-table" />
        </div>

        <AlertTimeline />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.bcd-shell {
  height: 100vh;
}

.bcd-header {
  padding: 0;
  border-bottom: 1px solid var(--bcd-border);
  z-index: 100; /* z-index 纪律：页面元素 ≤ 100（SDK Panel 99998 / FAB 99999 在上） */
}

.bcd-aside {
  overflow: hidden;
}

.bcd-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px;
}

.bcd-banner {
  flex-shrink: 0;
}

.bcd-row {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 4fr);
  gap: 14px;
  align-items: stretch;
}

.bcd-row-map,
.bcd-row-table {
  min-width: 0;
}

@media (max-width: 1200px) {
  .bcd-row {
    grid-template-columns: 1fr;
  }
}
</style>
