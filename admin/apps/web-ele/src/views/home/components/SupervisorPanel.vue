<script lang="ts" setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';

import { OPERATOR_LABELS } from '../constants/insight';

/**
 * V3 W1 主控智能体调度（对齐 HTML 原型，数据源=研判轮 trace 全 span 聚合）：
 * 统计条 + 目标×六阶段矩阵（六阶段叙事口径，Ⅳ~Ⅵ 按需阶段恒灰）+
 * 研判播报流 + 垂直任务流水（原型 .tk 行）。
 *
 * 时间进度渲染（虚拟回放时钟）：span 仅在环节完成时落库，且 flusher 3s
 * 批量写 + 缓存 3s + 轮询 1s → 毫秒级环节同批同时可见，纯数据驱动无推进
 * 过程感。回放时钟按真实 ts 顺序与相对间隔逐 span 点亮（顺序/间隔真实），
 * 节奏受两参数控制：相邻最小点亮间隔 / 整轮最短展示时长（智能体 ~3s 环节
 * 拉伸后清晰可见）。下一轮 trace_id 变化自动重置从 Ⅰ 重新推进（循环往复）。
 * 任务流水尾部 running 行由管线固定拓扑推断（第一个未点亮环节）。
 */
defineOptions({ name: 'SupervisorPanel' });

const props = defineProps<{
  /** 研判播报流（maritime_agent 最近 span 摘要） */
  broadcasts?: InsightApi_BroadcastItem[];
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 按需任务（coa_agent / report_agent 散 span） */
  demandTasks?: InsightApi_DemandTask[];
  /** 最新研判轮全景（null=无研判数据） */
  pipeline: InsightApi_PipelineRound | null;
  /** 航迹窗口目标（行身份基座） */
  targets: InsightApi_WindowTarget[];
}>();

const emit = defineEmits<{ select: [tid: string] }>();

/** 仅本文件需要的最小类型引用（避免循环依赖，类型直取 api 层） */
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_PipelineRound = import('#/api').InsightApi.PipelineRound;
type InsightApi_RoundSpan = import('#/api').InsightApi.RoundSpan;
type InsightApi_BroadcastItem = import('#/api').InsightApi.BroadcastItem;
type InsightApi_DemandTask = import('#/api').InsightApi.DemandTask;

/** 矩阵列（两行列头：罗马数字+智能体名；六阶段叙事口径，与 L1 管线树一致。
 *  Ⅳ~Ⅵ 为按需阶段（独立链路），研判轮内恒 idle 灰态 */
const STAGE_COLS = [
  { num: 'Ⅰ', label: '主控智能体', key: 'perceive' },
  { num: 'Ⅱ', label: '海防研判智能体', key: 'assess' },
  { num: 'Ⅲ', label: '态势分析智能体', key: 'synth' },
  { num: 'Ⅳ', label: '方案生成智能体', key: 'plan' },
  { num: 'Ⅴ', label: '任务监控智能体', key: 'monitor' },
  { num: 'Ⅵ', label: '任务复盘智能体', key: 'review' },
] as const;
type CellState = 'done' | 'hold' | 'idle' | 'run';

/** 一轮研判 span 产生顺序的固定拓扑（「执行中」推断依据） */
const ROUND_SEQUENCE = [
  'supervisor_dispatch',
  'tracks_window',
  'assess_intent',
  'evaluate_threat',
  'assess_situation',
  'maritime_analyze',
  'maritime_agent',
  'c2_push_situation',
] as const;

/**
 * 语义阶段拓扑序：span 落库序（id asc）中外层包裹 span（maritime_round 根 /
 * maritime_analyze 节点）在轮/节点结束时才 record，排在内部子 span（如
 * c2_push_situation）之后；ts 仅秒级无法恢复语义序。根 span 取 -1（轮启动
 * 最前），未知 interface 垫尾（ROUND_SEQUENCE.length）按原序点亮。
 */
const TOPO_ORDER: ReadonlyMap<string, number> = new Map([
  ['maritime_round', -1],
  ...ROUND_SEQUENCE.map((x, i) => [x, i] as const),
]);

