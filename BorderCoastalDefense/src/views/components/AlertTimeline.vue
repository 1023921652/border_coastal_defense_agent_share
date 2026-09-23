<script setup lang="ts">
// 告警流水占位：静态演示数据
interface AlertItem {
  time: string
  level: 'primary' | 'warning' | 'danger'
  title: string
  detail: string
}

const alerts: AlertItem[] = [
  {
    time: '09:42',
    level: 'danger',
    title: 'V-132 高速快艇越界',
    detail: 'SEA_CORE_01 防区，航速 32.6 kn，威胁等级升至「危急」，已联动应急响应预案',
  },
  {
    time: '09:17',
    level: 'warning',
    title: 'A-204 低空目标接近',
    detail: 'AIR_WARN_02 防区探测到低空慢速小目标，持续跟踪中',
  },
  {
    time: '08:55',
    level: 'primary',
    title: '设备 RD-07 雷达恢复在线',
    detail: '例行维护完成，45 台设备在线 42 台',
  },
  {
    time: '08:12',
    level: 'warning',
    title: '海况预警',
    detail: '外海阵风 7 级，建议关注小型目标跟踪稳定性',
  },
]
</script>

<template>
  <div class="bcd-alert-card">
    <div class="bcd-alert-title">今日告警流水</div>
    <el-timeline class="bcd-timeline">
      <el-timeline-item
        v-for="(a, i) in alerts"
        :key="i"
        :type="a.level"
        :timestamp="a.time"
        placement="top"
      >
        <div class="bcd-alert-item-title">{{ a.title }}</div>
        <div class="bcd-alert-item-detail">{{ a.detail }}</div>
      </el-timeline-item>
    </el-timeline>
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
</style>
