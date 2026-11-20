<script lang="ts" setup>
import type { TimelineEntry } from '../composables/useSimulationFeed';

import { ElTag } from 'element-plus';

type TagType = 'danger' | 'info' | 'primary' | 'success' | 'warning';

/**
 * 研判流水（最新在前）：统一上限 30 条（composable 侧裁剪；priority 三档
 * 已随 V1.0 契约删除）。每条支持「显示态势」回看（方案生成入口只在综合
 * 态势 footer）。等级 tag 取 synthesis.globalThreatLevel：severe 红 /
 * high 黄 / moderate、low 绿；数据缺席灰 fallback。
 */
defineOptions({ name: 'JudgmentTimeline' });

defineProps<{
  entries: TimelineEntry[];
}>();

const emit = defineEmits<{
  viewCard: [entry: TimelineEntry];
}>();

const THREAT_TAG: Record<string, TagType> = {
  high: 'warning',
  low: 'success',
  moderate: 'success',
  severe: 'danger',
};

function threatTag(p: string | undefined): TagType {
  return (p && THREAT_TAG[p]) || 'info';
}
</script>

<template>
  <div class="tl-panel">
    <div class="panel-head">
      <span class="panel-title">研判流水</span>
      <span class="count mono">{{ entries.length }} 条</span>
    </div>

    <div class="panel-body">
      <div v-if="entries.length === 0" class="empty">暂无研判记录</div>
      <div v-for="e in entries" :key="e.key" class="entry">
        <span class="time mono">{{ e.time }}</span>
        <ElTag
          size="small"
          :type="threatTag(e.card.synthesis?.globalThreatLevel)"
          disable-transitions
          class="lv"
        >
          {{ e.card.synthesis?.globalLevelLabel || e.card.synthesis?.globalThreatLevel || '--' }}
        </ElTag>
        <span class="headline">
          态势 {{ e.card.situationId }} · {{ e.card.headline }}
        </span>
        <span class="ops">
          <a class="link" @click="emit('viewCard', e)">显示态势</a>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tl-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}

.panel-head {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 8px 12px;
  background: var(--el-fill-color-light);
}

.panel-title {
  font-size: 13px;
  color: var(--el-text-color-primary);
  letter-spacing: 2px;
}

.count {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.panel-body {
  flex: 1;
  padding: 6px 12px;
  overflow-y: auto;
}

.empty {
  padding: 16px 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  text-align: center;
}

.entry {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 7px 0;
  border-bottom: 1px dashed var(--el-border-color);
}

.time {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.lv {
  flex: none;
  font-weight: 700;
}

.headline {
  flex: 1 1 auto;
  min-width: 120px;
  overflow: hidden;
  font-size: 12px;
  color: var(--el-text-color-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ops {
  flex: none;
  gap: 10px;
  align-items: center;
  margin-left: auto;
  display: flex;
}

.link {
  font-size: 12px;
  color: var(--el-color-primary);
  cursor: pointer;
}

.link:hover {
  text-decoration: underline;
}

.mono {
  font-family: 'Consolas', monospace;
}
</style>
