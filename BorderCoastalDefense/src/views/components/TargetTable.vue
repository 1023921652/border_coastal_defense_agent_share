<script setup lang="ts">
// 重点目标监控：消费 situation store 的 latestByTarget（P2 静默刷新数据面）
// 无研判数据时显示空态提示（值班员点击启动模拟后 ~30s 内出首卡）
import { computed } from 'vue'
import { useSituationStore, type Flag, type ThreatLevel } from '../../store/situation'

const { state } = useSituationStore()

const rows = computed(() =>
  Object.values(state.latestByTarget).sort((a, b) => b.threat_score - a.threat_score),
)

const FLAG_LABEL: Record<Flag, string> = { white: '白名单', black: '黑名单', unknown: '未定性' }
const FLAG_TAG: Record<Flag, 'success' | 'danger' | 'info'> = {
  white: 'success', black: 'danger', unknown: 'info',
}

const THREAT_LABEL: Record<ThreatLevel, string> = {
  low: '低', medium: '中', high: '高', critical: '危急',
}
const THREAT_TAG: Record<ThreatLevel, 'info' | 'warning' | 'danger'> = {
  low: 'info', medium: 'warning', high: 'danger', critical: 'danger',
}

function fmtSpeed(row: { position: { sog: number } | null }): string {
  return row.position ? row.position.sog.toFixed(1) : '—'
}
</script>

<template>
  <div class="bcd-table-card">
    <div class="bcd-table-title">
      <span class="bcd-table-title-main">重点目标监控</span>
      <span class="bcd-table-title-sub">AI 研判实时刷新 · {{ rows.length }} 目标</span>
    </div>

    <el-table :data="rows" size="small" class="bcd-table" :row-class-name="
      ({ row }: { row: { threat_level: ThreatLevel } }) =>
        row.threat_level === 'critical' || row.threat_level === 'high' ? 'bcd-row-warning' : ''
    ">
      <el-table-column prop="target_id" label="航迹号" width="80" />
      <el-table-column label="定性" width="86">
        <template #default="{ row }">
          <el-tag :type="FLAG_TAG[row.flag as Flag]" size="small" effect="dark">
            {{ FLAG_LABEL[row.flag as Flag] }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="intent" label="意图研判" min-width="110">
        <template #default="{ row }">
          <span :class="{ 'bcd-degraded': row.degraded }">
            {{ row.degraded ? `${row.intent}（降级）` : row.intent }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="威胁分" width="80" align="right">
        <template #default="{ row }">{{ row.threat_score }}</template>
      </el-table-column>
      <el-table-column label="等级" width="70">
        <template #default="{ row }">
          <el-tag :type="THREAT_TAG[row.threat_level as ThreatLevel]" size="small" effect="plain">
            {{ THREAT_LABEL[row.threat_level as ThreatLevel] }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="航速 (kn)" width="84" align="right">
        <template #default="{ row }">{{ fmtSpeed(row) }}</template>
      </el-table-column>
      <el-table-column label="异常标签" min-width="140">
        <template #default="{ row }">
          <template v-if="row.anomaly_tags.length">
            <el-tag v-for="tag in row.anomaly_tags" :key="tag" size="small" type="danger" effect="plain" class="bcd-tag-gap">
              {{ tag }}
            </el-tag>
          </template>
          <span v-else class="bcd-muted">—</span>
        </template>
      </el-table-column>
      <el-table-column label="更新" width="76">
        <template #default="{ row }">
          <span class="bcd-muted">{{ row.updated_at }}</span>
        </template>
      </el-table-column>
      <template #empty>
        <div class="bcd-empty">等待研判数据——启动协同模拟后约 1-2 分钟出首张卡片</div>
      </template>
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
  background: rgba(255, 92, 92, 0.07) !important;
}

.bcd-degraded {
  color: var(--bcd-warn);
}

.bcd-muted {
  color: var(--bcd-text-muted);
  font-size: 12px;
}

.bcd-tag-gap {
  margin-right: 4px;
}

.bcd-empty {
  padding: 24px 0;
  color: var(--bcd-text-muted);
  font-size: 12px;
  letter-spacing: 1px;
}
</style>