const spans = computed<InsightApi_RoundSpan[]>(
  () => props.pipeline?.spans ?? [],
);
const hasRound = computed(() => props.pipeline !== null);

/** 回放/流水展示序：按拓扑序稳定排序（同拓扑位保持原 id 序，批次内不乱序） */
const orderedSpans = computed<InsightApi_RoundSpan[]>(() => {
  const tail = ROUND_SEQUENCE.length;
  return spans.value
    .map((s, idx) => ({
      idx,
      order: TOPO_ORDER.get(s.interface ?? '') ?? tail,
      s,
    }))
    .sort((a, b) => a.order - b.order || a.idx - b.idx)
    .map((x) => x.s);
});

// --- 虚拟回放时钟（数据真实、节奏工程化） ---
/** 相邻 span 点亮最小间隔（毫秒级算子环节拉开可读节奏） */
const LIT_GAP_MS = 900;
/** 一轮回放最短总时长（保证智能体环节 running 期可见） */
const ROUND_MIN_SHOW_MS = 12_000;

/**
 * 每个 span 的点亮时刻表（ms，相对会话起点；单调递增保证）。
 * relTs 只取相对首 span 差值（同轮同偏移，跨时区浏览器安全）；
 * ts 非法置 0 排最前不阻断调度。快照追加（轮进行中轮询到更多 span）
 * 重算幂等：前缀不变、新 span 排表尾。
 */
const litSchedule = computed<number[]>(() => {
  const list = orderedSpans.value;
  if (list.length === 0) return [];
  const t0 = Date.parse(list[0]!.ts ?? '');
  const rels = list.map((s) => {
    const t = Date.parse(s.ts ?? '');
    return Number.isNaN(t) || Number.isNaN(t0) || t < t0 ? 0 : t - t0;
  });
  const roundMs = Math.max(...rels, 1);
  const stretch = Math.max(1, ROUND_MIN_SHOW_MS / roundMs);
  const schedule: number[] = [];
  let prev = 0;
  for (const rel of rels) {
    const at = Math.max(prev + LIT_GAP_MS, rel * stretch);
    schedule.push(at);
    prev = at;
  }
  return schedule;
});

const litCount = ref(0);
let replayStart = 0;
let replayTimer: ReturnType<typeof setInterval> | undefined;

/** 轮切换重置回放会话（值比较：轮询新引用不触发，真切换才重置） */
watch(
  () => props.pipeline?.trace_id ?? null,
  () => {
    replayStart = performance.now();
    litCount.value = 0;
  },
  { immediate: true },
);

onMounted(() => {
  replayTimer = setInterval(() => {
    const schedule = litSchedule.value;
    const elapsed = performance.now() - replayStart;
    let lit = litCount.value;
    while (lit < schedule.length && schedule[lit]! <= elapsed) lit += 1;
    if (lit !== litCount.value) {
      litCount.value = Math.min(lit, orderedSpans.value.length);
    }
  }, 200);
});

onUnmounted(() => {
  if (replayTimer !== undefined) clearInterval(replayTimer);
});

/** 已点亮 span 子集（拓扑序前缀）：矩阵/统计/任务流水/执行推断统一消费 */
const litSpans = computed<InsightApi_RoundSpan[]>(() =>
  orderedSpans.value.slice(0, Math.min(litCount.value, orderedSpans.value.length)),
);

// --- 统计条 ---
const statParallel = computed(
  () =>
    new Set(
      litSpans.value
        .filter((s) => s.interface === 'assess_intent' && s.target_id)
        .map((s) => s.target_id),
    ).size,
);
const statTasks = computed(() => litSpans.value.length);
const statFailed = computed(() => litSpans.value.filter((s) => !s.ok).length);

// --- 矩阵格状态 ---
function lastOf(iface: string, tid?: string): InsightApi_RoundSpan | undefined {
  const list = litSpans.value.filter(
    (s) =>
      s.interface === iface && (tid === undefined || s.target_id === tid),
  );
  return list.at(-1);
}

