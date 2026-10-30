<script lang="ts" setup>
import type { CoaState } from '../composables/useSimulationFeed';

import type { SimulationApi } from '#/api';

import { computed, onUnmounted, ref } from 'vue';

import {
  ElButton,
  ElDescriptions,
  ElDescriptionsItem,
  ElDialog,
  ElTag,
} from 'element-plus';

type TagType = 'danger' | 'info' | 'primary' | 'success' | 'warning';

/**
 * 态势显示面板（单卡槽）：所有优先级新卡（含 P2）原位更新，无人工关闭。
 * P0 红色闪烁 / P1 黄色静态 / P2 蓝色静态；持续计时用绝对时间差防后台节流。
 * footer：右下角生成方案按钮（四态，done 态禁用；最新方案查看走顶部
 * 「显示处置方案」按钮）；目标行点击弹详情（快照防跳变）。
 */
defineOptions({ name: 'SituationPanel' });

const props = defineProps<{
  card: null | SimulationApi.SituationCard;
  /** 当前态势卡的方案状态（四态驱动 footer 生成按钮） */
  coaState: CoaState;
}>();

const emit = defineEmits<{
  requestCoa: [];
}>();

/** 敌我属性 tag：颜色语义 + 中文短标签；契约外值灰 tag 显原值或 '-' */
const IFF_TAG: Record<string, { label: string; type: TagType }> = {
  hostile: { label: '敌', type: 'danger' },
  friendly: { label: '我', type: 'success' },
  unknown: { label: '不明', type: 'info' },
};

/** 威胁等级 tag 颜色（severe 红 / high 黄 / moderate、low 绿；契约外值灰） */
const THREAT_TAG: Record<string, TagType> = {
  high: 'warning',
  low: 'success',
  moderate: 'success',
  severe: 'danger',
};

function iffTag(iff?: string): { label: string; type: TagType } {
  const v = (iff ?? '').trim();
  return IFF_TAG[v] ?? { label: v || '-', type: 'info' };
}

function threatTagType(level?: string): TagType {
  return (level && THREAT_TAG[level]) || 'info';
}

const nowTs = ref(Date.now());
const timer = setInterval(() => {
  nowTs.value = Date.now();
}, 1000);
onUnmounted(() => clearInterval(timer));

const generatedTs = computed(() => {
  if (!props.card?.generated_at) return Number.NaN;
  return Date.parse(props.card.generated_at);
});

const elapsedText = computed(() => {
  if (!props.card) return '';
  if (Number.isNaN(generatedTs.value)) return '--:--';
  const sec = Math.max(0, Math.floor((nowTs.value - generatedTs.value) / 1000));
  const mm = String(Math.floor(sec / 60)).padStart(2, '0');
  const ss = String(sec % 60).padStart(2, '0');
  return `${mm}:${ss}`;
});

const elapsedDanger = computed(() => {
  if (Number.isNaN(generatedTs.value)) return false;
  return nowTs.value - generatedTs.value >= 60_000;
});

const timeText = computed(() => props.card?.generated_at?.slice(11, 19) || '--:--:--');

/** footer 生成按钮四态（done 禁用；none/error 点击=request-coa） */
const genBtn = computed(() => {
  switch (props.coaState) {
    case 'done': {
      return { disabled: true, text: '方案已生成', type: 'success' as const };
    }
    case 'error': {
      return { disabled: false, text: '重新生成', type: 'warning' as const };
    }
    case 'generating': {
      return { disabled: true, text: '生成中…', type: 'primary' as const };
    }
    default: {
      return { disabled: false, text: '生成方案', type: 'primary' as const };
    }
  }
});

// --- 目标详情弹框 ---

const detailTarget = ref<null | SimulationApi.CardTarget>(null);

/** 详情弹框开闭：有快照即开，关闭即清快照 */
const detailOpen = computed({
  get: () => detailTarget.value !== null,
  set: (v: boolean) => {
    if (!v) detailTarget.value = null;
  },
});

/** 深拷贝快照：弹框打开期间轮询替换卡片不影响已展示数值 */
function inspect(t: SimulationApi.CardTarget) {
  detailTarget.value = {
    ...t,
    position: t.position ? { ...t.position } : undefined,
  };
}

