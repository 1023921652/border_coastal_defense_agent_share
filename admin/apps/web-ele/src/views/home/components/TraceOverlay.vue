<script lang="ts" setup>
import type { InsightApi } from '#/api';

import { computed, onMounted, onUnmounted, ref } from 'vue';

import {
  fetchInsightTraces,
  fetchSpanDetail,
  fetchTraceSpans,
} from '#/api';

import {
  OPERATOR_LABELS,
  STAGE_LABELS,
  TRACE_AGENT_COLORS,
} from '../constants/insight';
import JsonTreeView from './JsonTreeView.vue';

/**
 * L1 Trace 全链路透视覆盖层：指控推航迹 → 研判 → 算子 → 推卡 → 方案 →
 * 简报，每轮链路（trace）的全部 span 流水。
 *
 * 数据三端点轻量轮询（5s）：traces 列表 + 选中链路 spans（span 数变化才
 * 重拉）；span 详情按需单查（payload_json 含 request/response/attributes
 * 原文）。左列为**研判管线树**（航迹窗口 → 意图研判 → 威胁评估 → 态势
 * 分析 → 处置方案，按 span.interface 映射；未匹配的轮次/拉取类 span 入
 * 尾部「链路支撑」节点不丢失），节点可展开收起，叶行点击右列看完整
 * request/response 全参数。Esc 关闭。
 */
defineOptions({ name: 'TraceOverlay' });

const props = defineProps<{
  /** 大屏当前焦点目标（过滤器 focus 用） */
  focusTid?: null | string;
}>();

const emit = defineEmits<{ close: [] }>();

const POLL_MS = 5000;

const traces = ref<InsightApi.TraceSummary[]>([]);
const selectedTraceId = ref('');
const spans = ref<InsightApi.TraceSpan[]>([]);
const selectedSpanId = ref<number | null>(null);
const detail = ref<InsightApi.SpanDetail | null>(null);
const loading = ref(false);

let timer: null | ReturnType<typeof setInterval> = null;
let abortController: AbortController | null = null;

// ---------- 数据拉取 ----------

async function refreshTraces(): Promise<void> {
  const resp = await fetchInsightTraces(20, abortController?.signal);
  traces.value = resp.items ?? [];
  if (!selectedTraceId.value && traces.value.length > 0) {
    await selectTrace(traces.value[0]!.trace_id, false);
  }
}

async function refreshSpans(force = false): Promise<void> {
  if (!selectedTraceId.value) return;
  const current = traces.value.find(
    (t) => t.trace_id === selectedTraceId.value,
  );
  // 轻量轮询：span 数没变不重拉（详情按需查，不随轮询刷新）
  if (
    !force &&
    current &&
    spans.value.length > 0 &&
    spans.value.length === current.span_count
  ) {
    return;
  }
  const resp = await fetchTraceSpans(
    selectedTraceId.value,
    abortController?.signal,
  );
  spans.value = resp.items ?? [];
}

async function selectTrace(traceId: string, reset = true): Promise<void> {
  selectedTraceId.value = traceId;
  if (reset) {
    spans.value = [];
    selectedSpanId.value = null;
    detail.value = null;
  }
  await refreshSpans(true);
}

async function loadDetail(span: InsightApi.TraceSpan): Promise<void> {
  selectedSpanId.value = span.id;
  try {
    detail.value = await fetchSpanDetail(span.id, abortController?.signal);
  } catch {
    detail.value = null;
  }
}

async function pollOnce(): Promise<void> {
  loading.value = true;
  try {
    await refreshTraces();
    await refreshSpans();
  } catch {
    // 网络故障静默（下一拍重试）；AbortError 由关闭路径统一忽略
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  abortController = new AbortController();
  void pollOnce();
  timer = setInterval(() => void pollOnce(), POLL_MS);
  window.addEventListener('keydown', onKeydown);
});

onUnmounted(() => {
  if (timer) clearInterval(timer);
  timer = null;
  window.removeEventListener('keydown', onKeydown);
  abortController?.abort();
});

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close');
}

// ---------- 左列管线树派生 ----------

const FILTERS = [
  { id: 'all', label: '全部' },
  { id: 'fail', label: '失败' },
  { id: 'focus', label: '焦点' },
] as const;
type FilterId = (typeof FILTERS)[number]['id'];
const filter = ref<FilterId>('all');

