<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import { computed, ref } from 'vue';

import { OPERATOR_BADGE_COLORS, OPERATOR_LABELS } from '../constants/insight';

/**
 * V3 W7 智能体数据访问监控：接口调用审计表（算子 + c2 推拉全量）——
 * 接口徽章（算子橙紫绿 / c2 紫）+ 目标列色点联动 + 查询内容/耗时/状态 +
 * 全部/仅焦点过滤器（窗口锁定时被接管：恒显锁定目标流水、过滤器禁用）；
 * 行点击（单目标条目）联动焦点；渲染上限 40 行（后端 items 最新在前 ≤50）。
 */
defineOptions({ name: 'OperatorLogWindow' });

const props = defineProps<{
  colorMap?: Map<string, string>;
  /** 焦点目标 id（仅焦点过滤器 + 行高亮） */
  focusTid?: null | string;
  /** 窗口锁定目标 id（「1+N」混排：锁定接管过滤权，恒显该目标流水） */
  lockTid?: null | string;
  log: InsightApi_OperatorLogItem[];
}>();

const emit = defineEmits<{
  /** 「查看」→ 链路追踪定位（spanId=seq 即 trace_spans 主键，精确直查） */
  inspect: [loc: TraceLocate];
  select: [tid: string];
}>();

type InsightApi_OperatorLogItem = import('#/api').InsightApi.OperatorLogItem;

/** 查询内容列：接口语义描述（失败行显示 error 原文） */
const OPERATOR_QUERIES: Record<string, string> = {
  assess_intent: 'E1~E6 证据 BPA · Dempster 融合',
  evaluate_threat: 'AHP 四因子 · 模糊综合评判',
  assess_situation: '多目标态势综合',
  generate_defense_plan: '处置方案生成',
  c2_push_situation: 'POST /c2/situation 态势卡帧',
  c2_push_coa: 'POST /c2/coa-result 方案帧',
  c2_push_report: 'POST /c2/report-result 简报帧',
  c2_get_scenario: 'GET /c2/scenario 想定',
  c2_get_knowledge: 'GET /c2/knowledge 知识库',
  c2_get_target_history: 'GET /c2/target-history 航迹史',
};

const FILTERS = [
  { id: 'all', label: '全部目标' },
  { id: 'focus', label: '仅焦点' },
] as const;
type FilterId = (typeof FILTERS)[number]['id'];
const filter = ref<FilterId>('all');

const rows = computed(() => {
  // 锁定接管过滤权：恒显锁定目标流水（过滤器禁用防状态歧义）
  const base = props.lockTid
    ? props.log.filter((i) => i.tid === props.lockTid)
    : filter.value === 'focus' && props.focusTid
      ? props.log.filter((i) => i.tid === props.focusTid)
      : props.log;
  return base.slice(0, 40);
});

function fmtTime(ts?: string): string {
  return (ts ?? '').slice(11, 19) || '--:--:--';
}

function fmtOperator(op?: string): string {
  return OPERATOR_LABELS[op ?? ''] ?? op ?? '--';
}

function badgeColor(op?: string): string {
  return OPERATOR_BADGE_COLORS[op ?? ''] ?? 'rgba(122, 147, 176, 0.8)';
}

function fmtQuery(item: InsightApi_OperatorLogItem): string {
  if (item.ok === false) return item.error || '调用失败';
  return OPERATOR_QUERIES[item.operator ?? ''] ?? '--';
}

function fmtDuration(ms?: number): string {
  return typeof ms === 'number' && Number.isFinite(ms)
    ? `${Math.round(ms)}ms`
    : '--';
}

function tidColor(tid?: null | string): string {
  return tid ? (props.colorMap?.get(tid) ?? 'rgba(0, 229, 255, 0.55)') : 'rgba(122, 147, 176, 0.55)';
}
</script>

