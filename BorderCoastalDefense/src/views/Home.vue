<script setup lang="ts">
// 主页装配：布局壳 + 智能助手启动接线 + 降级横幅 + AI 协同作战控制条与 P0 警报
import { computed, onMounted, onUnmounted } from 'vue'
import { ElNotification } from 'element-plus'
import AppHeader from './components/AppHeader.vue'
import SideNav from './components/SideNav.vue'
import StatCards from './components/StatCards.vue'
import SituationMap from './components/SituationMap.vue'
import TargetTable from './components/TargetTable.vue'
import AlertTimeline from './components/AlertTimeline.vue'
import { useAssistantIntegration, getSilentAuth } from '../assistant/integration'
import { useSituationStore } from '../store/situation'
import { connectSituationStream, type SituationStreamHandle } from '../api/situationWs'
import { startSimulator, stopSimulator, useSimulatorState } from '../api/tracks'

const { sdkPhase, authState, serviceOk, assistantReady, startup, retryAuth, openAssistant } =
  useAssistantIntegration()

const situation = useSituationStore()
const sim = useSimulatorState()

let wsHandle: SituationStreamHandle | null = null
let lastAlarmKey = ''

// P0 到达 → 中央红闪卡（store 10s 自动收起）+ 右上通知（去重：同卡只弹一次）
const alarm = computed(() => situation.state.activeAlarm)
function onAlarmChange(): void {
  const card = alarm.value
  if (!card) {
    lastAlarmKey = ''
    return
  }
  const key = `${card.generated_at}|${card.headline}`
  if (key !== lastAlarmKey) {
    lastAlarmKey = key
    ElNotification({
      title: 'P0 重大态势突变',
      message: card.headline,
      type: 'error',
      duration: 10_000,
    })
  }
}

onMounted(() => {
  void startup()
  const silentAuth = getSilentAuth()
  wsHandle = connectSituationStream(
    () => silentAuth.currentToken?.access_token ?? null,
    (card) => situation.applyCard(card),
    (phase) => situation.setWs(phase),
  )
})

onUnmounted(() => {
  wsHandle?.close()
  stopSimulator()
})

function toggleSim(): void {
  if (sim.running) stopSimulator()
  else {
    const silentAuth = getSilentAuth()
    startSimulator(() => silentAuth.currentToken?.access_token ?? null)
  }
}

const wsLabel = computed(
  () =>
    ({ connecting: '连接中', open: '已连接', reconnecting: '重连中' })[situation.state.ws],
)
const wsTone = computed(() => (situation.state.ws === 'open' ? 'success' : 'info'))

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

const alarmTargets = computed(() => alarm.value?.targets ?? [])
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

        <!-- AI 协同作战控制条 -->
        <div class="bcd-collab">
          <div class="bcd-collab-info">
            <span class="bcd-collab-title">AI 协同作战</span>
            <span class="bcd-collab-sub">
              1Hz 增量航迹 → 海防智能体研判 → 推送门禁 → 三通道态势
            </span>
          </div>
          <div class="bcd-collab-metrics">
            <el-tag :type="wsTone" effect="dark" size="small">态势通道 {{ wsLabel }}</el-tag>
            <span class="bcd-metric">接收卡片 <b>{{ situation.state.totalCards }}</b></span>
            <span v-if="sim.running" class="bcd-metric">
              剧本 <b>{{ sim.tick }}</b>s · 已发 <b>{{ sim.sent }}</b> 点
              <template v-if="sim.failed"> · 失败 <b class="bcd-metric-bad">{{ sim.failed }}</b></template>
            </span>
          </div>
          <el-button
            :type="sim.running ? 'danger' : 'primary'"
            size="small"
            effect="dark"
            @click="toggleSim"
          >
            {{ sim.running ? '停止协同模拟' : '启动协同模拟' }}
          </el-button>
        </div>

        <StatCards />

        <div class="bcd-row">
          <SituationMap class="bcd-row-map" />
          <TargetTable class="bcd-row-table" />
        </div>

        <AlertTimeline />
      </el-main>
    </el-container>

    <!-- P0 中央警报卡（页面级 z-index ≤100；红闪由 keyframes，reduced-motion 停） -->
    <transition name="bcd-alarm">
      <div
        v-if="alarm"
        class="bcd-alarm"
        role="alert"
        @click="situation.clearAlarm()"
        @vue:mounted="onAlarmChange"
        @vue:updated="onAlarmChange"
      >
        <div class="bcd-alarm-head">
          <span class="bcd-alarm-badge">P0</span>
          <span class="bcd-alarm-title">{{ alarm.headline }}</span>
          <span class="bcd-alarm-hint">点击消除 · 10s 自动收起</span>
        </div>
        <div class="bcd-alarm-reason">{{ alarm.reason }}</div>
        <div class="bcd-alarm-targets">
          <div v-for="t in alarmTargets" :key="t.target_id" class="bcd-alarm-target">
            <b>{{ t.target_id }}</b>
            <span>{{ t.flag === 'black' ? '黑名单' : t.flag === 'white' ? '白名单' : '未定性' }}</span>
            <span>{{ t.intent }}</span>
            <span class="bcd-alarm-score">威胁 {{ t.threat_score }}（{{ t.threat_level }}）</span>
          </div>
        </div>
      </div>
    </transition>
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

