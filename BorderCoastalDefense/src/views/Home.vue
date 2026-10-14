<script setup lang="ts">
// 主页装配：布局壳 + 智能助手启动接线 + 降级横幅 + AI 协同作战控制条
// + P0 警报卡（人工关闭 + 处置方案下发）+ P1 提示卡（黄色 10s 自动隐藏）
// + 处置方案卡（含关联态势回显）
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElNotification } from 'element-plus'
import AppHeader from './components/AppHeader.vue'
import SideNav from './components/SideNav.vue'
import StatCards from './components/StatCards.vue'
import SituationMap from './components/SituationMap.vue'
import TargetTable from './components/TargetTable.vue'
import AlertTimeline from './components/AlertTimeline.vue'
import CardTargetTable from './components/CardTargetTable.vue'
import { useAssistantIntegration, getSilentAuth } from '../assistant/integration'
import { useSituationStore, type SituationCard } from '../store/situation'
import { connectSituationStream, type SituationStreamHandle } from '../api/situationWs'
import { startSimulator, stopSimulator, useSimulatorState } from '../api/tracks'
import { useCardWindows } from '../composables/useCardWindows'

const { sdkPhase, authState, serviceOk, assistantReady, startup, retryAuth, openAssistant } =
  useAssistantIntegration()

const situation = useSituationStore()
const sim = useSimulatorState()
// 三卡浮动窗口：拖动（卡头把手）/ 堆叠 / 激活置顶
const { cardWins, cardStyle, bringToFront, onCardDown, onHeadDown, onHeadMove, onHeadUp } =
  useCardWindows()

let wsHandle: SituationStreamHandle | null = null
let lastAlarmKey = ''

// P0 到达 → 中央红闪卡（人工关闭，不自动消失）+ 右上通知（去重：同卡只弹一次）
const alarm = computed(() => situation.state.activeAlarm)
// 流水条目「显示态势」→ 回看卡（独立于实时通道，静态快照）
const inspectCard = computed(() => situation.state.inspectCard)
// P1 到达 → 黄色提示卡（store 10s timer 自动隐藏，新 P1 顶替旧的）
const p1Card = computed(() => situation.state.activeP1)
const p1Targets = computed(() => p1Card.value?.targets ?? [])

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
  if (elapsedTimer !== undefined) window.clearInterval(elapsedTimer)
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

// ===== 态势持续计时器（P0 主计时 / P1 hint 小计时）=====
// 基于绝对时间差（非累加器）：浏览器后台标签节流 interval 慢跑时，回前台
// 自动校准不积误差。nowTs 每秒 tick 一次驱动全卡重算。
const nowTs = ref(Date.now())
let elapsedTimer: number | undefined

onMounted(() => {
  elapsedTimer = window.setInterval(() => {
    nowTs.value = Date.now()
  }, 1000)
})

/** 卡推送至今的毫秒数；generated_at 非法（NaN）返回 null → UI 显示 --:-- */
function elapsedMs(card: SituationCard): number | null {
  const t = new Date(card.generated_at).getTime()
  if (Number.isNaN(t)) return null
  // 前后端时钟偏差产生负值时钳 0
  return Math.max(0, nowTs.value - t)
}