<template>
  <div class="w7">
    <div class="w7__bar">
      <nav class="w7__filters">
        <button
          v-for="f in FILTERS"
          :key="f.id"
          class="w7__fbtn"
          :class="{ 'is-active': filter === f.id }"
          :disabled="!!lockTid"
          :title="lockTid ? `窗口已锁定 ${lockTid} · 过滤器接管中` : undefined"
          type="button"
          @click="filter = f.id"
        >
          {{ f.label }}
        </button>
      </nav>
      <span class="w7__count num">{{ rows.length }} 条</span>
    </div>

    <div class="w7__scroll">
      <table class="w7__table">
        <thead>
          <tr>
            <th class="c-time">时间</th>
            <th class="c-tid">目标</th>
            <th class="c-op">接口</th>
            <th>查询内容</th>
            <th class="c-dur">耗时</th>
            <th class="c-ok">状态</th>
            <th class="c-view">链路</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="item in rows"
            :key="item.seq"
            class="w7__row"
            :class="{
              'is-clickable': !!item.tid,
              'is-focus': !!item.tid && item.tid === focusTid,
              'is-fail': item.ok === false,
            }"
            :title="item.tid
              ? `点击联动焦点 ${item.tid}`
              : (item.error ?? '')"
            @click="item.tid && emit('select', item.tid)"
          >
            <td class="c-time num">{{ fmtTime(item.ts) }}</td>
            <td class="c-tid">
              <span class="w7__tdwrap">
                <i
                  class="w7__dot"
                  :style="{ background: tidColor(item.tid) }"
                ></i>
                <span class="num" :class="{ 'is-multi': !item.tid }">
                  {{ item.tid ?? '多目标' }}
                </span>
              </span>
            </td>
            <td class="c-op">
              <span
                class="w7__badge"
                :style="{
                  color: badgeColor(item.operator),
                  borderColor: badgeColor(item.operator),
                  background: `${badgeColor(item.operator)}1a`,
                }"
              >
                {{ fmtOperator(item.operator) }}
              </span>
            </td>
            <td class="c-query" :class="{ 'is-fail': item.ok === false }">
              {{ fmtQuery(item) }}
            </td>
            <td
              class="c-dur num"
              :class="{ 'is-slow': (item.duration_ms ?? 0) > 500 }"
            >
              {{ fmtDuration(item.duration_ms) }}
            </td>
            <td class="c-ok">
              <span
                class="w7__ok"
                :class="item.ok ? 'w7__ok--ok' : 'w7__ok--fail'"
                :title="item.error ?? ''"
              ></span>
            </td>
            <td class="c-view">
              <button
                class="lk-view"
                title="链路追踪查看 JSON"
                type="button"
                @click.stop="emit('inspect', { spanId: item.seq })"
              >
                <svg
                  fill="none"
                  stroke="currentColor"
                  stroke-linecap="round"
                  stroke-width="2.2"
                  viewBox="0 0 24 24"
                >
                  <circle cx="10.5" cy="10.5" r="6.5" />
                  <path d="M15.5 15.5 21 21" />
                </svg>
                <i>查看</i>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="rows.length === 0" class="w7__empty">
        {{ filter === 'focus' ? '焦点目标暂无调用' : '暂无算子调用记录' }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.w7 {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.w7__bar {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 5px;
  border-bottom: 1px solid rgba(0, 229, 255, 0.1);
}

.w7__filters {
  display: flex;
  gap: 2px;
}

.w7__fbtn {
  padding: 1px 9px;
  font-size: 10px;
  letter-spacing: 1px;
  color: var(--txt-dim);
  cursor: pointer;
  background: rgba(7, 11, 20, 0.6);
  border: 1px solid rgba(0, 229, 255, 0.12);
}

.w7__fbtn.is-active {
  color: var(--cyan);
  background: rgba(0, 229, 255, 0.1);
  border-color: rgba(0, 229, 255, 0.4);
}

/* 锁定接管期：过滤器禁用置灰（恒显锁定目标流水） */
.w7__fbtn:disabled {
  color: var(--txt-faint);
  cursor: not-allowed;
  opacity: 0.5;
}

.w7__count {
  font-size: 9.5px;
  color: var(--txt-faint);
}

.w7__scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.w7__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 10.5px;
}

.w7__table thead {
  position: sticky;
  top: 0;
  z-index: 1;
}

.w7__table th {
  padding: 4px 6px;
  font-weight: 600;
  color: rgba(0, 229, 255, 0.7);
  letter-spacing: 1px;
  text-align: left;
  background: rgba(12, 19, 34, 0.98);
  border-bottom: 1px solid rgba(0, 229, 255, 0.14);
  white-space: nowrap;
}

.w7__table td {
  padding: 3.5px 6px;
  color: var(--txt-dim);
  border-bottom: 1px solid rgba(0, 229, 255, 0.06);
  white-space: nowrap;
}

.w7__row {
  animation: insight-slidein 0.3s ease;
}

.w7__row.is-clickable {
  cursor: pointer;
}

.w7__row.is-clickable:hover td {
  background: rgba(0, 229, 255, 0.07);
}

.w7__row.is-focus td {
  background: rgba(0, 229, 255, 0.05);
}

.w7__row.is-fail td {
  background: rgba(255, 71, 87, 0.08);
}

.c-time {
  width: 58px;
}

.c-tid {
  width: 78px;
}

.c-op {
  width: 86px;
}

.c-query {
  max-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.c-query.is-fail {
  color: var(--red);
}

.c-dur {
  width: 48px;
  text-align: right;
}

.c-dur.is-slow {
  color: var(--orange);
}

.c-ok {
  width: 22px;
  text-align: center;
}

/* 链路查看列（「查看」按钮 → TraceOverlay 定位 span JSON） */
.c-view {
  width: 48px;
  text-align: center;
}

.w7__tdwrap {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

.w7__dot {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.w7__tdwrap .num {
  overflow: hidden;
  color: var(--txt);
  text-overflow: ellipsis;
}

.w7__tdwrap .num.is-multi {
  color: var(--txt-faint);
}

.w7__badge {
  display: inline-block;
  padding: 0 5px;
  overflow: hidden;
  font-size: 9px;
  line-height: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
  border: 1px solid;
  border-radius: 2px;
}

.w7__ok {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.w7__ok--ok {
  background: var(--green);
  box-shadow: 0 0 4px rgba(46, 204, 113, 0.6);
}

.w7__ok--fail {
  background: var(--red);
  box-shadow: 0 0 4px rgba(255, 71, 87, 0.6);
}

.w7__empty {
  padding: 24px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