/** 链路级/逐目标列（多 span 聚合）：任一失败=hold，全 ok=done，有缺失=run；
 *  传 tid 逐目标聚合（Ⅱ 海防研判智能体=意图+威胁双算子同目标） */
function chainState(ifaces: string[], tid?: string): CellState {
  const found = ifaces
    .map((i) => lastOf(i, tid))
    .filter((s) => s !== undefined) as InsightApi_RoundSpan[];
  if (found.length === 0) return 'run';
  if (found.some((s) => !s.ok)) return 'hold';
  return found.length === ifaces.length ? 'done' : 'run';
}

interface MatrixRow {
  cells: CellState[];
  color: string;
  name: string;
  uuid: string;
}

const matrixRows = computed<MatrixRow[]>(() => {
  // Ⅰ 主控智能体：主控调度 + 航迹窗口（链路级整列同态）——先变绿语义
  const perceiveCell = chainState(['supervisor_dispatch', 'tracks_window']);
  // Ⅲ 态势分析智能体：态势算子 → AI 文案 → 推送指控（链路级）
  const synthCell = chainState([
    'assess_situation',
    'maritime_analyze',
    'maritime_agent',
    'c2_push_situation',
  ]);
  return props.targets.map((t) => ({
    cells: [
      perceiveCell,
      // Ⅱ 海防研判智能体：意图 + 威胁双算子逐目标聚合
      chainState(['assess_intent', 'evaluate_threat'], t.uuid),
      synthCell,
      // Ⅳ~Ⅵ 按需阶段（方案/执行/复盘为独立链路），本轮研判恒灰
      'idle',
      'idle',
      'idle',
    ],
    color: props.colorMap?.get(t.uuid) ?? '#7C93B0',
    name: t.uuid,
    uuid: t.uuid,
  }));
});

const STATE_META: Record<CellState, { cls: string; title: string }> = {
  done: { cls: 'is-done', title: '完成' },
  hold: { cls: 'is-hold', title: '失败（需人工关注）' },
  run: { cls: 'is-run', title: '待研判' },
  idle: { cls: 'is-idle', title: '按需阶段 · 本轮未触发' },
};

// --- 播报流（倒序=最新在前） ---
const broadcastRows = computed(() =>
  [...(props.broadcasts ?? [])].reverse().map((b) => ({
    ok: b.ok,
    text: b.output_summary || '（无研判结论）',
    time: (b.ts ?? '').slice(11, 19) || '--:--:--',
  })),
);

// --- 任务流水（垂直列，原型 .tk 行） ---
type TaskBadge = 'demand' | 'done' | 'fail' | 'run';
interface TaskRow {
  badge: TaskBadge;
  key: string;
  meta: string;
  name: string;
}

/** 轮完成判定：按 c2_push_situation 存在性不按 ok（失败也算跑过，诚实呈现） */
const roundDone = computed(() =>
  litSpans.value.some((s) => s.interface === 'c2_push_situation'),
);

/** 当前执行环节：轮未完成时拓扑中第一个未点亮的 span（回放落后即执行中） */
const currentIface = computed<string | null>(() => {
  if (roundDone.value || litSpans.value.length === 0) return null;
  const seen = new Set(litSpans.value.map((s) => s.interface ?? ''));
  return ROUND_SEQUENCE.find((i) => !seen.has(i)) ?? null;
});

/** running 行 meta：意图/威胁并行阶段显示进度 k/N，其余链路级 */
const runningMeta = computed(() => {
  const iface = currentIface.value;
  if (!iface) return '';
  if (iface === 'assess_intent' || iface === 'evaluate_threat') {
    const k = litSpans.value.filter((s) => s.interface === iface).length;
    const n = props.targets.length || k;
    return `${k}/${n}`;
  }
  return '—';
});

function rowName(iface: string | null | undefined, tid?: string | null): string {
  const label = OPERATOR_LABELS[iface ?? ''] ?? iface ?? '未知环节';
  return tid ? `${label} ${tid}` : label;
}

