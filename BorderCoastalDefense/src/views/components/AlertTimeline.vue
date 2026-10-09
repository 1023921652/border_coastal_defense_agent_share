<script setup lang="ts">
// 研判流水（P1 通道）：situation store 的 cards（P0/P1 卡片，最新在前）
// P2 心跳不进流水（静默刷新表格/地图）——值班员不被平庸数据打扰
import { computed } from 'vue'
import { useSituationStore, type Priority } from '../../store/situation'

const { state } = useSituationStore()

interface TimelineItem {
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
    time: hhmmss(c.generated_at),
    level: PRIORITY_LEVEL[c.priority],
    title: `[${c.priority}] ${c.headline}`,
    detail: c.reason,
  })),
)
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
        <div class="bcd-alert-item-title">{{ a.title }}</div>
        <div class="bcd-alert-item-detail">{{ a.detail }}</div>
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

.bcd-alert-empty {
  padding: 18px 0 6px;
  color: var(--bcd-text-muted);
  font-size: 12px;
  letter-spacing: 1px;
}
</style>