function speedKn(p?: SimulationApi.TargetPosition): string {
  return typeof p?.speed === 'number'
    ? `${(p.speed / 0.5144).toFixed(1)} kn`
    : '-';
}

function fmtNum(
  digits: number,
  suffix: string,
  v: null | number | undefined,
): string {
  return typeof v === 'number' && !Number.isNaN(v)
    ? `${v.toFixed(digits)}${suffix}`
    : '-';
}

function fmtText(v: null | string | undefined): string {
  return v == null || v === '' ? '-' : v;
}

const intentText = computed(() => {
  const t = detailTarget.value;
  if (!t) return '-';
  const label = fmtText(t.intent_label);
  return typeof t.intent_confidence === 'number'
    ? `${label}（${Math.round(t.intent_confidence * 100)}%）`
    : label;
});

const threatText = computed(() => {
  const t = detailTarget.value;
  if (!t) return '-';
  const label = fmtText(t.threat_level_label || t.threat_level);
  return typeof t.threat_index === 'number'
    ? `${label}（指数 ${t.threat_index.toFixed(2)}）`
    : label;
});

const lonlatText = computed(() => {
  const p = detailTarget.value?.position;
  if (typeof p?.lon !== 'number' || typeof p.lat !== 'number') return '-';
  return `${p.lon.toFixed(6)}, ${p.lat.toFixed(6)}`;
});
</script>

