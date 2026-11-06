<script lang="ts" setup>
import type { CoaState, ReportState } from '../composables/useSimulationFeed';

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

type AlertLevel = 'info' | 'orange' | 'red' | 'yellow';

interface ParsedAlert {
  level: AlertLevel;
  text: string;
}

/**
 * 态势显示面板（单卡槽）：所有优先级新卡（含 P2）原位更新，无人工关闭。
 * P0 红色闪烁 / P1 黄色静态 / P2 蓝色静态；持续计时用绝对时间差防后台节流。
 * footer：右下角生成方案按钮（四态，done 态禁用；最新方案查看走顶部
 * 「显示处置方案」按钮）+ 任务终结按钮（三态：终结任务/简报生成中/查看简报）；
 * 目标行点击弹详情（快照防跳变）。
 *
 * 字段透传：backend assembly.assemble_and_publish 推完整 synthesis（spread），
 * AI 研判块（synthesis.ai_assess，海防智能体文案，仅成功轮显示并打标签）+
 * 主表格 + synthesis 综合块 + 全局告警块呈现全部字段，详情弹框补逐目标 alerts。
 */
defineOptions({ name: 'SituationPanel' });

const props = defineProps<{
  card: null | SimulationApi.SituationCard;
  /** 当前态势卡的方案状态（四态驱动 footer 生成按钮） */
  coaState: CoaState;
  /** 是否处于锁定态（驱动左下角锁定按钮文案与样式） */
  locked: boolean;
  /** 当前态势卡的任务终结状态（三态驱动 footer 终结按钮） */
  reportState: ReportState;
}>();

