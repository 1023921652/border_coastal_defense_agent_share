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
 * 链路追踪（L1 Trace）全链路透视覆盖层：主控咨询（值班员对话）+ 指控推航迹 →
 * 研判 → 算子 → 推卡 → 方案 → 简报，每轮链路（trace）的全部 span 流水。
 *
 * 数据三端点轻量轮询（5s）：traces 列表 + 选中链路 spans（span 数变化才
 * 重拉）；span 详情按需单查（payload_json 含 request/response/attributes
 * 原文）。左列为**两级嵌套管线树**（镜像 W1 任务层级）：「主控咨询智能体」
 * 值班员对话轮居首（轮根 + 子智能体调用/本地工具两个第二层节点）；根「主控智能体
 * 调度」直属 activation/调度叶 + 嵌套海防研判、态势分析两个第二层节点
 * （缩进表达层级），Ⅳ~Ⅵ 方案/监控/复盘独立链路平铺其后；未匹配的
 * 轮次/收尾/拉取类 span 入尾部「链路支撑」节点不丢失。节点带状态徽章
 * （父=全部子孙叶聚合：任一失败=fail、轮完成且无失败=done、有 span 轮
 * 未完=run、无 span=idle）与区间耗时（并行不重复计费）；叶行甘特条按
 * trace 时间轴绝对定位（并行算子左对齐同起点）。两级节点均可折叠，叶行
 * 点击右列看完整 request/response 全参数。Esc 关闭。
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

/** 轮完成判定：trace 含收尾 span 即完（supervisor_activation 是 activator
 *  在整轮外围打的、finally 最晚落库；旧轮数据回退 maritime_round 存在性）。
 *  判定基于全量 spans——不受过滤器影响，父节点不会因过滤提前「完成」 */
const roundDone = computed(() =>
  spans.value.some(
    (s) =>
      s.interface === 'supervisor_activation' ||
      s.interface === 'maritime_round' ||
      s.interface === 'supervisor_consult',
  ),
);

/** 区间耗时（并行不重复计费）：max(完成时刻) - min(开始时刻=ts-duration)；
 *  ts/duration 非法跳过该项，全无效返 null */
function wallMs(list: InsightApi.TraceSpan[]): null | number {
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (const s of list) {
    const end = Date.parse(s.ts ?? '');
    if (!Number.isFinite(end)) continue;
    const dur =
      typeof s.duration_ms === 'number' && Number.isFinite(s.duration_ms)
        ? Math.max(0, s.duration_ms)
        : 0;
    const start = end - dur;
    if (start < minStart) minStart = start;
    if (end > maxEnd) maxEnd = end;
  }
  return minStart === Number.POSITIVE_INFINITY || maxEnd < minStart
    ? null
    : maxEnd - minStart;
}

type NodeBadge = 'done' | 'fail' | 'idle' | 'run';

const NODE_BADGE_TEXT: Record<NodeBadge, string> = {
  done: '完成',
  run: '执行中',
  fail: '失败',
  idle: '空闲',
};

/** 节点状态（父=全部子孙叶聚合铁律）：无 span=idle；任一失败=fail；
 *  轮完成且无失败=done；有 span 轮未完=run */
function nodeBadge(list: InsightApi.TraceSpan[]): NodeBadge {
  if (list.length === 0) return 'idle';
  if (list.some((s) => !s.ok)) return 'fail';
  return roundDone.value ? 'done' : 'run';
}

/** L1 不展示的 span（研判轮内部叙事节点，语义不属「链路支撑」）；
 *  数据仍落库供 W1 轮流水与 atraces 根摘要消费——仅展示层过滤 */
const HIDDEN_IFACES = new Set([
  'activate_situation_agent',
  'maritime_analyze',
  'maritime_round',
  // 调度变体经 ToolTraceMiddleware 记的工具 span，与 service 层
  // supervisor_dispatch 叙事 span 语义重复（同指「跑了一轮研判」）
  'run_maritime_round',
]);

/** 管线树结构（两级嵌套，镜像 W1 三层任务层级）：「主控咨询智能体」（值班员
 *  对话轮，backend ToolTraceMiddleware 埋点 + supervisor_consult 轮根）居首，
 *  下辖子智能体调用/本地工具两个第二层节点；根「主控智能体调度」直属
 *  activation/dispatch 叶 + 嵌套海防研判、态势分析两个第二层节点；
 *  Ⅳ~Ⅵ 方案/监控/复盘独立链路平铺。Ⅴ 任务监控智能体暂无数据源恒
 *  idle 置灰，未来接入执行链路打点后自动点亮——节点恒渲染保结构稳定；
 *  想定拉取/激活叙事类 span 与 MCP 动态名工具归尾部「链路支撑」other
 *  桶不丢失（HIDDEN_IFACES 研判轮内部冗余节点直接跳过不展示） */