const filteredSpans = computed(() => {
  if (filter.value === 'fail') return spans.value.filter((s) => !s.ok);
  if (filter.value === 'focus' && props.focusTid) {
    return spans.value.filter((s) => s.target_id === props.focusTid);
  }
  return spans.value;
});

/** 管线节点（六阶段叙事，阶段名即智能体角色名；顺序即叙事顺序；
 *  Ⅴ 任务监控智能体暂无数据源恒空置灰，未来接入执行链路打点后自动
 *  点亮——节点恒渲染保结构稳定） */
const PIPELINE_NODES = [
  {
    key: 'perceive',
    label: 'Ⅰ 主控智能体',
    interfaces: ['supervisor_dispatch', 'tracks_window'],
  },
  {
    key: 'assess',
    label: 'Ⅱ 海防研判智能体',
    interfaces: ['assess_intent', 'evaluate_threat'],
  },
  {
    key: 'synthesis',
    label: 'Ⅲ 态势分析智能体',
    interfaces: [
      'assess_situation',
      'maritime_analyze',
      'maritime_agent',
      'c2_push_situation',
    ],
  },
  {
    key: 'plan',
    label: 'Ⅳ 方案生成智能体',
    interfaces: [
      'generate_defense_plan',
      'coa_round',
      'c2_push_coa',
      'c2_get_scenario',
      'c2_get_knowledge',
    ],
  },
  { key: 'monitor', label: 'Ⅴ 任务监控智能体', interfaces: [] },
  {
    key: 'review',
    label: 'Ⅵ 任务复盘智能体',
    interfaces: ['report_round', 'c2_get_target_history', 'c2_push_report'],
  },
] as const;

interface TreeNode {
  failCount: number;
  key: string;
  label: string;
  spans: InsightApi.TraceSpan[];
  totalMs: number;
}

/** 管线树：6 阶段节点恒渲染（空态置灰保结构稳定）+ 尾部「链路支撑」收未匹配 span */
const tree = computed<TreeNode[]>(() => {
  const nodeOfInterface = new Map<string, string>();
  for (const n of PIPELINE_NODES) {
    for (const i of n.interfaces) nodeOfInterface.set(i, n.key);
  }
  const buckets = new Map<string, InsightApi.TraceSpan[]>(
    PIPELINE_NODES.map((n) => [n.key, [] as InsightApi.TraceSpan[]]),
  );
  const other: InsightApi.TraceSpan[] = [];
  for (const s of filteredSpans.value) {
    const key = nodeOfInterface.get(s.interface ?? '');
    if (key) buckets.get(key)?.push(s);
    else other.push(s);
  }
  // 节点内排序：目标 id 升序（链路级置底）+ span id 升序（执行序）
  const byTargetThenId = (
    a: InsightApi.TraceSpan,
    b: InsightApi.TraceSpan,
  ) => {
    const ta = a.target_id ?? '\uffff';
    const tb = b.target_id ?? '\uffff';
    if (ta !== tb) return ta < tb ? -1 : 1;
    return a.id - b.id;
  };
  const build = (
    key: string,
    label: string,
    list: InsightApi.TraceSpan[],
  ): TreeNode => ({
    key,
    label,
    spans: [...list].sort(byTargetThenId),
    failCount: list.filter((s) => !s.ok).length,
    totalMs: list.reduce((acc, s) => acc + (s.duration_ms ?? 0), 0),
  });
  const nodes = PIPELINE_NODES.map((n) =>
    build(n.key, n.label, buckets.get(n.key) ?? []),
  );
  // 链路支撑（轮次根 span / 想定知识库拉取 / 简报推送等）仅在有数据时追加
  if (other.length > 0) nodes.push(build('other', '链路支撑', other));
  return nodes;
});

// 展开态（key 列表，默认全展开；数组操作保持响应性）
const collapsedKeys = ref<string[]>([]);

function toggleNode(key: string): void {
  collapsedKeys.value = collapsedKeys.value.includes(key)
    ? collapsedKeys.value.filter((k) => k !== key)
    : [...collapsedKeys.value, key];
}

function isCollapsed(key: string): boolean {
  return collapsedKeys.value.includes(key);
}

/** trace 内 duration 总和（时间轴色条比例基准） */
const totalDurMs = computed(() =>
  spans.value.reduce((acc, s) => acc + (s.duration_ms ?? 0), 0),
);