function fmtElapsed(ms: number): string {
  const s = Math.floor(ms / 1000)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const ss = s % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(ss)}` : `${pad(m)}:${pad(ss)}`
}

function elapsedText(card: SituationCard | null | undefined): string {
  if (!card) return '--:--'
  const ms = elapsedMs(card)
  return ms === null ? '--:--' : fmtElapsed(ms)
}

/** 分级高亮：<60s 黄（新态势）/ ≥60s 红（持续未处置，紧迫感升级） */
function elapsedClass(card: SituationCard | null | undefined): string {
  const ms = card ? elapsedMs(card) : null
  return ms !== null && ms >= 60_000 ? 'is-urgent' : 'is-recent'
}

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

/** 处置建议（动态：源自该态势卡研判数据——P0 卡/流水条目共用） */
function adviceLines(card: SituationCard): string[] {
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
}

/** 处置约束（静态军事规范文案；归档条按态势动态补 id） */
const COA_CONSTRAINT_LINES = [
  '方案生成后须值班指挥员确认方可下达执行',
  '涉及强制手段须按交战规则（ROE）另行申请授权',
]

// 下发确认弹窗（ElDialog 深色军事风）：card 持有发起下发的态势卡
const coaDialog = reactive({
  visible: false,
  card: null as SituationCard | null,
  suggestion: '',
  constraints: '',
})

/** 打开下发确认弹窗（P0 卡按钮 / 研判流水条目按钮共用入口）
 *
 * 处置建议与处置约束均为可编辑输入：建议预填系统研判建议（adviceLines）、
 * 约束预填军事规范文案 + 归档条，值班员可增删改形成人工指令与约束，均随
 * coa_request 上行注入方案生成智能体；允许留空/清空（建议空则按态势数据
 * 直接生成）。textarea 与 coaDialog v-model 双向绑定，无闭包同步时序问题。 */
function openCoaDialog(card: SituationCard): void {
  coaDialog.card = card
  coaDialog.suggestion = adviceLines(card).join('\n')
  coaDialog.constraints = [
    ...COA_CONSTRAINT_LINES,
    `本方案将自动归档并与态势 ${card.situation_id} 关联`,
  ].join('\n')
  coaDialog.visible = true
}

/** 确认下发：WS 上行 coa_request；未连接不关弹窗（值班员输入保留，恢复后直接重发） */
function submitCoa(): void {
  const card = coaDialog.card
  if (!card) return
  const sent =
    wsHandle?.sendCoaRequest(
      card.situation_id,
      coaDialog.suggestion.trim(),
      coaDialog.constraints.trim(),
    ) ?? false
  if (!sent) {
    ElMessage.warning('态势通道未连接，请稍后重试')
    return
  }
  situation.setCoaGenerating(card.situation_id)
  coaDialog.visible = false
}

/** 流水条目「生成/重新生成处置方案」：凭 sid 找卡走同一确认流 */
function onTimelineGenerate(situationId: string): void {
  const card = situation.state.cards.find((c) => c.situation_id === situationId)
  if (!card) {
    ElMessage.warning('该态势已不在流水中，请从最新卡片操作')
    return
  }
  openCoaDialog(card)
}

/** 流水条目「显示态势」：弹出该态势完整回看卡（弹出即置顶） */
function onTimelineInspect(situationId: string): void {
  const card = situation.state.cards.find((c) => c.situation_id === situationId)
  if (!card) {
    ElMessage.warning('该态势已不在流水中')
    return
  }
  situation.inspect(card)
  bringToFront('inspect')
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

        <AlertTimeline :on-generate="onTimelineGenerate" :on-inspect="onTimelineInspect" />
      </el-main>
    </el-container>

    <!-- 中央警报/方案堆叠层：P0 警报卡 + 处置方案卡 同屏共显（页面级 z-index ≤100） -->
    <!-- 全屏红色氛围光：P0 存在期间与卡同频脉冲（不拦截交互，z 89 < 卡 90） -->
    <transition name="bcd-alarm">
      <div v-if="alarm" class="bcd-alarm-glow" aria-hidden="true" />
    </transition>
    <div class="bcd-alarm-stack">
      <!-- 处置方案卡（堆叠最上层：方案生成后值班员优先读方案，态势卡退居其下；
           蓝=处置、红=警报；静态信息卡无闪烁动画；卡头可拖动/按下置顶） -->
      <transition name="bcd-alarm">
        <div
          v-if="coa"
          class="bcd-coa"
          :class="{ 'is-float': cardWins.coa.dragged }"
          :style="cardStyle('coa')"
          role="region"
          @pointerdown="onCardDown($event, 'coa')"
        >
          <div
            class="bcd-coa-head"
            @pointerdown="onHeadDown($event, 'coa')"
            @pointermove="onHeadMove($event)"
            @pointerup="onHeadUp($event)"
            @pointercancel="onHeadUp($event)"
          >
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
            <CardTargetTable :targets="coa.card.targets" compact />
          </div>

          <div v-if="coa.error" class="bcd-coa-error">{{ coa.error }}</div>
          <div v-else class="bcd-coa-md">
            <p v-for="(line, i) in coaMdLines" :key="i" :class="{ 'bcd-coa-md-h': line.heading }">
              {{ line.text }}
            </p>
          </div>
        </div>
      </transition>

      <!-- P0 警报卡（半屏大卡，人工关闭；红闪由 keyframes，reduced-motion 停；
           卡头可拖动/按下置顶） -->
      <transition name="bcd-alarm">
        <div
          v-if="alarm"
          class="bcd-alarm"
          :class="{ 'is-float': cardWins.alarm.dragged }"
          :style="cardStyle('alarm')"
          role="alert"
          @pointerdown="onCardDown($event, 'alarm')"
          @vue:mounted="onAlarmChange"
          @vue:updated="onAlarmChange"
        >
          <div
            class="bcd-alarm-head"
            @pointerdown="onHeadDown($event, 'alarm')"
            @pointermove="onHeadMove($event)"
            @pointerup="onHeadUp($event)"
            @pointercancel="onHeadUp($event)"
          >
            <span class="bcd-alarm-badge">P0</span>
            <span class="bcd-alarm-title">{{ alarm.headline }}</span>
            <span class="bcd-alarm-hint">态势 {{ alarm.situation_id }} · 人工关闭</span>
          </div>
          <div class="bcd-alarm-elapsed" :class="elapsedClass(alarm)" role="timer">
            <span class="bcd-alarm-elapsed-label">距离推送过去</span>
            <span class="bcd-alarm-elapsed-time">{{ elapsedText(alarm) }}</span>
          </div>
          <div class="bcd-alarm-reason">{{ alarm.reason }}</div>
          <div class="bcd-alarm-targets">
            <CardTargetTable :targets="alarmTargets" />
          </div>
          <div class="bcd-alarm-actions">
            <el-button
              type="danger"
              effect="dark"
              :disabled="coaButton.disabled"
              @click="alarm && openCoaDialog(alarm)"
            >
              {{ coaButton.label }}
            </el-button>
            <el-button @click="situation.clearAlarm()">关闭</el-button>
          </div>
        </div>
      </transition>

      <!-- P1 提示卡（黄=一般变化；与 P0 同规格大卡，人工关闭；
           卡头可拖动/按下置顶） -->
      <transition name="bcd-alarm">
        <div
          v-if="p1Card"
          class="bcd-p1"
          :class="{ 'is-float': cardWins.p1.dragged }"
          :style="cardStyle('p1')"
          role="status"
          @pointerdown="onCardDown($event, 'p1')"
        >
          <div
            class="bcd-p1-head"
            @pointerdown="onHeadDown($event, 'p1')"
            @pointermove="onHeadMove($event)"
            @pointerup="onHeadUp($event)"
            @pointercancel="onHeadUp($event)"
          >
            <span class="bcd-p1-badge">P1</span>
            <span class="bcd-p1-title">{{ p1Card.headline }}</span>
            <span class="bcd-p1-hint">态势 {{ p1Card.situation_id }} · 人工关闭</span>
          </div>
          <div class="bcd-alarm-elapsed" :class="elapsedClass(p1Card)" role="timer">
            <span class="bcd-alarm-elapsed-label">距离推送过去</span>
            <span class="bcd-alarm-elapsed-time">{{ elapsedText(p1Card) }}</span>
          </div>
          <div class="bcd-p1-reason">{{ p1Card.reason }}</div>
          <div class="bcd-p1-targets">
            <CardTargetTable :targets="p1Targets" />
          </div>
          <div class="bcd-p1-actions">
            <el-button @click="situation.clearP1()">关闭</el-button>
          </div>
        </div>
      </transition>

      <!-- 态势回看卡（流水「显示态势」弹出；静态快照无闪烁动画，皮肤按原
           priority 红/黄；卡头可拖动/按下置顶） -->
      <transition name="bcd-alarm">
        <div
          v-if="inspectCard"
          class="bcd-inspect"
          :class="[`bcd-inspect--${inspectCard.priority}`, { 'is-float': cardWins.inspect.dragged }]"
          :style="cardStyle('inspect')"
          role="region"
          @pointerdown="onCardDown($event, 'inspect')"
        >
          <div
            class="bcd-inspect-head"
            @pointerdown="onHeadDown($event, 'inspect')"
            @pointermove="onHeadMove($event)"
            @pointerup="onHeadUp($event)"
            @pointercancel="onHeadUp($event)"
          >
            <span class="bcd-inspect-badge">{{ inspectCard.priority }}</span>
            <span class="bcd-inspect-title">{{ inspectCard.headline }}</span>
            <span class="bcd-inspect-hint">态势 {{ inspectCard.situation_id }} · 回看</span>
          </div>
          <div class="bcd-alarm-elapsed" :class="elapsedClass(inspectCard)" role="timer">
            <span class="bcd-alarm-elapsed-label">距离推送过去</span>
            <span class="bcd-alarm-elapsed-time">{{ elapsedText(inspectCard) }}</span>
          </div>
          <div class="bcd-inspect-reason">{{ inspectCard.reason }}</div>
          <div class="bcd-inspect-targets">
            <CardTargetTable :targets="inspectCard.targets ?? []" />
          </div>
          <div class="bcd-inspect-actions">
            <el-button @click="situation.clearInspect()">关闭</el-button>
          </div>
        </div>
      </transition>

    </div>

    <!-- 下发确认弹窗：深色军事风 ElDialog（挂 body，不随容器裁切）；遮罩禁点防误触丢输入 -->
    <el-dialog
      v-model="coaDialog.visible"
      class="bcd-coa-dialog"
      :title="`处置方案下发 · 态势 ${coaDialog.card?.situation_id ?? ''}`"
      width="min(880px, 94vw)"
      align-center
      :close-on-click-modal="false"
      append-to-body
    >
      <div class="bcd-coa-form">
        <p class="bcd-coa-form-title">处置建议（可编辑，将注入方案生成智能体）</p>
        <el-input
          v-model="coaDialog.suggestion"
          type="textarea"
          :rows="6"
          :maxlength="500"
          show-word-limit
          resize="vertical"
          placeholder="留空则按态势数据直接生成方案"
        />
        <p class="bcd-coa-form-title bcd-coa-form-gap">处置约束（可编辑，生成方案时必须遵守）</p>
        <el-input
          v-model="coaDialog.constraints"
          type="textarea"
          :rows="4"
          :maxlength="300"
          show-word-limit
          resize="vertical"
        />
      </div>
      <template #footer>
        <el-button @click="coaDialog.visible = false">取消</el-button>
        <el-button type="danger" @click="submitCoa()">确认下发</el-button>
      </template>
    </el-dialog>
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
  /* 居中不可用 left:50%+translateX(-50%)：transform 祖先会成为 fixed 后代的
     包含块，拖动快照的视口坐标被二次平移 → 启动跳变（踩过的坑） */
  left: calc(50vw - min(50vw, 1100px) / 2);
  top: 16vh;
  width: min(50vw, 1100px); /* P0 警报主卡占半屏；P1/COA 限宽不喧宾夺主 */
  max-height: calc(84vh - 24px); /* top 16vh + 底部 24px；COA+P0 同屏超高时两卡收缩内滚 */
  display: flex;
  flex-direction: column;
  gap: 12px;
  z-index: 90; /* 页面级层，不碰 SDK 99998+ */
  pointer-events: none; /* 容器不吃事件，子卡恢复交互 */
}

/* ===== 全屏红色氛围光（P0 存在期间，与卡同频脉冲） ===== */
.bcd-alarm-glow {
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 89; /* P0 卡 90 之下，页面元素 ≤100 纪律内 */
  box-shadow: inset 0 0 22vmax rgba(255, 92, 92, 0.30);
  animation: bcd-alarm-glow 1.2s ease-in-out infinite;
}

@keyframes bcd-alarm-glow {
  0%, 100% { box-shadow: inset 0 0 22vmax rgba(255, 92, 92, 0.22); }
  50% { box-shadow: inset 0 0 26vmax rgba(255, 92, 92, 0.38); }
}

/* ===== P0 中央警报卡（半屏大卡，指控大屏远距可读字号） ===== */
.bcd-alarm {
  pointer-events: auto;
  position: relative; /* 流内 zIndex 生效（激活置顶需要） */
  background: rgba(52, 12, 16, 0.96);
  border: 1px solid var(--bcd-danger);
  border-radius: 10px;
  padding: 20px 28px;
  box-shadow: 0 0 40px rgba(255, 92, 92, 0.35);
  animation: bcd-alarm-flash 1.2s ease-in-out infinite;
  max-height: 60vh;
  overflow-y: auto;
  flex-shrink: 1; /* 与 COA 卡同屏超高时按内容比例收缩（内滚），不溢出屏幕 */
  min-height: 0;  /* flex 子默认 min-height:auto 顶住不收缩，须显式归零 */
}

@keyframes bcd-alarm-flash {
  0%, 100% { box-shadow: 0 0 40px rgba(255, 92, 92, 0.35); }
  50% { box-shadow: 0 0 64px rgba(255, 92, 92, 0.7); }
}

.bcd-alarm-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

/* 卡头=拖动把手（窗口系统惯例）：move 光标 + 禁选中 + 禁触摸滚动劫持 */
.bcd-alarm-head,
.bcd-p1-head,
.bcd-coa-head,
.bcd-inspect-head {
  cursor: move;
  user-select: none;
  touch-action: none;
}

/* 拖动出流：fixed 自由定位（width:100%/align-self 失效，须钉住宽度） */
.bcd-alarm.is-float,
.bcd-p1.is-float,
.bcd-inspect.is-float {
  position: fixed;
  margin: 0;
  width: min(50vw, 1100px);
}

.bcd-coa.is-float {
  position: fixed;
  margin: 0;
  width: min(760px, 92vw);
  max-width: none;
}

.bcd-alarm-badge {
  background: var(--bcd-danger);
  color: #fff;
  font-weight: 700;
  font-size: 15px;
  border-radius: 4px;
  padding: 3px 10px;
  letter-spacing: 1px;
  flex-shrink: 0;
}

.bcd-alarm-title {
  font-size: 24px;
  font-weight: 700;
  color: var(--bcd-danger);
  letter-spacing: 1px;
}

.bcd-alarm-hint {
  margin-left: auto;
  font-size: 13px;
  color: var(--bcd-text-muted);
  flex-shrink: 0;
}

/* 已持续时间：等宽数字防逐秒抖动；<60s 黄（新态势）/ ≥60s 红（持续未处置） */
.bcd-alarm-elapsed {
  margin-top: 10px;
  display: flex;
  justify-content: flex-end;
  align-items: baseline;
  gap: 8px;
  padding: 4px 10px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.35);
}

.bcd-alarm-elapsed-label {
  font-size: 13px;
  letter-spacing: 2px;
  color: var(--bcd-text-muted);
}

.bcd-alarm-elapsed-time {
  font-size: 20px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: 1px;
}

.bcd-alarm-elapsed.is-recent .bcd-alarm-elapsed-time {
  color: var(--bcd-warn);
}

.bcd-alarm-elapsed.is-urgent .bcd-alarm-elapsed-time {
  color: var(--bcd-danger);
}

.bcd-alarm-reason {
  margin-top: 10px;
  font-size: 16px;
  line-height: 1.7;
  color: var(--bcd-text);
}

.bcd-alarm-targets {
  margin-top: 12px;
}

.bcd-alarm-actions {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid rgba(255, 92, 92, 0.25);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

/* ===== P1 提示卡（黄=一般变化；与 P0 同规格半屏大卡，人工关闭） ===== */
.bcd-p1 {
  pointer-events: auto;
  position: relative; /* 流内 zIndex 生效（激活置顶需要） */
  background: rgba(46, 36, 8, 0.96);
  border: 1px solid var(--bcd-warn);
  border-radius: 10px;
  padding: 20px 28px;
  box-shadow: 0 0 28px rgba(255, 176, 32, 0.3);
  max-height: 60vh;
  overflow-y: auto;
  flex-shrink: 1; /* 与其它大卡同屏超高时收缩内滚 */
  min-height: 0;
}

.bcd-p1-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bcd-p1-badge {
  background: var(--bcd-warn);
  color: #20160a;
  font-weight: 700;
  font-size: 15px;
  border-radius: 4px;
  padding: 3px 10px;
  letter-spacing: 1px;
  flex-shrink: 0;
}

.bcd-p1-title {
  font-size: 24px;
  font-weight: 700;
  color: var(--bcd-warn);
  letter-spacing: 1px;
}

.bcd-p1-hint {
  margin-left: auto;
  font-size: 13px;
  color: var(--bcd-text-muted);
  flex-shrink: 0;
}

.bcd-p1-reason {
  margin-top: 10px;
  font-size: 16px;
  line-height: 1.7;
  color: var(--bcd-text);
}

.bcd-p1-targets {
  margin-top: 12px;
}

.bcd-p1-actions {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid rgba(255, 176, 32, 0.25);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

/* ===== 态势回看卡（流水「显示态势」弹出；结构与 P0/P1 大卡同规格，
        皮肤按原 priority 走 modifier，静态无闪烁） ===== */
.bcd-inspect {
  pointer-events: auto;
  position: relative; /* 流内 zIndex 生效（激活置顶需要） */
  border-radius: 10px;
  padding: 20px 28px;
  max-height: 60vh;
  overflow-y: auto;
  flex-shrink: 1;
  min-height: 0;
}

.bcd-inspect--P0 {
  background: rgba(52, 12, 16, 0.96);
  border: 1px solid var(--bcd-danger);
  box-shadow: 0 0 40px rgba(255, 92, 92, 0.28);
}

.bcd-inspect--P1 {
  background: rgba(46, 36, 8, 0.96);
  border: 1px solid var(--bcd-warn);
  box-shadow: 0 0 28px rgba(255, 176, 32, 0.28);
}

.bcd-inspect-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bcd-inspect-badge {
  color: #fff;
  font-weight: 700;
  font-size: 15px;
  border-radius: 4px;
  padding: 3px 10px;
  letter-spacing: 1px;
  flex-shrink: 0;
}

.bcd-inspect--P0 .bcd-inspect-badge {
  background: var(--bcd-danger);
}

.bcd-inspect--P1 .bcd-inspect-badge {
  background: var(--bcd-warn);
  color: #20160a;
}

.bcd-inspect-title {
  font-size: 24px;
  font-weight: 700;
  letter-spacing: 1px;
}

.bcd-inspect--P0 .bcd-inspect-title {
  color: var(--bcd-danger);
}

.bcd-inspect--P1 .bcd-inspect-title {
  color: var(--bcd-warn);
}

.bcd-inspect-hint {
  margin-left: auto;
  font-size: 13px;
  color: var(--bcd-text-muted);
  flex-shrink: 0;
}

.bcd-inspect-reason {
  margin-top: 10px;
  font-size: 16px;
  line-height: 1.7;
  color: var(--bcd-text);
}

.bcd-inspect-targets {
  margin-top: 12px;
}

.bcd-inspect-actions {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--bcd-border);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

/* ===== 处置方案卡（蓝=处置，与红=警报区分；静态信息卡无闪烁） ===== */
.bcd-coa {
  pointer-events: auto;
  position: relative; /* 流内 zIndex 生效（激活置顶需要） */
  align-self: center;
  max-width: 760px;
  width: 100%;
  background: rgba(10, 25, 45, 0.96);
  border: 1px solid var(--bcd-accent);
  border-radius: 10px;
  padding: 14px 20px;
  box-shadow: 0 0 32px rgba(64, 158, 255, 0.25);
  max-height: 52vh;
  overflow-y: auto;
  flex-shrink: 1; /* 堆叠最上层；与 P0 卡同屏超高时收缩内滚 */
  min-height: 0;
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
  .bcd-alarm,
  .bcd-alarm-glow {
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
/* 下发确认弹窗（ElDialog 挂 body，非 scoped 才能命中）：
   深色军事风与 P0/COA 卡同一色板——EP 默认白底浅灰字在指控深色大屏
   对比度不足（三轮微调不可读的根因），整体换肤而非调参 */
.bcd-coa-dialog {
  background: rgba(10, 25, 45, 0.97);
  border: 1px solid #409eff;
  border-radius: 10px;
  box-shadow: 0 0 48px rgba(64, 158, 255, 0.35);
}

.bcd-coa-dialog .el-dialog__title {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: 2px;
  color: #409eff;
}

.bcd-coa-dialog .el-dialog__headerbtn .el-dialog__close {
  font-size: 18px;
  color: #7a93ad;
}

.bcd-coa-dialog .el-dialog__headerbtn:hover .el-dialog__close {
  color: #e8f1fa;
}

.bcd-coa-dialog .el-dialog__body {
  padding: 18px 28px 8px;
}

.bcd-coa-dialog .el-dialog__footer {
  padding: 10px 28px 22px;
}

.bcd-coa-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bcd-coa-form-title {
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 2px;
  margin: 0;
  color: #e8f1fa;
}

.bcd-coa-form-gap {
  margin-top: 14px;
}

/* textarea 深色化：白字深底 + 蓝描边，指控大屏远距可读 */
.bcd-coa-dialog .el-textarea__inner {
  background: rgba(0, 0, 0, 0.38);
  border: 1px solid rgba(64, 158, 255, 0.35);
  font-size: 16px;
  line-height: 1.8;
  color: #e8f1fa;
}

.bcd-coa-dialog .el-textarea__inner::placeholder {
  color: #7a93ad;
}

.bcd-coa-dialog .el-textarea__inner:focus {
  border-color: #409eff;
}

/* 字数计数：EP 默认浅灰在深底不可见 */
.bcd-coa-dialog .el-input__count {
  color: #7a93ad;
  background: transparent;
}

/* 底部按钮加大 */
.bcd-coa-dialog .el-dialog__footer .el-button {
  font-size: 16px;
  padding: 12px 32px;
}
</style>