/* ===== 协同作战控制条 ===== */
.bcd-collab {
  display: flex;
  align-items: center;
  gap: 16px;
  background: var(--bcd-bg-1);
  border: 1px solid var(--bcd-border);
  border-radius: 8px;
  padding: 10px 18px;
  flex-shrink: 0;
}

.bcd-collab-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.bcd-collab-title {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 2px;
}

.bcd-collab-sub {
  font-size: 11px;
  color: var(--bcd-text-muted);
}

.bcd-collab-metrics {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-left: auto;
  flex-wrap: wrap;
}

.bcd-metric {
  font-size: 12px;
  color: var(--bcd-text-muted);
}

.bcd-metric b {
  color: var(--bcd-text);
  font-family: Consolas, monospace;
}

.bcd-metric-bad {
  color: var(--bcd-danger);
}

/* ===== P0 中央警报卡 ===== */
.bcd-alarm {
  position: fixed;
  left: 50%;
  top: 18vh;
  transform: translateX(-50%);
  width: min(560px, 86vw);
  z-index: 90; /* 页面级层，不碰 SDK 99998+ */
  background: rgba(52, 12, 16, 0.96);
  border: 1px solid var(--bcd-danger);
  border-radius: 10px;
  padding: 16px 20px;
  box-shadow: 0 0 40px rgba(255, 92, 92, 0.35);
  cursor: pointer;
  animation: bcd-alarm-flash 1.2s ease-in-out infinite;
}

@keyframes bcd-alarm-flash {
  0%, 100% { box-shadow: 0 0 40px rgba(255, 92, 92, 0.35); }
  50% { box-shadow: 0 0 64px rgba(255, 92, 92, 0.7); }
}

.bcd-alarm-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.bcd-alarm-badge {
  background: var(--bcd-danger);
  color: #fff;
  font-weight: 700;
  font-size: 12px;
  border-radius: 4px;
  padding: 2px 8px;
  letter-spacing: 1px;
}

.bcd-alarm-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--bcd-danger);
  letter-spacing: 1px;
}

.bcd-alarm-hint {
  margin-left: auto;
  font-size: 10px;
  color: var(--bcd-text-muted);
}

.bcd-alarm-reason {
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--bcd-text);
}

.bcd-alarm-targets {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.bcd-alarm-target {
  display: flex;
  gap: 12px;
  font-size: 12px;
  color: var(--bcd-text-muted);
}

.bcd-alarm-target b {
  color: var(--bcd-text);
  min-width: 44px;
}

.bcd-alarm-score {
  margin-left: auto;
  color: var(--bcd-warn);
}

/* 入场/离场过渡 */
.bcd-alarm-enter-active,
.bcd-alarm-leave-active {
  transition: opacity 0.25s ease, transform 0.25s ease;
}

.bcd-alarm-enter-from,
.bcd-alarm-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(-12px);
}

@media (prefers-reduced-motion: reduce) {
  .bcd-alarm {
    animation: none;
  }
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