const PIPELINE_NODES = [
  {
    key: 'consult',
    label: '主控咨询智能体',
    leaves: ['supervisor_consult'],
    children: [
      {
        key: 'consult-subagents',
        label: '子智能体调用',
        leaves: [
          'route_to_maritime_consult',
          'route_to_coa',
          'route_to_rag_search',
          'route_to_weather',
          'op_coa',
        ],
      },
      {
        key: 'consult-local',
        label: '本地工具',
        leaves: [
          'get_current_time',
          'ui_open_panel',
          'ui_close_panel',
          'ui_toggle_maximize',
          'ui_minimize_panel',
          'ui_toggle_sidebar',
        ],
      },
    ],
  },
  {
    key: 'supervisor',
    label: '主控智能体调度',
    leaves: ['supervisor_activation', 'supervisor_dispatch'],
    children: [
      {
        key: 'maritime',
        label: '海防研判智能体',
        leaves: ['tracks_window', 'assess_intent', 'evaluate_threat'],
      },
      {
        key: 'situation',
        label: '态势分析智能体',
        leaves: ['assess_situation', 'situation_agent', 'c2_push_situation'],
      },
    ],
  },
  {
    key: 'plan',
    label: 'Ⅳ 方案生成智能体',
    leaves: [
      'generate_defense_plan',
      'coa_round',
      'c2_push_coa',
      'c2_get_scenario',
      'c2_get_knowledge',
    ],
  },
  { key: 'monitor', label: 'Ⅴ 任务监控智能体', leaves: [] },
  {
    key: 'review',
    label: 'Ⅵ 任务复盘智能体',
    leaves: ['report_round', 'c2_get_target_history', 'c2_push_report'],
  },
] as const;

interface NodeSpec {
  children?: readonly {
    key: string;
    label: string;
    leaves: readonly string[];
  }[];
  key: string;
  label: string;
  leaves: readonly string[];
}

interface TreeNode {
  badge: NodeBadge;
  children: TreeNode[];
  failCount: number;
  key: string;
  label: string;
  /** 直属叶行（已按 leaves 声明序排序）；第二层节点无 children */
  spans: InsightApi.TraceSpan[];
  /** 全部子孙叶数（第一层聚合口径） */
  spanCount: number;
  wallMs: null | number;
}

/** 管线树：第一层节点（直属叶行 + 第二层节点）+ 平铺节点 + 尾部
 *  「链路支撑」桶。第一层状态/耗时聚合含直属叶+全部子孙叶（父完成=
 *  全部完成铁律）；节点 meta = span 数 · 区间耗时（并行不重复计费） */
