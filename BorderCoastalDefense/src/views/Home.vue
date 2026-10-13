<script setup lang="ts">
// 主页装配：布局壳 + 智能助手启动接线 + 降级横幅 + AI 协同作战控制条
// + P0 警报卡（人工关闭 + 处置方案下发）+ 处置方案卡（含关联态势回显）
import { computed, h, onMounted, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox, ElNotification } from 'element-plus'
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

// P0 到达 → 中央红闪卡（人工关闭，不自动消失）+ 右上通知（去重：同卡只弹一次）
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
    (payload) => situation.setCoaResult(payload),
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

// ===== 处置方案链路（P0 卡按钮 → 确认对话框 → WS 上行 → coa_result 方案卡）=====

const coa = computed(() => situation.state.activeCoa)
const coaStatus = computed(() => {
  const card = alarm.value
  return card ? (situation.state.coaByUuid[card.situation_id] ?? null) : null
})

/** 方案按钮文案/禁用（generating/done 禁用，error 可重试） */
const coaButton = computed(() => {
  if (!coaStatus.value) return { label: '处置方案', disabled: false }
  if (coaStatus.value.status === 'generating') return { label: '方案生成中…', disabled: true }
  if (coaStatus.value.status === 'done') return { label: '方案已生成', disabled: true }
  return { label: '重新生成方案', disabled: false }
})

/** 处置建议（动态：源自当前 P0 卡研判数据） */
const coaAdviceLines = computed(() => {
  const card = alarm.value
  if (!card) return [] as string[]
  const lines: string[] = []
  lines.push(
    `综合研判：${card.synthesis?.text ?? '暂无综合结论'}（全域指数 ${card.synthesis?.global_index ?? 0}）`,
  )
  const high = (card.targets ?? []).filter(
    (t) => t.threat_level === 'high' || t.threat_level === 'critical',
  )
  if (high.length > 0) {
    lines.push(
      `高危目标 ${high.length} 个，建议优先处置：${high
        .map((t) => `${t.target_id}（威胁 ${t.threat_score}/${t.threat_level}）`)
        .join('、')}`,
    )
  } else {
    lines.push('当前无高危目标，方案将按总体态势生成')
  }
  if (card.degraded_targets?.length) {
    lines.push(`注意：${card.degraded_targets.join('、')} 研判降级，涉及目标的方案条目可靠性受限`)
  }
  return lines
})

/** 处置约束（静态军事规范文案；归档条按态势动态补 id） */
const COA_CONSTRAINT_LINES = [
  '方案生成后须值班指挥员确认方可下达执行',
  '涉及强制手段须按交战规则（ROE）另行申请授权',
]