const selectedTrace = computed(
  () => traces.value.find((t) => t.trace_id === selectedTraceId.value) ?? null,
);

// ---------- 渲染辅助 ----------

const AGENT_LABELS: Record<string, string> = {
  supervisor: '主控',
  research: '研判',
  operator: '算子',
  c2: '指控',
  plan: '方案',
  report: '简报',
};

function agentColor(agent?: string): string {
  return TRACE_AGENT_COLORS[agent ?? ''] ?? 'rgba(122, 147, 176, 0.9)';
}

function spanName(s: InsightApi.TraceSpan): string {
  return s.name || OPERATOR_LABELS[s.interface ?? ''] || s.interface || '--';
}

/** 叶行名：目标前缀（意图/威胁节点每目标一行时「T-17 · 算子名」一目了然） */
function rowName(s: InsightApi.TraceSpan): string {
  const base = spanName(s);
  return s.target_id ? `${s.target_id} · ${base}` : base;
}

function fmtDur(ms?: null | number): string {
  return typeof ms === 'number' && Number.isFinite(ms)
    ? ms >= 1000
      ? `${(ms / 1000).toFixed(1)}s`
      : `${Math.round(ms)}ms`
    : '--';
}

function fmtTime(ts?: string): string {
  return (ts ?? '').slice(11, 19) || '--:--:--';
}

function barWidth(ms?: null | number): string {
  const total = totalDurMs.value;
  if (total <= 0 || typeof ms !== 'number' || ms <= 0) return '0%';
  return `${Math.min(100, (ms / total) * 100).toFixed(1)}%`;
}
</script>

