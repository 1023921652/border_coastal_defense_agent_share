<script setup lang="ts">
// 目标列表占位：静态演示数据（与 backend defense_targets 词汇对齐：vessel/air/border）
import { ref } from 'vue'

interface TargetRow {
  trackId: string
  domain: 'vessel' | 'air' | 'border'
  targetType: string
  zone: string
  speedKn: number
  threatLevel: 'low' | 'medium' | 'high' | 'critical'
  status: 'tracking' | 'warning'
}

const rows = ref<TargetRow[]>([
  { trackId: 'V-101', domain: 'vessel', targetType: '不明渔船', zone: 'SEA_CORE_01', speedKn: 8.4, threatLevel: 'medium', status: 'tracking' },
  { trackId: 'A-204', domain: 'air', targetType: '低空慢速小目标', zone: 'AIR_WARN_02', speedKn: 92, threatLevel: 'high', status: 'warning' },
  { trackId: 'V-115', domain: 'vessel', targetType: '货轮', zone: 'SEA_FAR_03', speedKn: 14.2, threatLevel: 'low', status: 'tracking' },
  { trackId: 'V-132', domain: 'vessel', targetType: '高速快艇', zone: 'SEA_CORE_01', speedKn: 32.6, threatLevel: 'critical', status: 'warning' },
  { trackId: 'B-077', domain: 'border', targetType: '巡逻车辆', zone: 'BORDER_MON_05', speedKn: 45, threatLevel: 'low', status: 'tracking' },
  { trackId: 'A-211', domain: 'air', targetType: '运输机', zone: 'AIR_CORE_01', speedKn: 340, threatLevel: 'medium', status: 'tracking' },
])

const DOMAIN_LABEL: Record<TargetRow['domain'], string> = {
  vessel: '海域',
  air: '空域',
  border: '边域',
}

const DOMAIN_TAG: Record<TargetRow['domain'], 'primary' | 'warning' | 'success'> = {
  vessel: 'primary',
  air: 'warning',
  border: 'success',
}

const THREAT_LABEL: Record<TargetRow['threatLevel'], string> = {
  low: '低',
  medium: '中',
  high: '高',
  critical: '危急',
}

const THREAT_TAG: Record<TargetRow['threatLevel'], 'info' | 'warning' | 'danger' | 'danger'> = {
  low: 'info',
  medium: 'warning',
  high: 'danger',
  critical: 'danger',
}
</script>

<template>
  <div class="bcd-table-card">
    <div class="bcd-table-title">
      <span class="bcd-table-title-main">重点目标监控</span>
      <span class="bcd-table-title-sub">演示数据 · 接入 defense_targets 后实时刷新</span>
    </div>

    <el-table :data="rows" size="small" class="bcd-table" :row-class-name="
      ({ row }: { row: TargetRow }) => (row.status === 'warning' ? 'bcd-row-warning' : '')
    ">
      <el-table-column prop="trackId" label="航迹号" width="90" />
      <el-table-column label="域" width="70">
        <template #default="{ row }">
          <el-tag :type="DOMAIN_TAG[row.domain as TargetRow['domain']]" size="small" effect="dark">
            {{ DOMAIN_LABEL[row.domain as TargetRow['domain']] }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="targetType" label="目标类型" min-width="120" />
      <el-table-column prop="zone" label="所属防区" min-width="130" />
      <el-table-column label="速度 (kn/km·h)" width="120" align="right">
        <template #default="{ row }">{{ row.speedKn.toFixed(1) }}</template>
      </el-table-column>
      <el-table-column label="威胁等级" width="90">
        <template #default="{ row }">
          <el-tag :type="THREAT_TAG[row.threatLevel as TargetRow['threatLevel']]" size="small" effect="plain">
            {{ THREAT_LABEL[row.threatLevel as TargetRow['threatLevel']] }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="80">
        <template #default="{ row }">
          <span :class="['bcd-status', row.status]">
            {{ row.status === 'warning' ? '告警' : '跟踪' }}
          </span>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>

<style scoped>
.bcd-table-card {
  background: var(--bcd-bg-1);
  border: 1px solid var(--bcd-border);
  border-radius: 8px;
  padding: 14px 18px;
}

.bcd-table-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}

.bcd-table-title-main {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 2px;
}

.bcd-table-title-sub {
  font-size: 11px;
  color: var(--bcd-text-muted);
}

.bcd-table {
  background: transparent;
}

/* el-table 深蓝透明底定制 */
.bcd-table :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.bcd-table :deep(th.el-table__cell) {
  background: var(--bcd-bg-2) !important;
  color: var(--bcd-text-muted);
  font-weight: 600;
}

.bcd-table :deep(tr),
.bcd-table :deep(td.el-table__cell) {
  background: transparent;
  color: var(--bcd-text);
}

.bcd-table :deep(tr:hover > td.el-table__cell) {
  background: var(--bcd-bg-2) !important;
}

.bcd-table :deep(.bcd-row-warning > td.el-table__cell) {
  background: rgba(255, 176, 32, 0.06) !important;
}

.bcd-status {
  font-size: 12px;
}

.bcd-status.tracking { color: var(--bcd-ok); }
.bcd-status.warning { color: var(--bcd-warn); }
</style>
