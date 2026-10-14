<script setup lang="ts">
// 研判流水（P0/P1 通道）：situation store 的 cards（最新在前）
// 每条态势右侧带处置方案按钮（生成/生成中/显示/重新生成四态）——
// WS 上行与确认对话框逻辑在宿主 Home 层，经 props 回调上抛
// P2 心跳不进流水（静默刷新表格/地图）——值班员不被平庸数据打扰
import { computed } from 'vue'
import { useSituationStore, type Priority } from '../../store/situation'

const props = defineProps<{
  /** 点「生成/重新生成处置方案」——Home 层弹确认框后经 WS 上行 */
  onGenerate: (situationId: string) => void
  /** 点「显示态势」——Home 层弹出该态势完整回看卡 */
  onInspect: (situationId: string) => void
}>()

const { state, showCoa } = useSituationStore()

interface TimelineItem {
  situation_id: string
  time: string
  level: 'danger' | 'warning' | 'primary'
  title: string
  detail: string
}

const PRIORITY_LEVEL: Record<Priority, TimelineItem['level']> = {
  P0: 'danger', P1: 'warning', P2: 'primary',
}

function hhmmss(iso: string): string {
  const m = /T(\d{2}:\d{2}:\d{2})/.exec(iso)
  return m ? m[1] : iso
}

const items = computed<TimelineItem[]>(() =>
  state.cards.map((c) => ({
    situation_id: c.situation_id,
    time: hhmmss(c.generated_at),
    level: PRIORITY_LEVEL[c.priority],
    title: `[${c.priority}] 态势 ${c.situation_id} · ${c.headline}`,
    detail: c.reason,
  })),
)

/** 按钮四态：done→显示（缓存回看）/ generating→禁用 / error→重新生成 / 无→生成 */
function btnState(sid: string): 'show' | 'generating' | 'retry' | 'generate' {
  const s = state.coaByUuid[sid]
  if (!s) return 'generate'
  return s.status === 'done' ? 'show' : s.status === 'generating' ? 'generating' : 'retry'
}

function handleClick(item: TimelineItem): void {
  if (btnState(item.situation_id) === 'show') {
    // 已生成 → 直接从 store 缓存回看方案卡（showCoa 置 activeCoa）
    showCoa(item.situation_id)
  } else {
    props.onGenerate(item.situation_id)
  }
}
</script>

<template>
  <div class="bcd-alert-card">
    <div class="bcd-alert-title">研判流水（P0/P1 事件驱动 · P2 静默）</div>
    <el-timeline class="bcd-timeline">
      <el-timeline-item
        v-for="(a, i) in items"
        :key="i"
        :type="a.level"
        :timestamp="a.time"
        placement="top"
      >
        <div class="bcd-alert-item-row">
          <div class="bcd-alert-item-main">
            <div class="bcd-alert-item-title">{{ a.title }}</div>
            <div class="bcd-alert-item-detail">{{ a.detail }}</div>
          </div>
          <div class="bcd-alert-item-actions">
            <button
              class="bcd-alert-item-btn"
              @click="props.onInspect(a.situation_id)"
            >
              显示态势
            </button>
            <button
              class="bcd-alert-item-btn"
              :class="`is-${btnState(a.situation_id)}`"
              :disabled="btnState(a.situation_id) === 'generating'"
              @click="handleClick(a)"
            >
              {{ btnState(a.situation_id) === 'show' ? '显示处置方案'
                 : btnState(a.situation_id) === 'generating' ? '生成中…'
                 : btnState(a.situation_id) === 'retry' ? '重新生成方案' : '生成处置方案' }}
            </button>
          </div>
        </div>
      </el-timeline-item>
    </el-timeline>
    <div v-if="!items.length" class="bcd-alert-empty">
      暂无研判事件——启动协同模拟后，AI 推送门禁只放行有信息量的变化
    </div>
  </div>
</template>

<style scoped>
.bcd-alert-card {
  background: var(--bcd-bg-1);
  border: 1px solid var(--bcd-border);
  border-radius: 8px;
  padding: 14px 18px;
}

.bcd-alert-title {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 2px;
  margin-bottom: 14px;
}

.bcd-timeline :deep(.el-timeline-item__timestamp) {
  color: var(--bcd-text-muted);
}

.bcd-timeline :deep(.el-timeline-item__wrapper) {
  color: var(--bcd-text);
}

.bcd-alert-item-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.bcd-alert-item-main {
  flex: 1;
  min-width: 0;
}

/* 条目右侧操作列：显示态势（回看卡）+ 处置方案，竖排防挤压 */
.bcd-alert-item-actions {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: stretch;
}

/* 覆盖按钮单挂时的 align-self:center（列布局下会横向收缩） */
.bcd-alert-item-actions .bcd-alert-item-btn {
  align-self: stretch;
}

.bcd-alert-item-title {
  font-size: 13px;
  font-weight: 600;
}

.bcd-alert-item-detail {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--bcd-text-muted);
}

.bcd-alert-item-btn {
  flex-shrink: 0;
  align-self: center;
  padding: 3px 10px;
  font-size: 12px;
  letter-spacing: 1px;
  color: var(--bcd-accent);
  background: transparent;
  border: 1px solid var(--bcd-accent);
  border-radius: 4px;
  cursor: pointer;
  transition: background 0.2s, color 0.2s;
  white-space: nowrap;
}

.bcd-alert-item-btn:hover:not(:disabled) {
  background: var(--bcd-accent);
  color: #061628;
}

/* 已生成（显示）态转青色区分；错误态转危险红 */
.bcd-alert-item-btn.is-show {
  color: var(--bcd-cyan);
  border-color: var(--bcd-cyan);
}

.bcd-alert-item-btn.is-show:hover:not(:disabled) {
  background: var(--bcd-cyan);
  color: #061628;
}

.bcd-alert-item-btn.is-retry {
  color: var(--bcd-danger);
  border-color: var(--bcd-danger);
}

.bcd-alert-item-btn.is-retry:hover:not(:disabled) {
  background: var(--bcd-danger);
  color: #061628;
}

.bcd-alert-item-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.bcd-alert-empty {
  padding: 18px 0 6px;
  color: var(--bcd-text-muted);
  font-size: 12px;
  letter-spacing: 1px;
}
</style>