<template>
  <div class="trace-overlay">
    <header class="tr-head">
      <div class="tr-head__title">
        <b>L1 TRACE</b>
        <span>全链路透视 · 主控智能体 → 海防研判智能体 → 态势分析智能体 → 方案生成智能体 → 任务监控智能体 → 任务复盘智能体</span>
      </div>

      <select
        v-model="selectedTraceId"
        class="tr-head__select num"
        @change="selectTrace(selectedTraceId)"
      >
        <option v-if="traces.length === 0" value="">暂无链路</option>
        <option
          v-for="t in traces"
          :key="t.trace_id"
          :value="t.trace_id"
        >
          {{ (t.started_at ?? '').slice(5, 19) }} · {{ t.root_name ?? t.trace_id }}
          （{{ t.span_count }} span{{ t.fail_count ? ` · ${t.fail_count} 失败` : '' }}）
        </option>
      </select>

      <span class="tr-head__meta">
        <i
          class="tr-head__lamp"
          :class="{ 'is-live': loading }"
        ></i>
        5s 轮询
      </span>
      <button class="tr-head__close" type="button" @click="emit('close')">
        关闭 ESC
      </button>
    </header>

    <div class="tr-body">
      <!-- 左列：span 流水 -->
      <div class="tr-list">
        <div class="tr-list__bar">
          <nav class="tr-list__filters">
            <button
              v-for="f in FILTERS"
              :key="f.id"
              class="tr-list__fbtn"
              :class="{ 'is-active': filter === f.id }"
              type="button"
              @click="filter = f.id"
            >
              {{ f.label }}
            </button>
          </nav>
          <span v-if="selectedTrace" class="tr-list__count num">
            {{ spans.length }} span
          </span>
        </div>

        <div class="tr-list__scroll">
          <template v-if="selectedTraceId">
            <section
              v-for="node in tree"
              :key="node.key"
              class="tr-node"
              :class="{ 'is-empty': node.spans.length === 0 }"
            >
              <button
                class="tr-node__head"
                type="button"
                :title="node.label"
                @click="toggleNode(node.key)"
              >
                <i
                  class="tr-node__caret"
                  :class="{ 'is-closed': isCollapsed(node.key) }"
                ></i>
                <span class="tr-node__label">{{ node.label }}</span>
                <span v-if="node.failCount > 0" class="tr-node__fail num">
                  {{ node.failCount }} 失败
                </span>
                <span class="tr-node__meta num">
                  {{ node.spans.length }} · {{ fmtDur(node.totalMs) }}
                </span>
              </button>
              <div v-show="!isCollapsed(node.key)" class="tr-node__kids">
                <button
                  v-for="s in node.spans"
                  :key="s.id"
                  class="tr-row"
                  :class="{
                    'is-active': s.id === selectedSpanId,
                    'is-fail': !s.ok,
                  }"
                  type="button"
                  @click="loadDetail(s)"
                >
                  <span
                    class="tr-row__agent"
                    :style="{
                      color: agentColor(s.agent),
                      borderColor: agentColor(s.agent),
                    }"
                  >
                    {{ AGENT_LABELS[s.agent ?? ''] ?? s.agent }}
                  </span>
                  <span class="tr-row__name" :title="s.error ?? s.input_summary ?? ''">
                    {{ rowName(s) }}
                  </span>
                  <span class="tr-row__time num">{{ fmtTime(s.ts) }}</span>
                  <span class="tr-row__dur num">{{ fmtDur(s.duration_ms) }}</span>
                  <span class="tr-row__bar">
                    <i
                      :style="{
                        width: barWidth(s.duration_ms),
                        background: agentColor(s.agent),
                      }"
                    ></i>
                  </span>
                </button>
                <p v-if="node.spans.length === 0" class="tr-node__empty">
                  暂无数据
                </p>
              </div>
            </section>
          </template>
          <p v-else class="tr-list__empty">
            暂无链路记录（跑一轮研判后生成）
          </p>
        </div>
      </div>

      <!-- 右列：选中 span 详情 -->
      <div class="tr-detail">
        <template v-if="detail">
          <h5 class="tr-detail__title">
            {{ detail.name || detail.interface }}
            <span
              class="tr-detail__agent"
              :style="{
                color: agentColor(detail.agent),
                borderColor: agentColor(detail.agent),
              }"
            >
              {{ AGENT_LABELS[detail.agent ?? ''] ?? detail.agent }}
            </span>
          </h5>
          <dl class="tr-detail__fields">
            <div><dt>阶段</dt><dd>{{ STAGE_LABELS[detail.stage_no ?? 0] ?? detail.stage_no }}</dd></div>
            <div><dt>接口</dt><dd class="num">{{ detail.interface }}</dd></div>
            <div><dt>目标</dt><dd class="num">{{ detail.target_id ?? '链路级' }}</dd></div>
            <div><dt>态势</dt><dd class="num">{{ detail.task_id ?? '--' }}</dd></div>
            <div><dt>耗时</dt><dd class="num">{{ fmtDur(detail.duration_ms) }}</dd></div>
            <div><dt>时刻</dt><dd class="num">{{ fmtTime(detail.ts) }}</dd></div>
            <div><dt>状态</dt><dd :class="detail.ok ? 'is-ok' : 'is-fail'">
              {{ detail.ok ? '成功' : '失败' }}
            </dd></div>
            <div v-if="detail.trace_id"><dt>链路</dt><dd class="num">{{ detail.trace_id }}</dd></div>
          </dl>
          <p v-if="detail.input_summary" class="tr-detail__summary">
            <b>入</b>{{ detail.input_summary }}
          </p>
          <p v-if="detail.output_summary" class="tr-detail__summary">
            <b>出</b>{{ detail.output_summary }}
          </p>
          <p v-if="detail.error" class="tr-detail__summary is-fail">
            <b>错</b>{{ detail.error }}
          </p>
          <div class="tr-detail__json">
            <JsonTreeView :data="detail.payload ?? null" />
          </div>
        </template>
        <p v-else class="tr-detail__empty">点击左侧 span 查看完整过程数据（request / response）</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trace-overlay {
  position: absolute;
  inset: 0;
  z-index: 50;
  display: flex;
  flex-direction: column;
  padding: 10px;
  background: rgba(5, 8, 16, 0.97);
  border: 1px solid rgba(165, 91, 234, 0.35);
  animation: tr-fadein 0.2s ease;
}

@keyframes tr-fadein {
  from {
    opacity: 0;
  }
}

/* 顶栏 */
.tr-head {
  display: flex;
  flex-shrink: 0;
  gap: 14px;
  align-items: center;
  padding: 8px 12px;
  margin-bottom: 8px;
  background: linear-gradient(90deg, rgba(165, 91, 234, 0.12), rgba(13, 21, 38, 0.6));
  border: 1px solid rgba(165, 91, 234, 0.3);
}

.tr-head__title {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
}

.tr-head__title b {
  font-size: 15px;
  letter-spacing: 3px;
  color: #c99bf5;
}

.tr-head__title span {
  font-size: 10px;
  letter-spacing: 1px;
  color: var(--txt-faint);
}