/** 完成行 meta：耗时秒（原型格式）+ output_summary 前 10 字 */
function fmtMeta(
  durationMs: number | null | undefined,
  summary: string | null | undefined,
): string {
  const dur =
    typeof durationMs === 'number' ? `${(durationMs / 1000).toFixed(1)}s` : '--';
  const brief = (summary ?? '').trim().slice(0, 10);
  return brief ? `${dur} · ${brief}` : dur;
}

const taskRows = computed<TaskRow[]>(() => {
  const rows: TaskRow[] = litSpans.value.map((s, idx) => ({
    badge: s.ok ? 'done' : 'fail',
    key: `${s.interface ?? 'x'}-${s.target_id ?? 'chain'}-${idx}`,
    meta: fmtMeta(s.duration_ms, s.output_summary),
    name: rowName(s.interface, s.target_id),
  }));
  if (currentIface.value) {
    rows.push({
      badge: 'run',
      key: `running-${currentIface.value}`,
      meta: runningMeta.value,
      name: rowName(currentIface.value),
    });
  }
  for (const [i, d] of (props.demandTasks ?? []).entries()) {
    rows.push({
      badge: 'demand',
      key: `demand-${d.interface ?? i}`,
      meta:
        typeof d.duration_ms === 'number'
          ? `${(d.duration_ms / 1000).toFixed(1)}s`
          : '--',
      name: rowName(d.interface),
    });
  }
  return rows;
});

const BADGE_META: Record<TaskBadge, { cls: string; text: string }> = {
  done: { cls: 'bdg-done', text: '完成' },
  run: { cls: 'bdg-run', text: '执行中' },
  fail: { cls: 'bdg-fail', text: '失败' },
  demand: { cls: 'bdg-demand', text: '按需' },
};

function fmtTs(ts: null | string): string {
  return (ts ?? '').slice(11, 19);
}

const roundTime = computed(() => fmtTs(props.pipeline?.round_ts ?? null));
</script>

<template>
  <div class="sup">
    <div v-if="!hasRound" class="state-note">等待研判数据</div>

    <template v-else>
      <!-- 统计条 -->
      <div class="statsbar">
        <span class="stat">
          并行 <b class="num">{{ statParallel }}</b> 目标
        </span>
        <span class="stat">
          任务 <b class="num">{{ statTasks }}</b> 环节
        </span>
        <span
          class="stat stat--fail"
          :class="{ 'is-zero': statFailed === 0 }"
          :title="statFailed === 0 ? '本轮无失败环节' : '本轮失败环节，需人工关注'"
        >
          失败 <b class="num">{{ statFailed }}</b>
        </span>
        <span v-if="roundTime" class="stat__ts num">研判 {{ roundTime }}</span>
      </div>

      <!-- 目标×阶段矩阵（列头两行：罗马数字+智能体名，悬浮 title 全名防列宽截断） -->
      <div class="matrix">
        <div class="mx-head">
          <span class="mx-h mx-h--name">目标</span>
          <span
            v-for="c in STAGE_COLS"
            :key="c.key"
            class="mx-h"
            :title="`${c.num} ${c.label}`"
          >
            <i class="n">{{ c.num }}</i>{{ c.label }}
          </span>
        </div>
        <div class="mx-rows">
          <div
            v-for="row in matrixRows"
            :key="row.uuid"
            class="mx-row"
            :title="row.name"
            @click="emit('select', row.uuid)"
          >
            <span class="mx-name num">
              <i :style="{ background: row.color }"></i>{{ row.uuid }}
            </span>
            <span
              v-for="(cell, i) in row.cells"
              :key="i"
              class="mx-cell"
              :class="STATE_META[cell]!.cls"
              :title="`${STAGE_COLS[i]!.num}${STAGE_COLS[i]!.label} · ${STATE_META[cell]!.title}`"
            >
              <i class="d"></i>
            </span>
          </div>
          <p v-if="matrixRows.length === 0" class="mx-empty">窗口无目标</p>
        </div>
      </div>

      <!-- 研判播报流（限高滚动） -->
      <div class="bcast">
        <h5 class="sec-title">研判播报</h5>
        <div class="bcast__list">
          <p
            v-for="(b, i) in broadcastRows"
            :key="i"
            class="bcast__item"
            :class="{ 'is-bad': !b.ok }"
          >
            <span class="num">[{{ b.time }}]</span>{{ b.text }}
          </p>
          <p v-if="broadcastRows.length === 0" class="mx-empty">
            暂无研判记录
          </p>
        </div>
      </div>

      <!-- 任务流水（垂直列，原型 .tk 行） -->
      <div class="tasks">
        <h5 class="sec-title">任务流水</h5>
        <div class="tasks__list">
          <div
            v-for="t in taskRows"
            :key="t.key"
            class="tk"
            :class="`is-${t.badge}`"
            :title="`${t.name} · ${t.meta}`"
          >
            <span class="ic"></span>
            <span class="nm">{{ t.name }}</span>
            <span class="bdg" :class="BADGE_META[t.badge]!.cls">
              {{ BADGE_META[t.badge]!.text }}
            </span>
            <span class="meta num">{{ t.meta }}</span>
          </div>
          <p v-if="taskRows.length === 0" class="mx-empty">暂无任务</p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sup {
  display: flex;
  flex-direction: column;
  gap: 5px;
  height: 100%;
  min-height: 0;
}