async function confirmCoa(): Promise<void> {
  const card = alarm.value
  if (!card) return
  const constraints = [...COA_CONSTRAINT_LINES, `本方案将自动归档并与态势 ${card.situation_id} 关联`]
  const message = h('div', { class: 'bcd-coa-confirm' }, [
    h('p', { class: 'bcd-coa-confirm-title' }, '处置建议'),
    ...coaAdviceLines.value.map((l) => h('p', { class: 'bcd-coa-confirm-line' }, l)),
    h('p', { class: 'bcd-coa-confirm-title bcd-coa-confirm-gap' }, '处置约束'),
    ...constraints.map((l) => h('p', { class: 'bcd-coa-confirm-line' }, l)),
  ])
  try {
    await ElMessageBox.confirm(message, `处置方案下发 · 态势 ${card.situation_id}`, {
      confirmButtonText: '确认下发',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return // 取消下发
  }
  const sent = wsHandle?.sendCoaRequest(card.situation_id) ?? false
  if (!sent) {
    ElMessage.warning('态势通道未连接，请稍后重试')
    return
  }
  situation.setCoaGenerating(card.situation_id)
}

/** 方案正文行（md 标题行识别加粗；不使用 v-html——LLM 输出不注入 DOM） */
const coaMdLines = computed(() => {
  const md = coa.value?.md ?? ''
  return md
    .split('\n')
    .map((raw) => {
      const m = /^#{1,4}\s*(.*)$/.exec(raw.trim())
      return { text: m ? m[1] : raw, heading: Boolean(m) }
    })
    .filter((l) => l.text !== '')
})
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

    <!-- 中央警报/方案堆叠层：P0 警报卡 + 处置方案卡 同屏共显（页面级 z-index ≤100） -->
    <div class="bcd-alarm-stack">
      <!-- P0 警报卡（人工关闭；红闪由 keyframes，reduced-motion 停） -->
      <transition name="bcd-alarm">
        <div
          v-if="alarm"
          class="bcd-alarm"
          role="alert"
          @vue:mounted="onAlarmChange"
          @vue:updated="onAlarmChange"
        >
          <div class="bcd-alarm-head">
            <span class="bcd-alarm-badge">P0</span>
            <span class="bcd-alarm-title">{{ alarm.headline }}</span>
            <span class="bcd-alarm-hint">态势 {{ alarm.situation_id }} · 人工关闭</span>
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
          <div class="bcd-alarm-actions">
            <el-button
              size="small"
              type="danger"
              effect="dark"
              :disabled="coaButton.disabled"
              @click="confirmCoa"
            >
              {{ coaButton.label }}
            </el-button>
            <el-button size="small" @click="situation.clearAlarm()">关闭</el-button>
          </div>
        </div>
      </transition>

      <!-- 处置方案卡（蓝=处置、红=警报；静态信息卡无闪烁动画） -->
      <transition name="bcd-alarm">
        <div v-if="coa" class="bcd-coa" role="region">
          <div class="bcd-coa-head">
            <span class="bcd-coa-badge">COA</span>
            <span class="bcd-coa-title">处置方案 · 态势 {{ coa.situation_id }}</span>
            <button class="bcd-coa-close" type="button" @click="situation.clearCoa()">✕</button>
          </div>

          <!-- 关联态势区：数据由后端从 MySQL 组装（本地 P0 卡可能已关闭/顶替） -->
          <div v-if="coa.card" class="bcd-coa-card">
            <div class="bcd-coa-card-head">
              <span class="bcd-coa-card-badge" :class="`bcd-pri-${coa.card.priority}`">
                {{ coa.card.priority }}
              </span>
              <span class="bcd-coa-card-title">{{ coa.card.headline }}</span>
            </div>
            <div class="bcd-coa-card-meta">
              关联态势 · 生成于 {{ coa.card.generated_at?.replace('T', ' ').slice(0, 19) }}
            </div>
            <div
              v-for="t in coa.card.targets"
              :key="t.target_id"
              class="bcd-alarm-target"
            >
              <b>{{ t.target_id }}</b>
              <span>{{ t.flag === 'black' ? '黑名单' : t.flag === 'white' ? '白名单' : '未定性' }}</span>
              <span>{{ t.intent }}</span>
              <span class="bcd-alarm-score">威胁 {{ t.threat_score }}（{{ t.threat_level }}）</span>
            </div>
          </div>

          <div v-if="coa.error" class="bcd-coa-error">{{ coa.error }}</div>
          <div v-else class="bcd-coa-md">
            <p v-for="(line, i) in coaMdLines" :key="i" :class="{ 'bcd-coa-md-h': line.heading }">
              {{ line.text }}
            </p>
          </div>
        </div>
      </transition>
    </div>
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

/* ===== 中央警报/方案堆叠层（容器负责定位，卡片负责皮肤） ===== */
.bcd-alarm-stack {
  position: fixed;
  left: 50%;
  top: 18vh;
  transform: translateX(-50%);
  width: min(560px, 86vw);
  display: flex;
  flex-direction: column;
  gap: 12px;
  z-index: 90; /* 页面级层，不碰 SDK 99998+ */
  pointer-events: none; /* 容器不吃事件，子卡恢复交互 */
}

/* ===== P0 中央警报卡 ===== */
.bcd-alarm {
  pointer-events: auto;
  background: rgba(52, 12, 16, 0.96);
  border: 1px solid var(--bcd-danger);
  border-radius: 10px;
  padding: 16px 20px;
  box-shadow: 0 0 40px rgba(255, 92, 92, 0.35);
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
  flex-shrink: 0;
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
  flex-shrink: 0;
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

.bcd-alarm-actions {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid rgba(255, 92, 92, 0.25);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

/* ===== 处置方案卡（蓝=处置，与红=警报区分；静态信息卡无闪烁） ===== */
.bcd-coa {
  pointer-events: auto;
  background: rgba(10, 25, 45, 0.96);
  border: 1px solid var(--bcd-accent);
  border-radius: 10px;
  padding: 14px 20px;
  box-shadow: 0 0 32px rgba(64, 158, 255, 0.25);
  max-height: 52vh;
  overflow-y: auto;
}

.bcd-coa-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.bcd-coa-badge {
  background: var(--bcd-accent);
  color: #fff;
  font-weight: 700;
  font-size: 12px;
  border-radius: 4px;
  padding: 2px 8px;
  letter-spacing: 1px;
  flex-shrink: 0;
}

.bcd-coa-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--bcd-accent);
  letter-spacing: 1px;
}

.bcd-coa-close {
  margin-left: auto;
  background: none;
  border: none;
  color: var(--bcd-text-muted);
  font-size: 14px;
  cursor: pointer;
  padding: 2px 6px;
}

.bcd-coa-close:hover {
  color: var(--bcd-text);
}

.bcd-coa-card {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--bcd-border);
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.bcd-coa-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.bcd-coa-card-badge {
  font-weight: 700;
  font-size: 11px;
  border-radius: 3px;
  padding: 1px 6px;
  color: #fff;
}

.bcd-pri-P0 {
  background: var(--bcd-danger);
}

.bcd-pri-P1 {
  background: var(--bcd-warn);
}

.bcd-pri-P2 {
  background: var(--bcd-text-muted);
}

.bcd-coa-card-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--bcd-text);
}

.bcd-coa-card-meta {
  font-size: 10px;
  color: var(--bcd-text-muted);
}

.bcd-coa-error {
  margin-top: 10px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--bcd-danger);
}

.bcd-coa-md {
  margin-top: 10px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--bcd-text);
}

.bcd-coa-md-h {
  font-weight: 700;
  color: var(--bcd-accent);
  margin-top: 8px;
}

.bcd-coa-md p:first-child {
  margin-top: 0;
}

/* 入场/离场过渡 */
.bcd-alarm-enter-active,
.bcd-alarm-leave-active {
  transition: opacity 0.25s ease, transform 0.25s ease;
}

.bcd-alarm-enter-from,
.bcd-alarm-leave-to {
  opacity: 0;
  transform: translateY(-12px);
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

<style>
/* 确认对话框内容（ElMessageBox 挂 body，非 scoped 才能命中） */
.bcd-coa-confirm {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.bcd-coa-confirm-title {
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 2px;
  margin: 0 0 2px;
  color: #303133;
}

.bcd-coa-confirm-gap {
  margin-top: 10px;
}

.bcd-coa-confirm-line {
  font-size: 12px;
  line-height: 1.7;
  margin: 0;
  color: #606266;
  padding-left: 10px;
  border-left: 2px solid #dcdfe6;
}
</style>
