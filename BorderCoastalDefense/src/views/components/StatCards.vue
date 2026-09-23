<script setup lang="ts">
// 态势统计卡：四枚静态占位指标（演示数据）
import { computed } from 'vue'

const stats = computed(() => [
  { label: '监控目标', value: '128', unit: '个', trend: '较昨日 +6', tone: 'cyan' },
  { label: '在线设备', value: '42 / 45', unit: '台', trend: '3 台维护中', tone: 'ok' },
  { label: '今日告警', value: '7', unit: '条', trend: '2 条未处置', tone: 'warn' },
  { label: '威胁等级', value: '高', unit: '', trend: '重点关注海域', tone: 'danger' },
] as const)
</script>

<template>
  <div class="bcd-stat-cards">
    <div v-for="s in stats" :key="s.label" class="bcd-stat-card" :data-tone="s.tone">
      <div class="bcd-stat-label">{{ s.label }}</div>
      <div class="bcd-stat-value">
        {{ s.value }}<span v-if="s.unit" class="bcd-stat-unit">{{ s.unit }}</span>
      </div>
      <div class="bcd-stat-trend">{{ s.trend }}</div>
    </div>
  </div>
</template>

<style scoped>
.bcd-stat-cards {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}

.bcd-stat-card {
  background: var(--bcd-bg-1);
  border: 1px solid var(--bcd-border);
  border-radius: 8px;
  padding: 14px 18px;
  box-shadow: 0 0 12px rgba(47, 123, 255, 0.08); /* 内辉光 */
  position: relative;
  overflow: hidden;
}

/* 顶部色条按 tone 区分 */
.bcd-stat-card::before {
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 2px;
  background: var(--tone-color, var(--bcd-accent));
}

.bcd-stat-card[data-tone='cyan'] { --tone-color: var(--bcd-cyan); }
.bcd-stat-card[data-tone='ok'] { --tone-color: var(--bcd-ok); }
.bcd-stat-card[data-tone='warn'] { --tone-color: var(--bcd-warn); }
.bcd-stat-card[data-tone='danger'] { --tone-color: var(--bcd-danger); }

.bcd-stat-label {
  font-size: 12px;
  color: var(--bcd-text-muted);
  letter-spacing: 2px;
}

.bcd-stat-value {
  margin-top: 6px;
  font-size: 28px;
  font-weight: 700;
  font-family: Consolas, 'Courier New', monospace;
  color: var(--tone-color, var(--bcd-text));
}

.bcd-stat-unit {
  margin-left: 4px;
  font-size: 13px;
  font-weight: 400;
  color: var(--bcd-text-muted);
}

.bcd-stat-trend {
  margin-top: 4px;
  font-size: 11px;
  color: var(--bcd-text-muted);
}
</style>