.tr-head__select {
  flex: 1;
  min-width: 0;
  max-width: 520px;
  padding: 3px 8px;
  font-size: 11px;
  color: var(--txt);
  background: var(--bg3);
  border: 1px solid rgba(165, 91, 234, 0.35);
  border-radius: 2px;
}

.tr-head__meta {
  display: flex;
  flex-shrink: 0;
  gap: 6px;
  align-items: center;
  font-size: 10.5px;
  color: var(--txt-faint);
}

.tr-head__lamp {
  width: 7px;
  height: 7px;
  background: #39507a;
  border-radius: 50%;
}

.tr-head__lamp.is-live {
  background: var(--purple);
}

.tr-head__close {
  flex-shrink: 0;
  padding: 3px 12px;
  font-size: 11px;
  letter-spacing: 1px;
  color: var(--txt-dim);
  cursor: pointer;
  background: rgba(7, 11, 20, 0.6);
  border: 1px solid rgba(0, 229, 255, 0.25);
  border-radius: 2px;
}

.tr-head__close:hover {
  color: var(--cyan);
  border-color: rgba(0, 229, 255, 0.5);
}

/* 主体两列 */
.tr-body {
  display: grid;
  flex: 1;
  grid-template-columns: minmax(0, 1.1fr) minmax(340px, 0.9fr);
  gap: 8px;
  min-height: 0;
}

/* 左列 */
.tr-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--bg2);
  border: 1px solid rgba(0, 229, 255, 0.12);
}

.tr-list__bar {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  border-bottom: 1px solid rgba(0, 229, 255, 0.1);
}

.tr-list__filters {
  display: flex;
  gap: 2px;
}

.tr-list__fbtn {
  padding: 1px 10px;
  font-size: 10.5px;
  letter-spacing: 1px;
  color: var(--txt-dim);
  cursor: pointer;
  background: rgba(7, 11, 20, 0.6);
  border: 1px solid rgba(0, 229, 255, 0.12);
}

.tr-list__fbtn.is-active {
  color: var(--purple);
  background: rgba(165, 91, 234, 0.1);
  border-color: rgba(165, 91, 234, 0.45);
}

.tr-list__count {
  font-size: 10px;
  color: var(--txt-faint);
}

.tr-list__scroll {
  flex: 1;
  min-height: 0;
  padding: 6px 10px 10px;
  overflow: auto;
}

/* 管线树节点 */
.tr-node {
  margin-bottom: 6px;
}

.tr-node__head {
  display: flex;
  gap: 6px;
  align-items: center;
  width: 100%;
  padding: 4px 6px;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
  user-select: none;
  background: rgba(13, 21, 38, 0.7);
  border: 1px solid rgba(0, 229, 255, 0.14);
  border-left: 2px solid var(--cyan);
}

.tr-node__head:hover {
  background: rgba(0, 229, 255, 0.08);
}

.tr-node.is-empty .tr-node__head {
  color: var(--txt-faint);
  cursor: default;
  background: none;
  border-left-color: rgba(122, 147, 176, 0.3);
}

.tr-node__caret {
  flex-shrink: 0;
  width: 0;
  height: 0;
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
  border-left: 5px solid var(--cyan);
  transition: transform 0.15s ease;
}

.tr-node__caret.is-closed {
  transform: rotate(-90deg);
}

.tr-node.is-empty .tr-node__caret {
  border-left-color: var(--txt-faint);
}