<template>
  <div class="sim-panel" :class="card?.priority?.toLowerCase() || 'empty'">
    <div class="panel-head">
      <span class="panel-title">综合态势</span>
      <template v-if="card">
        <span class="pri" :class="card.priority.toLowerCase()">
          {{ card.priority }}
        </span>
        <span class="grow"></span>
        <span
          class="elapsed"
          :class="{ danger: elapsedDanger }"
          :title="`生成于 ${ timeText}`"
        >
          持续 {{ elapsedText }}
        </span>
      </template>
    </div>

    <div v-if="card" class="panel-body">
      <div class="headline-row">
        <div class="headline" :title="card.headline">{{ card.headline }}</div>
        <div class="meta">
          <span class="mono">态势 #{{ card.situation_id }}</span>
          <span class="mono">{{ timeText }}</span>
          <span
            v-if="card.synthesis?.global_level_label"
            class="level"
          >
            {{ card.synthesis.global_level_label }}
          </span>
        </div>
      </div>
      <div class="reason">{{ card.reason }}</div>

      <table v-if="card.targets?.length" class="tgt-table">
        <thead>
          <tr>
            <th>目标</th>
            <th>敌我</th>
            <th>意图</th>
            <th>威胁</th>
            <th>航速</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(t, i) in card.targets"
            :key="t.tid || i"
            class="clickable"
            title="点击查看目标详情"
            @click="inspect(t)"
          >
            <td class="mono">
              {{ t.tid }}<template v-if="t.name"> · {{ t.name }}</template>
            </td>
            <td>
              <ElTag
                size="small"
                :type="iffTag(t.iff).type"
                disable-transitions
              >
                {{ iffTag(t.iff).label }}
              </ElTag>
            </td>
            <td>{{ t.intent_label || '-' }}</td>
            <td>
              <ElTag
                size="small"
                :type="threatTagType(t.threat_level)"
                disable-transitions
              >
                {{ t.threat_level_label || t.threat_level || '-' }}
              </ElTag>
            </td>
            <td class="mono">{{ speedKn(t.position) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="card.degraded_targets?.length" class="degraded">
        数据降级目标 {{ card.degraded_targets.length }} 个，结论可靠性受限
      </div>
    </div>

    <div v-else class="panel-body empty-body">
      <span class="muted">等待研判推送…</span>
    </div>

    <div v-if="card" class="panel-foot">
      <ElButton
        size="small"
        :type="genBtn.type"
        :disabled="genBtn.disabled"
        @click="emit('requestCoa')"
      >
        {{ genBtn.text }}
      </ElButton>
    </div>
  </div>

  <ElDialog
    v-model="detailOpen"
    title="目标详情"
    width="480px"
    append-to-body
  >
    <template v-if="detailTarget">
      <ElDescriptions :column="2" border size="small">
        <ElDescriptionsItem label="编号" :span="2">
          <span class="mono">{{ detailTarget.tid }}</span>
        </ElDescriptionsItem>
        <ElDescriptionsItem label="名称">
          {{ fmtText(detailTarget.name) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="类型">
          {{ fmtText(detailTarget.type_label || detailTarget.type) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="敌我属性">
          {{ fmtText(detailTarget.iff) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="领域">
          {{ fmtText(detailTarget.domain) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="意图研判" :span="2">
          {{ intentText }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="威胁评估" :span="2">
          {{ threatText }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="位置 X">
          {{ fmtNum(1, ' km', detailTarget.position?.x) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="位置 Y">
          {{ fmtNum(1, ' km', detailTarget.position?.y) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="经纬度" :span="2">
          <span class="mono">{{ lonlatText }}</span>
        </ElDescriptionsItem>
        <ElDescriptionsItem label="航速">
          {{ speedKn(detailTarget.position) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="航向">
          {{ fmtNum(0, '°', detailTarget.position?.heading) }}
        </ElDescriptionsItem>
        <ElDescriptionsItem label="数据状态" :span="2">
          <span :class="{ failed: detailTarget.status === 'failed' }">
            {{ detailTarget.status === 'failed' ? '降级（failed）' : '正常' }}
          </span>
        </ElDescriptionsItem>
      </ElDescriptions>
    </template>
  </ElDialog>
</template>

<style scoped>
.sim-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}

/* 三档态势边框统一默认色；级别由头部色标提示，P0/P1 告警由页面背景闪烁承担（见 index.vue） */

.panel-head {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 8px 12px;
  background: var(--el-fill-color-light);
}

.panel-title {
  font-size: 13px;
  color: var(--el-text-color-primary);
  letter-spacing: 2px;
}

.grow {
  flex: 1;
}

.pri {
  padding: 1px 8px;
  font-size: 12px;
  font-weight: 700;
  border-radius: 3px;
}

.pri.p0 {
  color: var(--el-color-danger);
  background: color-mix(in srgb, var(--el-color-danger) 12%, transparent);
}

.pri.p1 {
  color: var(--el-color-warning);
  background: color-mix(in srgb, var(--el-color-warning) 12%, transparent);
}

.pri.p2 {
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 12%, transparent);
}

.elapsed {
  font-family: 'Consolas', monospace;
  font-size: 12px;
  color: var(--el-color-warning);
}

.elapsed.danger {
  color: var(--el-color-danger);
}

.panel-body {
  flex: 1;
  padding: 10px 12px;
  overflow-y: auto;
}

.headline-row {
  display: flex;
  gap: 10px;
  align-items: baseline;
}

.headline {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  font-size: 14px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.meta {
  flex: none;
  display: flex;
  gap: 10px;
  align-items: baseline;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.meta .level {
  color: var(--el-color-primary);
}

.reason {
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-primary);
}

.tgt-table {
  width: 100%;
  margin-top: 8px;
  font-size: 12px;
  border-collapse: collapse;
}

.tgt-table th {
  padding: 3px 6px;
  color: var(--el-text-color-secondary);
  font-weight: 400;
  text-align: left;
  border-bottom: 1px solid var(--el-border-color);
}

.tgt-table td {
  padding: 3px 6px;
  color: var(--el-text-color-primary);
  border-bottom: 1px dashed
    color-mix(in srgb, var(--el-border-color) 60%, transparent);
}

.tgt-table tbody tr.clickable {
  cursor: pointer;
}

.tgt-table tbody tr.clickable:hover td {
  background: color-mix(in srgb, var(--el-color-primary) 8%, transparent);
}

.mono {
  font-family: 'Consolas', monospace;
}

.degraded {
  margin-top: 6px;
  font-size: 11px;
  color: var(--el-color-warning);
}

.panel-foot {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  flex: none;
  padding: 8px 12px;
  background: var(--el-fill-color-light);
  border-top: 1px solid var(--el-bg-color);
}

.empty-body {
  display: flex;
  align-items: center;
  justify-content: center;
}

.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  letter-spacing: 1px;
}

.failed {
  color: var(--el-color-danger);
  font-weight: 700;
}
</style>