const tree = computed<TreeNode[]>(() => {
  // 统一断言到 NodeSpec（as const 字面量联合里平铺节点无 children 键）
  const specs: readonly NodeSpec[] = PIPELINE_NODES;
  const owner = new Map<string, { childKey?: string; nodeKey: string }>();
  for (const n of specs) {
    for (const i of n.leaves) owner.set(i, { nodeKey: n.key });
    for (const c of n.children ?? []) {
      for (const i of c.leaves) owner.set(i, { childKey: c.key, nodeKey: n.key });
    }
  }
  const own = new Map<string, InsightApi.TraceSpan[]>(
    specs.map((n) => [n.key, [] as InsightApi.TraceSpan[]]),
  );
  const kids = new Map<string, InsightApi.TraceSpan[]>(
    specs.flatMap((n) =>
      (n.children ?? []).map((c) => [
        `${n.key}.${c.key}`,
        [] as InsightApi.TraceSpan[],
      ]),
    ),
  );
  const other: InsightApi.TraceSpan[] = [];
  for (const s of filteredSpans.value) {
    const o = owner.get(s.interface ?? '');
    if (!o) {
      // 研判轮内部叙事节点不进「链路支撑」桶（roundDone 判定走原始
      // spans 列表，不受此处过滤影响）
      if (HIDDEN_IFACES.has(s.interface ?? '')) continue;
      other.push(s);
    }
    else if (o.childKey) kids.get(`${o.nodeKey}.${o.childKey}`)?.push(s);
    else own.get(o.nodeKey)?.push(s);
  }
  // 叶行排序：子任务序（leaves 声明序，如 意图×N → 威胁×N）→ 目标 id
  // 升序（链路级置底）→ span id 升序（执行序）
  const makeSorter = (ifaceOrder: readonly string[]) => {
    const orderOf = (iface?: string) => {
      const i = ifaceOrder.indexOf(iface ?? '');
      return i === -1 ? Number.MAX_SAFE_INTEGER : i;
    };
    return (a: InsightApi.TraceSpan, b: InsightApi.TraceSpan) => {
      const oa = orderOf(a.interface);
      const ob = orderOf(b.interface);
      if (oa !== ob) return oa - ob;
      const ta = a.target_id ?? '\uffff';
      const tb = b.target_id ?? '\uffff';
      if (ta !== tb) return ta < tb ? -1 : 1;
      return a.id - b.id;
    };
  };
  const build = (
    key: string,
    label: string,
    list: InsightApi.TraceSpan[],
    ifaceOrder: readonly string[],
    childNodes: TreeNode[] = [],
  ): TreeNode => {
    // 聚合口径：直属叶 + 全部子孙叶（父状态/耗时铁律）
    const all = [...list, ...childNodes.flatMap((c) => c.spans)];
    return {
      badge: nodeBadge(all),
      children: childNodes,
      failCount: all.filter((s) => !s.ok).length,
      key,
      label,
      spans: [...list].sort(makeSorter(ifaceOrder)),
      spanCount: all.length,
      wallMs: wallMs(all),
    };
  };
  const nodes = specs.map((n) =>
    build(
      n.key,
      n.label,
      own.get(n.key) ?? [],
      n.leaves,
      (n.children ?? []).map((c) =>
        build(
          `${n.key}.${c.key}`,
          c.label,
          kids.get(`${n.key}.${c.key}`) ?? [],
          c.leaves,
        ),
      ),
    ),
  );
  // 链路支撑（轮次根 span / 研判收尾 / 想定知识库拉取等）仅在有数据时追加
  if (other.length > 0) nodes.push(build('other', '链路支撑', other, []));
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

/** 叶行名：OPERATOR_LABELS 用户措辞优先（「意图研判」而非算子内部名），
 *  逐目标行「{tid}意图研判」格式（贴 W1 任务树子任务措辞） */
function rowName(s: InsightApi.TraceSpan): string {
  const label = OPERATOR_LABELS[s.interface ?? ''] ?? s.name ?? s.interface ?? '--';
  return s.target_id ? `${s.target_id}${label}` : label;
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

/** trace 甘特时间轴：[t0,t1] = [min(ts-duration), max(ts)]（叶行 bar 绝对
 *  定位基准——并行算子左对齐同起点一目了然）；无有效 ts 返 null */
const traceAxis = computed<{ t0: number; t1: number } | null>(() => {
  let t0 = Number.POSITIVE_INFINITY;
  let t1 = Number.NEGATIVE_INFINITY;
  for (const s of spans.value) {
    const end = Date.parse(s.ts ?? '');
    if (!Number.isFinite(end)) continue;
    const dur =
      typeof s.duration_ms === 'number' && Number.isFinite(s.duration_ms)
        ? Math.max(0, s.duration_ms)
        : 0;
    const start = end - dur;
    if (start < t0) t0 = start;
    if (end > t1) t1 = end;
  }
  return t0 === Number.POSITIVE_INFINITY || t1 <= t0 ? null : { t0, t1 };
});

/** 叶行甘特条：left/width 按时间轴绝对定位（最小宽 0.8% 保毫秒 span
 *  可见）；ts/duration 非法整条隐藏（width 0） */
function barPos(s: InsightApi.TraceSpan): { left: string; width: string } {
  const ax = traceAxis.value;
  const end = Date.parse(s.ts ?? '');
  const dur =
    typeof s.duration_ms === 'number' && Number.isFinite(s.duration_ms)
      ? Math.max(0, s.duration_ms)
      : null;
  if (!ax || !Number.isFinite(end) || dur === null) {
    return { left: '0%', width: '0%' };
  }
  const span = ax.t1 - ax.t0;
  const left = Math.min(100, Math.max(0, ((end - dur - ax.t0) / span) * 100));
  const width = Math.min(100 - left, Math.max((dur / span) * 100, 0.8));
  return { left: `${left.toFixed(1)}%`, width: `${width.toFixed(1)}%` };
}
</script>

<template>
  <div class="trace-overlay">
    <header class="tr-head">
      <div class="tr-head__title">
        <b>链路追踪</b>
        <span>全链路透视 · 主控智能体调度 → 海防研判智能体 → 态势分析智能体 → 方案生成智能体 → 任务监控智能体 → 任务复盘智能体</span>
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
        关闭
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
              :class="{ 'is-empty': node.badge === 'idle' }"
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
                <span class="tr-node__bdg" :class="`is-${node.badge}`">
                  {{ NODE_BADGE_TEXT[node.badge] }}
                </span>
                <span v-if="node.failCount > 0" class="tr-node__fail num">
                  {{ node.failCount }} 失败
                </span>
                <span class="tr-node__meta num">
                  {{ node.spanCount }} · {{ fmtDur(node.wallMs) }}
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
                        left: barPos(s).left,
                        width: barPos(s).width,
                        background: agentColor(s.agent),
                      }"
                    ></i>
                  </span>
                </button>
                <section
                  v-for="c in node.children"
                  :key="c.key"
                  class="tr-node tr-node--sub"
                  :class="{ 'is-empty': c.badge === 'idle' }"
                >
                  <button
                    class="tr-node__head tr-node__head--sub"
                    type="button"
                    :title="c.label"
                    @click="toggleNode(c.key)"
                  >
                    <i
                      class="tr-node__caret"
                      :class="{ 'is-closed': isCollapsed(c.key) }"
                    ></i>
                    <span class="tr-node__label">{{ c.label }}</span>
                    <span class="tr-node__bdg" :class="`is-${c.badge}`">
                      {{ NODE_BADGE_TEXT[c.badge] }}
                    </span>
                    <span v-if="c.failCount > 0" class="tr-node__fail num">
                      {{ c.failCount }} 失败
                    </span>
                    <span class="tr-node__meta num">
                      {{ c.spanCount }} · {{ fmtDur(c.wallMs) }}
                    </span>
                  </button>
                  <div v-show="!isCollapsed(c.key)" class="tr-node__kids">
                    <button
                      v-for="s in c.spans"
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
                            left: barPos(s).left,
                            width: barPos(s).width,
                            background: agentColor(s.agent),
                          }"
                        ></i>
                      </span>
                    </button>
                    <p v-if="c.spans.length === 0" class="tr-node__empty">
                      暂无数据
                    </p>
                  </div>
                </section>
                <p v-if="node.spanCount === 0" class="tr-node__empty">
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
          <p v-if="detail.error" class="tr-detail__summary is-fail">
            <b>错</b>{{ detail.error }}
          </p>
          <div class="tr-detail__json">
            <!-- payload 摊平渲染（对话面 span 的 SystemMessage/HumanMessage/
                 ToolMessage/AIMessage 等键即顶层键） -->
            <JsonTreeView :data="{ ...(detail.payload ?? {}) }" />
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
  margin-top: 4px; /* 主副标题纵向间距 */
  padding-left: 4px; /* 副标题相对主标题左缘微缩进 */
  font-size: 12px;
  letter-spacing: 1px;
  color: var(--txt-dim);
  white-space: nowrap; /* 六智能体流程名单行完整展示（核心叙事） */
}