/* 阶段名（智能体名）较长：允许收缩截断，悬浮按钮 title 可看全名 */
.tr-node__label {
  overflow: hidden;
  font-weight: 700;
  letter-spacing: 1px;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tr-node.is-empty .tr-node__label {
  color: var(--txt-faint);
}

.tr-node__fail {
  padding: 0 5px;
  font-size: 9px;
  line-height: 14px;
  color: var(--red);
  border: 1px solid rgba(255, 71, 87, 0.5);
  border-radius: 2px;
}

.tr-node__meta {
  flex-shrink: 0;
  margin-left: auto;
  font-size: 9.5px;
  color: var(--txt-dim);
}

/* 叶行容器：左引导连线（树形缩进范式） */
.tr-node__kids {
  margin: 2px 0 0 14px;
  border-left: 1px solid rgba(0, 229, 255, 0.18);
}

.tr-node__empty {
  padding: 6px 10px;
  font-size: 10px;
  letter-spacing: 2px;
  color: var(--txt-faint);
}

.tr-row {
  display: grid;
  grid-template-columns: 38px minmax(0, 1fr) 56px 52px 64px;
  gap: 6px;
  align-items: center;
  width: 100%;
  padding: 3px 6px;
  font-size: 11px;
  text-align: left;
  cursor: pointer;
  background: none;
  border: none;
  border-left: 2px solid transparent;
}

.tr-row:hover {
  background: rgba(0, 229, 255, 0.06);
}

.tr-row.is-active {
  background: rgba(165, 91, 234, 0.1);
  border-left-color: var(--purple);
}

.tr-row.is-fail {
  background: rgba(255, 71, 87, 0.07);
}

.tr-row__agent {
  padding: 0 4px;
  font-size: 9px;
  line-height: 14px;
  text-align: center;
  border: 1px solid;
  border-radius: 2px;
}

.tr-row__name {
  overflow: hidden;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tr-row__time,
.tr-row__dur {
  font-size: 9.5px;
  color: var(--txt-dim);
  text-align: right;
}

.tr-row__bar {
  height: 5px;
  background: rgba(122, 147, 176, 0.15);
}

.tr-row__bar i {
  display: block;
  height: 100%;
  border-radius: 1px;
  transition: width 0.4s ease;
}

.tr-list__empty {
  padding: 40px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}

/* 右列 */
.tr-detail {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 10px;
  background: var(--bg2);
  border: 1px solid rgba(165, 91, 234, 0.2);
}

.tr-detail__title {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--txt);
}

.tr-detail__agent {
  padding: 0 6px;
  font-size: 9.5px;
  line-height: 16px;
  border: 1px solid;
  border-radius: 2px;
}

/* 参数表：每字段独占一行（dt 左标签 / dd 右值），长值换行可读不截断 */
.tr-detail__fields {
  display: grid;
  grid-template-columns: 1fr;
  margin: 0 0 10px;
  background: var(--bg3);
  border: 1px solid rgba(0, 229, 255, 0.08);
}

.tr-detail__fields > div {
  display: flex;
  gap: 10px;
  align-items: baseline;
  padding: 4px 9px;
  border-bottom: 1px solid rgba(122, 147, 176, 0.12);
}

.tr-detail__fields > div:last-child {
  border-bottom: none;
}

.tr-detail__fields dt {
  flex-shrink: 0;
  font-size: 9px;
  letter-spacing: 2px;
  color: var(--txt-faint);
}

.tr-detail__fields dd {
  min-width: 0;
  margin: 0 0 0 auto;
  font-size: 11px;
  text-align: right;
  word-break: break-all;
  color: var(--txt-dim);
}

/* 状态行：圆点 + 文字（成功绿 / 失败红）快速扫读 */
.tr-detail__fields dd.is-ok,
.tr-detail__fields dd.is-fail {
  display: inline-flex;
  gap: 5px;
  align-items: center;
}

.tr-detail__fields dd.is-ok {
  color: var(--green);
}

.tr-detail__fields dd.is-fail {
  color: var(--red);
}

.tr-detail__fields dd.is-ok::before,
.tr-detail__fields dd.is-fail::before {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  content: '';
  border-radius: 50%;
}

.tr-detail__fields dd.is-ok::before {
  background: var(--green);
  box-shadow: 0 0 5px var(--green);
}

.tr-detail__fields dd.is-fail::before {
  background: var(--red);
  box-shadow: 0 0 5px var(--red);
}

.tr-detail__summary {
  padding: 4px 7px;
  margin: 0 0 4px;
  font-size: 10.5px;
  line-height: 1.5;
  word-break: break-all;
  color: var(--txt-dim);
  background: var(--bg3);
}

.tr-detail__summary b {
  margin-right: 6px;
  font-size: 9px;
  color: var(--cyan);
}

.tr-detail__summary.is-fail {
  color: var(--red);
  border-left: 2px solid rgba(255, 71, 87, 0.6);
}

.tr-detail__summary.is-fail b {
  color: var(--red);
}

.tr-detail__json {
  flex: 1;
  min-height: 0;
  margin-top: 6px;
  padding: 6px 8px;
  overflow: auto;
  font-size: 10px;
  background: rgba(7, 11, 20, 0.6);
  border: 1px solid rgba(0, 229, 255, 0.1);
}

.tr-detail__empty {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  letter-spacing: 2px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