const emit = defineEmits<{
  lockToggle: [];
  requestCoa: [];
  /** 任务终结（none 态点击）——触发简报生成链路 */
  completeTask: [];
  /** 查看任务简报（done 态点击）——打开简报模态框 */
  viewReport: [];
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

/** 类型中文兜底：operator type_label 缺失时按 14 种枚举补中文
 * （air 9 + surface 5，对齐 operator schemas.TYPE_INFO） */
const TYPE_LABEL_FALLBACK: Record<string, string> = {
  anti_ship_missile: '反舰导弹',
  armed_fishing: '武装渔船',
  bomber: '轰炸机',
  civil: '民用航空器',
  cruise_missile: '巡航导弹',
  destroyer: '驱逐舰',
  fighter: '战斗机',
  helicopter: '直升机',
  merchant: '商船',
  missile_boat: '导弹艇',
  recon: '侦察机',
  survey_ship: '测量船',
  uav: '无人机',
  unknown: '不明飞行目标',
};

function typeLabel(t: { type?: string; type_label?: string }): string {
  return t.type_label || TYPE_LABEL_FALLBACK[t.type || ''] || t.type || '-';
}

/** 告警等级 → ElTag 类型（红 danger / 橙 warning / 黄 info / 无前缀 info） */
const ALERT_TAG: Record<AlertLevel, TagType> = {
  red: 'danger',
  orange: 'warning',
  yellow: 'info',
  info: 'info',
};

/** 告警等级排序权重（红 > 橙 > 黄 > 无前缀），用于全局告警列表呈现 */
const ALERT_ORDER: Record<AlertLevel, number> = {
  red: 0,
  orange: 1,
  yellow: 2,
  info: 3,
};

function iffTag(iff?: string): { label: string; type: TagType } {
  const v = (iff ?? '').trim();
  return IFF_TAG[v] ?? { label: v || '-', type: 'info' };
}

function threatTagType(level?: string): TagType {
  return (level && THREAT_TAG[level]) || 'info';
}

/** 解析单条告警文本：剥 【红】/【橙】/【黄】 前缀，映射等级；无前缀归 info */
function parseAlert(raw: string): ParsedAlert {
  const m = /^【(红|橙|黄)】\s*(.*)$/.exec(raw ?? '');
  if (!m) return { level: 'info', text: raw ?? '' };
  const levelMap: Record<string, AlertLevel> = {
    红: 'red',
    橙: 'orange',
    黄: 'yellow',
  };
  return { level: levelMap[m[1]!] ?? 'info', text: m[2] ?? '' };
}

/** 全局告警按等级排序后呈现（红警优先；同级保序） */
function sortedAlerts(alerts?: string[]): ParsedAlert[] {
  if (!Array.isArray(alerts) || alerts.length === 0) return [];
  return alerts
    .map((a) => parseAlert(a))
    .sort((a, b) => ALERT_ORDER[a.level] - ALERT_ORDER[b.level]);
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

/** 完整北京时间 YYYY-MM-DD HH:MM:SS（backend generated_at 已是 +08:00 aware ISO） */
const fullTimeText = computed(() => formatBeijing(props.card?.generated_at));

function formatBeijing(iso?: string): string {
  if (!iso) return '--';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return '--';
  return new Date(ts).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

// --- synthesis 综合块（main_attack / priority_order / asset_threats / 全局等级双显）---

const synthesis = computed(() => props.card?.synthesis);

/** AI 研判文案（仅海防智能体成功轮非空——backend ai_assess=null 表示降级，
 * 不回退算子文案冒充 AI，区块整体隐藏） */
const aiAssessText = computed(() => synthesis.value?.ai_assess?.trim() || '');

const mainAttackText = computed(() => {
  const s = synthesis.value;
  if (!s) return '';
  const text = s.main_attack_text?.trim();
  if (!text) return '';
  const bearing = s.main_attack_bearing;
  return typeof bearing === 'number' && !Number.isNaN(bearing)
    ? `${text}（方位 ${bearing.toFixed(0)}°）`
    : text;
});

const priorityOrderText = computed(() => {
  const order = synthesis.value?.priority_order;
  if (!Array.isArray(order) || order.length === 0) return '';
  return order.join(' → ');
});

const assetThreatsSorted = computed(() => {
  const dict = synthesis.value?.asset_threats;
  if (!dict || typeof dict !== 'object') return [];
  return Object.entries(dict)
    .filter(([, v]) => typeof v === 'number')
    .sort((a, b) => (b[1] as number) - (a[1] as number));
});

const globalThreatCode = computed(() => synthesis.value?.global_threat_level);

const globalAlerts = computed(() => sortedAlerts(synthesis.value?.alerts));

// --- footer 生成按钮四态（done 禁用；none/error 点击=request-coa） ---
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

// --- footer 任务终结按钮三态（none=终结任务；generating 禁用；done=查看简报） ---
type TaskBtn = {
  disabled: boolean;
  emit: 'completeTask' | 'viewReport';
  text: string;
  type: 'success' | 'warning';
};
const taskBtn = computed<TaskBtn>(() => {
  switch (props.reportState) {
    case 'done': {
      return {
        disabled: false,
        emit: 'viewReport' as const,
        text: '查看简报',
        type: 'success' as const,
      };
    }
    case 'generating': {
      return {
        disabled: true,
        emit: 'completeTask' as const,
        text: '简报生成中…',
        type: 'warning' as const,
      };
    }
    default: {
      return {
        disabled: false,
        emit: 'completeTask' as const,
        text: '任务终结',
        type: 'warning' as const,
      };
    }
  }
});

/** 终结按钮点击分发（emit 联合类型不能直传重载签名，须窄化分派） */
function onTaskAction() {
  if (taskBtn.value.emit === 'viewReport') {
    emit('viewReport');
  } else {
    emit('completeTask');
  }
}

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
    alerts: Array.isArray(t.alerts) ? [...t.alerts] : undefined,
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

const detailAlerts = computed(() => sortedAlerts(detailTarget.value?.alerts));

/** 目标表「告警」列首条告警 tooltip（hover 提示） */
function firstAlertText(t: SimulationApi.CardTarget): string {
  const list = sortedAlerts(t.alerts);
  return list.length === 0 ? '' : `【${list[0]!.level}】${list[0]!.text}`;
}

/** 目标位置紧凑显示（x,y km；缺失显 '-'） */
function posText(p?: SimulationApi.TargetPosition): string {
  if (typeof p?.x !== 'number' && typeof p?.y !== 'number') return '-';
  const x = typeof p.x === 'number' ? p.x.toFixed(1) : '?';
  const y = typeof p.y === 'number' ? p.y.toFixed(1) : '?';
  return `${x},${y}`;
}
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
          :title="`生成于 ${fullTimeText}`"
        >
          据推送过去 {{ elapsedText }}
        </span>
      </template>
    </div>

    <div v-if="card" class="panel-body">
      <div class="headline-row">
        <div class="headline" :title="card.headline">{{ card.headline }}</div>
        <div class="meta">
          <span class="mono">态势 #{{ card.situation_id }}</span>
          <span class="mono" :title="card.generated_at">{{ fullTimeText }}</span>
          <span
            v-if="synthesis?.global_level_label"
            class="level"
          >
            {{ synthesis.global_level_label }}
          </span>
        </div>
      </div>

      <!-- AI 研判块：海防智能体综合文案（仅智能体成功轮显示，降级轮隐藏不冒充） -->
      <div v-if="aiAssessText" class="ai-assess">
        <ElTag class="ai-tag" size="small" type="primary" disable-transitions>
          AI 研判
        </ElTag>
        <span class="ai-text">{{ aiAssessText }}</span>
      </div>

      <!-- synthesis 综合块：主攻方向 / 处置优先级 / 要地威胁 / 全局等级双显 -->
      <div v-if="synthesis" class="synth-block">
        <div v-if="mainAttackText" class="synth-row">
          <span class="synth-label">主攻方向</span>
          <span class="synth-val">{{ mainAttackText }}</span>
        </div>
        <div v-if="priorityOrderText" class="synth-row">
          <span class="synth-label">处置优先级</span>
          <span class="synth-val mono">{{ priorityOrderText }}</span>
        </div>
        <div v-if="assetThreatsSorted.length" class="synth-row">
          <span class="synth-label">要地威胁</span>
          <span class="synth-val asset-list">
            <ElTag
              v-for="[name, idx] in assetThreatsSorted"
              :key="name"
              size="small"
              :type="idx >= 0.75 ? 'danger' : idx >= 0.6 ? 'warning' : 'success'"
              disable-transitions
            >
              {{ name }} {{ (idx as number).toFixed(2) }}
            </ElTag>
          </span>
        </div>
        <div v-if="globalThreatCode" class="synth-row">
          <span class="synth-label">全局等级</span>
          <span class="synth-val">
            {{ synthesis.global_level_label || '-' }}
            <span class="code-suffix">{{ globalThreatCode }}</span>
          </span>
        </div>
      </div>

      <!-- 全局告警块：synthesis.alerts 按等级排序，红优先 -->
      <div v-if="globalAlerts.length" class="alert-block">
        <div class="alert-head">
          <span class="alert-title">全局告警</span>
          <span class="alert-count">{{ globalAlerts.length }}</span>
        </div>
        <div class="alert-list">
          <ElTag
            v-for="(a, i) in globalAlerts"
            :key="i"
            size="small"
            :type="ALERT_TAG[a.level]"
            disable-transitions
            class="alert-item"
          >
            {{ a.text || a.level }}
          </ElTag>
        </div>
      </div>

      <table v-if="card.targets?.length" class="tgt-table">
        <thead>
          <tr>
            <th>目标</th>
            <th>敌我</th>
            <th>意图</th>
            <th>威胁</th>
            <th>航速</th>
            <th>位置</th>
            <th>告警</th>
            <th>状态</th>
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
            <td>
              {{ t.intent_label || '-' }}
              <span
                v-if="typeof t.intent_confidence === 'number'"
                class="conf"
              >
                ({{ Math.round(t.intent_confidence * 100) }}%)
              </span>
            </td>
            <td>
              <ElTag
                size="small"
                :type="threatTagType(t.threat_level)"
                disable-transitions
              >
                {{ t.threat_level_label || t.threat_level || '-' }}
              </ElTag>
              <span
                v-if="typeof t.threat_index === 'number'"
                class="conf"
              >
                {{ t.threat_index.toFixed(2) }}
              </span>
            </td>
            <td class="mono">{{ speedKn(t.position) }}</td>
            <td class="mono">{{ posText(t.position) }}</td>
            <td>
              <span
                v-if="t.alerts?.length"
                class="alert-badge danger"
                :title="firstAlertText(t)"
              >
                {{ t.alerts.length }}
              </span>
              <span v-else class="muted">—</span>
            </td>
            <td>
              <ElTag
                size="small"
                :type="t.status === 'failed' ? 'danger' : 'success'"
                disable-transitions
              >
                {{ t.status === 'failed' ? '降级' : '正常' }}
              </ElTag>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-if="card.degraded_targets?.length" class="degraded">
        数据降级目标：
        <span
          v-for="(id, i) in card.degraded_targets"
          :key="id"
          class="degraded-id mono"
          >{{ id }}<template v-if="i < card.degraded_targets!.length - 1"
            >、</template
          ></span
        >
        （结论可靠性受限）
      </div>
    </div>

    <div v-else class="panel-body empty-body">
      <span class="muted">等待研判推送…</span>
    </div>

    <div v-if="card" class="panel-foot">
      <ElButton
        size="small"
        :type="locked ? 'warning' : 'default'"
        :plain="!locked"
        :disabled="!card"
        @click="emit('lockToggle')"
      >
        {{ locked ? '态势已锁定' : '锁定态势' }}
      </ElButton>
      <ElButton
        size="small"
        :type="genBtn.type"
        :disabled="genBtn.disabled"
        @click="emit('requestCoa')"
      >
        {{ genBtn.text }}
      </ElButton>
      <ElButton
        size="small"
        :type="taskBtn.type"
        :disabled="taskBtn.disabled"
        :title="taskBtn.emit === 'completeTask' ? '通知智能体平台任务执行完成，生成任务简报' : '打开任务简报'"
        @click="onTaskAction"
      >
        {{ taskBtn.text }}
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
          {{ fmtText(typeLabel(detailTarget)) }}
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
        <ElDescriptionsItem
          v-if="detailAlerts.length"
          label="目标告警"
          :span="2"
        >
          <div class="alert-list detail">
            <ElTag
              v-for="(a, i) in detailAlerts"
              :key="i"
              size="small"
              :type="ALERT_TAG[a.level]"
              disable-transitions
              class="alert-item"
            >
              {{ a.text || a.level }}
            </ElTag>
          </div>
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

/* AI 研判块：海防智能体综合文案（区别于算子确定性区块的视觉强调） */
.ai-assess {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 8px;
  padding: 6px 8px;
  background: var(--el-color-primary-light-9);
  border-left: 3px solid var(--el-color-primary);
  border-radius: 4px;
}

.ai-tag {
  flex-shrink: 0;
}

.ai-text {
  font-size: 12px;
  line-height: 1.7;
  color: var(--el-text-color-primary);
  /* 四段结构（【研判】【变化】【前兆】【稳定】）以换行分隔，保留 \n 分行渲染 */
  white-space: pre-line;
}

/* synthesis 综合块 */
.synth-block {
  margin-top: 8px;
  padding: 6px 8px;
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

.synth-row {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-size: 12px;
  line-height: 1.7;
}

.synth-label {
  flex: none;
  width: 64px;
  color: var(--el-text-color-secondary);
}

.synth-val {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--el-text-color-primary);
  word-break: break-all;
}

.synth-val .code-suffix {
  margin-left: 4px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.asset-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

/* 全局告警块 */
.alert-block {
  margin-top: 8px;
  padding: 6px 8px;
  border: 1px solid
    color-mix(in srgb, var(--el-color-danger) 30%, transparent);
  border-radius: 4px;
  background: color-mix(in srgb, var(--el-color-danger) 5%, transparent);
}

.alert-head {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--el-color-danger);
}

.alert-title {
  font-weight: 700;
  letter-spacing: 1px;
}

.alert-count {
  padding: 0 6px;
  font-size: 11px;
  font-weight: 700;
  color: #fff;
  background: var(--el-color-danger);
  border-radius: 8px;
}

.alert-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.alert-list.detail {
  flex-direction: column;
}

.alert-item {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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

.conf {
  margin-left: 2px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.alert-badge {
  display: inline-block;
  min-width: 16px;
  padding: 0 5px;
  font-size: 11px;
  font-weight: 700;
  line-height: 16px;
  color: #fff;
  text-align: center;
  background: var(--el-color-danger);
  border-radius: 8px;
}

.muted {
  color: var(--el-text-color-secondary);
}

.mono {
  font-family: 'Consolas', monospace;
}

.degraded {
  margin-top: 6px;
  font-size: 11px;
  color: var(--el-color-warning);
}

.degraded-id {
  margin: 0 1px;
  color: var(--el-color-danger);
}

.panel-foot {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 8px;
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