.tr-head__select {
  flex: 0 1 auto;
  /* 左右 auto 平分剩余空间：下拉框落在副标题右端与「5s 轮询」之间正中；
     空间不足时 auto 归零退化为紧排 */
  margin: 0 auto;
  min-width: 180px;
  max-width: 360px;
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

/* 节点状态徽章（配色同 W1 任务徽章：done 绿 / run 青 / fail 红 / idle 灰） */
.tr-node__bdg {
  flex-shrink: 0;
  padding: 0 5px;
  font-size: 9px;
  line-height: 14px;
  border: 1px solid;
  border-radius: 2px;
}

.tr-node__bdg.is-done {
  color: var(--green);
  border-color: rgba(46, 204, 113, 0.4);
}

.tr-node__bdg.is-run {
  color: var(--cyan);
  border-color: rgba(0, 229, 255, 0.4);
}

.tr-node__bdg.is-fail {
  color: var(--red);
  border-color: rgba(255, 71, 87, 0.5);
}

.tr-node__bdg.is-idle {
  color: var(--txt-faint);
  border-color: rgba(122, 147, 176, 0.3);
}

.tr-node__meta {
  flex-shrink: 0;
  margin-left: auto;
  font-size: 9.5px;
  color: var(--txt-dim);
}

/* 第二层节点（海防研判/态势分析智能体）：轻量化头部，嵌在父 kids 连线内 */
.tr-node--sub {
  margin: 2px 0;
}

.tr-node__head--sub {
  font-size: 11px;
  background: rgba(13, 21, 38, 0.45);
  border-left-color: rgba(0, 229, 255, 0.45);
}

.tr-node__head--sub .tr-node__label {
  font-weight: 600;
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

/* 甘特条：按 trace 时间轴绝对定位（left=开始时刻偏移，并行算子左对齐
 * 同起点一目了然；最小宽由 barPos 保 0.8%） */
.tr-row__bar {
  position: relative;
  height: 5px;
  background: rgba(122, 147, 176, 0.15);
}

.tr-row__bar i {
  position: absolute;
  top: 0;
  height: 100%;
  border-radius: 1px;
  transition:
    left 0.4s ease,
    width 0.4s ease;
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