.state-note {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
}

/* 统计条 */
.statsbar {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
}

.stat {
  padding: 1px 7px;
  font-size: 10px;
  color: var(--txt-dim);
  background: rgba(0, 229, 255, 0.06);
  border: 1px solid rgba(0, 229, 255, 0.22);
  border-radius: 2px;
}

.stat b {
  font-size: 12px;
  color: var(--cyan);
}

.stat--fail {
  background: rgba(255, 71, 87, 0.1);
  border-color: rgba(255, 71, 87, 0.5);
}

.stat--fail b {
  color: var(--red);
}

.stat--fail.is-zero {
  background: rgba(0, 229, 255, 0.06);
  border-color: rgba(0, 229, 255, 0.22);
}

.stat--fail.is-zero b {
  color: var(--txt-dim);
}

.stat__ts {
  margin-left: auto;
  font-size: 10px;
  color: var(--txt-faint);
}

/* 矩阵 */
.matrix {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  gap: 3px;
  max-height: 138px;
  min-height: 0;
}

/* 原型形态：名称列固定 86px，六阶段格均分铺满整行 */
.mx-head,
.mx-row {
  display: grid;
  grid-template-columns: 86px repeat(6, 1fr);
  gap: 3px;
  align-items: center;
}

.mx-h {
  overflow: hidden;
  font-size: 8.5px;
  line-height: 1.25;
  color: var(--txt-dim);
  text-align: center;
  white-space: nowrap;
  text-overflow: ellipsis;
}

/* 列头两行：罗马数字（块级）+ 智能体名 */
.mx-h .n {
  display: block;
  font-size: 10px;
  font-style: normal;
  color: var(--cyan);
}

.mx-h--name {
  text-align: left;
}

.mx-rows {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-height: 0;
  overflow: auto;
}

.mx-row {
  flex-shrink: 0;
  cursor: pointer;
}

.mx-row:hover .mx-name {
  color: var(--cyan);
}

.mx-name {
  display: flex;
  gap: 4px;
  align-items: center;
  overflow: hidden;
  font-size: 9.5px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mx-name i {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

/* 格态复刻原型 .cell：17px 高 + 内嵌圆点三态 + 边框态色 + 状态渐变过渡 */
.mx-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 16px;
  border: 1px solid rgba(122, 147, 176, 0.16);
  border-radius: 2px;
  transition:
    border-color 0.5s,
    background 0.5s;
}

.mx-cell .d {
  width: 6px;
  height: 6px;
  background: #39507a;
  border-radius: 50%;
  transition:
    background 0.5s,
    box-shadow 0.5s;
}

.mx-cell.is-done {
  border-color: rgba(46, 204, 113, 0.3);
}

.mx-cell.is-done .d {
  background: var(--green);
  box-shadow: 0 0 5px var(--green);
}

.mx-cell.is-run {
  border-color: rgba(0, 229, 255, 0.35);
}

.mx-cell.is-run .d {
  background: var(--cyan);
  box-shadow: 0 0 6px var(--cyan);
  animation: sup-breathe 1.4s ease-in-out infinite;
}

.mx-cell.is-hold {
  border-color: rgba(255, 159, 67, 0.45);
}

.mx-cell.is-hold .d {
  background: var(--orange);
  box-shadow: 0 0 6px var(--orange);
  animation: sup-breathe 1.1s ease-in-out infinite;
}

/* idle：按需阶段本轮未触发——灰点静默（不参与回放点亮，不误读为失败） */
.mx-cell.is-idle {
  border-color: rgba(122, 147, 176, 0.1);
}

.mx-cell.is-idle .d {
  background: #2a3a55;
}

@keyframes sup-breathe {
  50% {
    opacity: 0.4;
  }
}

.mx-empty {
  padding: 8px 0;
  font-size: 10px;
  letter-spacing: 2px;
  color: var(--txt-faint);
  text-align: center;
}

/* 播报流（限高，不挤压任务区） */
.bcast {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  gap: 2px;
}

.sec-title {
  margin: 0;
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 2px;
  color: rgba(0, 229, 255, 0.65);
}

.bcast__list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 34px;
  overflow: auto;
}

.bcast__item {
  margin: 0;
  padding: 1px 5px;
  overflow: hidden;
  font-size: 9.5px;
  line-height: 1.5;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
  background: rgba(0, 229, 255, 0.04);
  border-left: 2px solid var(--cyan-dim);
}

.bcast__item span {
  margin-right: 4px;
  color: var(--cyan);
}

.bcast__item.is-bad {
  color: #ff8a94;
  background: rgba(255, 71, 87, 0.08);
  border-left-color: var(--red);
}

/* 任务流水：垂直列，原型 .tk 行 */
.tasks {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 2px;
  min-height: 0;
}

.tasks__list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-height: 0;
  overflow: auto;
}

.tk {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
  padding: 2px 9px;
  background: var(--bg3);
  border-left: 2px solid var(--txt-faint);
  border-radius: 0 2px 2px 0;
  animation: sup-slidein 0.35s;
}

.tk.is-run {
  background: linear-gradient(90deg, rgba(0, 229, 255, 0.09), var(--bg3));
  border-left-color: var(--cyan);
}

.tk.is-done {
  border-left-color: var(--green);
}

.tk.is-fail {
  border-left-color: var(--red);
}

.tk.is-demand {
  border-left-color: var(--purple);
}

/* 圆环图标：running 虚线 spin / done 绿 / fail 红 / demand 紫 */
.tk .ic {
  position: relative;
  width: 12px;
  height: 12px;
  flex: none;
  color: var(--txt-faint);
}

.tk .ic::after {
  position: absolute;
  inset: 1.5px;
  content: '';
  border: 1.5px solid currentColor;
  border-radius: 50%;
}

.tk.is-run .ic {
  color: var(--cyan);
}

.tk.is-run .ic::after {
  border-style: dashed;
  animation: sup-spin 1.2s linear infinite;
}

.tk.is-done .ic {
  color: var(--green);
}

.tk.is-fail .ic {
  color: var(--red);
}

.tk.is-demand .ic {
  color: var(--purple);
}

@keyframes sup-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes sup-slidein {
  from {
    opacity: 0;
    transform: translateX(-14px);
  }
}

.tk .nm {
  overflow: hidden;
  font-size: 10px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tk .bdg {
  flex: none;
  padding: 0 5px;
  font-size: 8.5px;
  white-space: nowrap;
  border-radius: 2px;
}

.bdg-run {
  color: var(--cyan);
  border: 1px solid rgba(0, 229, 255, 0.4);
}

.bdg-done {
  color: var(--green);
  border: 1px solid rgba(46, 204, 113, 0.4);
}

.bdg-fail {
  color: var(--red);
  border: 1px solid rgba(255, 71, 87, 0.4);
}

.bdg-demand {
  color: var(--purple);
  border: 1px solid rgba(165, 91, 234, 0.4);
}

.tk .meta {
  margin-left: auto;
  overflow: hidden;
  font-size: 8.5px;
  color: var(--txt-faint);
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
