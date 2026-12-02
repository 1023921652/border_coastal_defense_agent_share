<script lang="ts" setup>
import type { StageTrio, TraceLocate } from '../composables/useInsightFeed';

import { computed } from 'vue';

import { OPERATOR_LABELS } from '../constants/insight';

/**
 * V3 W1 主控调度智能体（对齐 HTML 原型，数据源=研判轮 trace 全 span 聚合）：
 * 统计条 + 目标×六阶段矩阵（六阶段叙事口径，Ⅳ~Ⅵ 按需阶段恒灰；前Ⅲ列
 * 状态 ← useInsightFeed.stageStatesByTid 单一真相源，与目标队列研判进度
 * 条同源同步）+ 智能体任务层级树（主控调度智能体 → 海防研判graph/态势
 * 分析智能体 → 子任务行，缩进表达层级；按需任务行（同 interface 多次
 * 执行聚合一显「执行 N 次 · 末次耗时」）追加在树后）。
 *
 * 实时渲染：span 仅在环节完成时落库，数据到达即点亮（flush 0.2s 去抖 +
 * 缓存 1s + 轮询 1s 固有延迟）——严格按每个任务的完成时间渲染，无回放节奏
 * 工程化。轮首锚点=supervisor_activation_start（backend repository 两段式，
 * LLM 调用前落库），请求期即切新轮：点亮时序=激活开工（Ⅰ 青脉冲 LLM
 * 请求中，Ⅱ Ⅲ 门控 idle 恒灰）→ Ⅰ 变绿（dispatch）→ Ⅱ 脉冲→绿
 * （意图+威胁）→ Ⅲ 脉冲→绿（推卡）；同批多列状态变化由列级 --sd
 * transition-delay 按叙事序错峰显现（兜底缓存/轮询同帧合并）。父状态聚合
 * 铁律：任一子项失败即失败、全部子孙完成才完成——根行由收尾 span
 * （supervisor_activation，finally 最晚落库）天然兜底。子任务耗时=span
 * 真实 duration，组行=区间覆盖（并行不重复计费）；进行中环节按窗口目标
 * 补 run 占位行。
 *
 * 滚动语义：面板内部无滚动/截断约束——统计条+矩阵+任务流水自然堆叠，
 * 超高由壳层 HudShellPanel `.p-body` 整面板滚动（组件级滚动条）。
 */
defineOptions({ name: 'SupervisorPanel' });

const props = defineProps<{
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 按需任务（coa_agent / report_agent 散 span） */
  demandTasks?: InsightApi_DemandTask[];
  /** 最新研判轮全景（null=无研判数据） */
  pipeline: InsightApi_PipelineRound | null;
  /** 逐目标研判三段状态（useInsightFeed 单一真相源，与目标队列进度条
   *  同源——矩阵前Ⅲ列直接消费，判据含 run 态门控） */
  stageStatesByTid?: Map<string, StageTrio>;
  /** 航迹窗口目标（行身份基座；友方滤除——W1 调度视角仅研判目标） */
  targets: InsightApi_WindowTarget[];
}>();

const emit = defineEmits<{
  /** 「查看」→ 链路追踪定位（叶行带轮锚 traceId+iface；按需行 iface+ts） */
  inspect: [loc: TraceLocate];
  select: [tid: string];
}>();

/** 仅本文件需要的最小类型引用（避免循环依赖，类型直取 api 层） */
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_PipelineRound = import('#/api').InsightApi.PipelineRound;
type InsightApi_RoundSpan = import('#/api').InsightApi.RoundSpan;
type InsightApi_DemandTask = import('#/api').InsightApi.DemandTask;

/** 矩阵列（两行列头：罗马数字+智能体名；六阶段叙事口径，与 L1 管线树一致。
 *  Ⅳ~Ⅵ 为按需阶段（独立链路），研判轮内恒 idle 灰态 */
const STAGE_COLS = [
  { num: 'Ⅰ', label: '主控智能体', key: 'perceive' },
  { num: 'Ⅱ', label: '海防研判graph', key: 'assess' },
  { num: 'Ⅲ', label: '态势分析智能体', key: 'synth' },
  { num: 'Ⅳ', label: '方案生成智能体', key: 'plan' },
  { num: 'Ⅴ', label: '任务监控智能体', key: 'monitor' },
  { num: 'Ⅵ', label: '任务复盘智能体', key: 'review' },
] as const;
type CellState = 'done' | 'hold' | 'idle' | 'run';

/** 一轮研判 span 产生顺序的固定拓扑（「执行中」推断依据；激活开工叙事
 *  span 在 LLM 调用前落库，拓扑序首位） */
const ROUND_SEQUENCE = [
  'supervisor_activation_start',
  'supervisor_dispatch',
  'tracks_window',
  'scenario_context',
  'assess_intent',
  'evaluate_threat',
  'activate_situation_agent',
  'assess_situation',
  'maritime_analyze',
  'situation_agent',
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

/** 研判目标（滤友方）：W1 是主控调度视角——友方不参与研判链，
 *  矩阵行与进行中占位行均不展示（与 backend 研判入口过滤同语义） */
const researchTargets = computed(() =>
  props.targets.filter((t) => t.iff !== 'friendly'),
);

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

// --- 实时渲染（严格按任务完成时间） ---
// span 仅在环节完成时落库（flush 0.2s 去抖 + 缓存 1s + 轮询 1s 到达即
// 渲染），数据到达即点亮、无回放节奏工程化；轮首锚点=
// supervisor_activation_start（backend repository 两段式，请求期即切
// 新轮），后续 span 逐个出现。

/** 轮完成判定：收尾 span 存在（supervisor_activation=定时链路 finally
 *  最晚落库；maritime_round=旧数据/直调轮回退）——比旧判据 c2_push
 *  存在性更严：c2_push 早于 activation 落库，用它会让父行提前完成，
 *  违反「父完成=全部子孙完成」聚合铁律 */
const roundDone = computed(() =>
  orderedSpans.value.some(
    (s) => s.interface === 'supervisor_activation' || s.interface === 'maritime_round',
  ),
);

// --- 统计条 ---
const statParallel = computed(
  () =>
    new Set(
      orderedSpans.value
        .filter((s) => s.interface === 'assess_intent' && s.target_id)
        .map((s) => s.target_id),
    ).size,
);
const statTasks = computed(() => orderedSpans.value.length);
const statFailed = computed(() => orderedSpans.value.filter((s) => !s.ok).length);

interface MatrixRow {
  cells: CellState[];
  color: string;
  name: string;
  uuid: string;
}

const matrixRows = computed<MatrixRow[]>(() =>
  researchTargets.value.map((t) => {
    // 前Ⅲ列 ← useInsightFeed.stageStatesByTid 单一真相源（与目标队列进度条
    // 同源同步，判据含 run 态门控/空窗轮三分支/链态聚合，详见该处 docstring）；
    // Ⅳ~Ⅵ 按需阶段（方案/执行/复盘为独立链路），本轮研判恒灰
    const st = props.stageStatesByTid?.get(t.uuid);
    return {
      cells: [
        st?.s1 ?? 'idle',
        st?.s2 ?? 'idle',
        st?.s3 ?? 'idle',
        'idle',
        'idle',
        'idle',
      ],
      color: props.colorMap?.get(t.uuid) ?? '#7C93B0',
      name: t.uuid,
      uuid: t.uuid,
    };
  }),
);

const STATE_META: Record<CellState, { cls: string; title: string }> = {
  done: { cls: 'is-done', title: '完成' },
  hold: { cls: 'is-hold', title: '失败（需人工关注）' },
  run: { cls: 'is-run', title: '待研判' },
  idle: { cls: 'is-idle', title: '按需阶段 · 本轮未触发' },
};

// --- 任务流水（智能体任务层级树：主控调度 → 海防研判/态势分析 → 子任务） ---
type TaskBadge = 'demand' | 'done' | 'fail' | 'run';
interface TaskRow {
  badge: TaskBadge;
  children?: TaskRow[];
  key: string;
  /** 链路追踪定位（有 span 的叶行/按需行才有——run 占位/聚合组行无） */
  locate?: TraceLocate;
  meta: string;
  name: string;
}

/** 子任务短名（OPERATOR_LABELS 同源，逐目标行显示「{tid}意图研判」格式） */
const NAME_WINDOW = OPERATOR_LABELS.tracks_window ?? '航迹窗口获取';
const NAME_INTENT = OPERATOR_LABELS.assess_intent ?? '意图研判';
const NAME_THREAT = OPERATOR_LABELS.evaluate_threat ?? '威胁评估';
const NAME_ANALYSIS = '多目标态势分析';
const NAME_PUSH = OPERATOR_LABELS.c2_push_situation ?? '综合态势推送';

/** 态势分析进行中的拓扑位（含清单外过渡 span，只用于 run 占位推断） */
const ANALYSIS_PHASE_IFACES = new Set([
  'assess_situation',
  'activate_situation_agent',
  'maritime_analyze',
  'situation_agent',
]);

/** 当前执行环节：轮未完成时拓扑中第一个未到达的 span */
const currentIface = computed<string | null>(() => {
  if (roundDone.value || orderedSpans.value.length === 0) return null;
  const seen = new Set(orderedSpans.value.map((s) => s.interface ?? ''));
  return ROUND_SEQUENCE.find((i) => !seen.has(i)) ?? null;
});

/**
 * 区间耗时（wall-clock 覆盖）：max(完成 ts) - min(开始 ts)。span ts=完成
 * 时刻、duration 可反推开始——并行算子（意图×N 同跑）不重复计费；ts /
 * duration 非法跳过该项，全部无效返 null（显示 '--'）。
 */
function wallMs(list: InsightApi_RoundSpan[]): null | number {
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (const s of list) {
    const end = Date.parse(s.ts ?? '');
    if (Number.isNaN(end)) continue;
    const start = end - (s.duration_ms ?? 0);
    if (start < minStart) minStart = start;
    if (end > maxEnd) maxEnd = end;
  }
  return maxEnd > minStart ? maxEnd - minStart : null;
}

function fmtDur(ms: null | number): string {
  return ms === null ? '--' : `${(ms / 1000).toFixed(1)}s`;
}

function rowName(iface: null | string | undefined): string {
  return OPERATOR_LABELS[iface ?? ''] ?? iface ?? '未知环节';
}

/** 父状态聚合铁律：任一子项失败即失败、全部完成才完成、其余执行中 */
function aggBadge(badges: TaskBadge[]): TaskBadge {
  if (badges.some((b) => b === 'fail')) return 'fail';
  return badges.length > 0 && badges.every((b) => b === 'done') ? 'done' : 'run';
}

/** span 叶行：落库即终态（ok=完成 / 失败），meta=真实耗时；locate=轮锚+
 *  interface(+target)——TraceOverlay 内单 trace 唯一定位对应 span */
function spanRow(
  key: string,
  name: string,
  s: InsightApi_RoundSpan,
): TaskRow {
  return {
    badge: s.ok ? 'done' : 'fail',
    key,
    locate: {
      iface: s.interface ?? undefined,
      targetId: s.target_id ?? undefined,
      traceId: props.pipeline?.trace_id ?? undefined,
    },
    meta: fmtDur(s.duration_ms ?? null),
    name,
  };
}

/** run 占位行：轮进行中、任务已开始但 span 未落库 */
function runRow(key: string, name: string): TaskRow {
  return { badge: 'run', key, meta: '--', name };
}

/** 多 span 聚合叶行（多目标态势分析=装配算子+AI 文案）：任一失败=失败、
 * 全部到位=完成（meta=区间耗时）、部分到位=执行中 */
function mergedRow(
  key: string,
  name: string,
  list: InsightApi_RoundSpan[],
  running: boolean,
): TaskRow | null {
  if (list.length === 0 && !running) return null; // wait：未开始不渲染
  if (list.length === 0) return runRow(key, name);
  if (list.some((s) => !s.ok)) {
    const fails = list.filter((s) => !s.ok).length;
    return { badge: 'fail', key, meta: `${fails}/${list.length} 失败`, name };
  }
  if (running) return runRow(key, name);
  const w = wallMs(list);
  return {
    badge: 'done',
    key,
    meta: w === null ? fmtDur(list.at(-1)!.duration_ms ?? null) : fmtDur(w),
    name,
  };
}

/** 组行（海防研判graph / 态势分析智能体）：子行非空才建；完成=区间耗时，
 * 进行中=「子任务 x/y」 */
function groupRow(
  key: string,
  name: string,
  children: TaskRow[],
  spans: InsightApi_RoundSpan[],
): TaskRow | null {
  const visible = children.filter((c) => c !== null);
  if (visible.length === 0) return null;
  const badge = aggBadge(visible.map((c) => c.badge));
  const meta =
    badge === 'done'
      ? (fmtDur(wallMs(spans)))
      : `子任务 ${visible.filter((c) => c.badge === 'done').length}/${visible.length}`;
  return { badge, children: visible, key, meta, name };
}

/** 逐目标子任务行（意图/威胁）：已落 span 按到达序成行；轮进行中该阶段
 * 执行时按窗口目标（本轮预期集合）为尚无 span 的目标补 run 占位 */
function targetRows(
  iface: string,
  label: string,
): TaskRow[] {
  const list = orderedSpans.value.filter((s) => s.interface === iface);
  const rows = list.map((s, i) =>
    spanRow(`${iface}-${s.target_id ?? i}`, `${s.target_id ?? ''}${label}`, s),
  );
  const running = !roundDone.value && currentIface.value === iface;
  if (running) {
    const seen = new Set(list.map((s) => s.target_id ?? ''));
    for (const t of researchTargets.value) {
      if (!seen.has(t.uuid)) {
        rows.push(runRow(`${iface}-ph-${t.uuid}`, `${t.uuid}${label}`));
      }
    }
  }
  return rows;
}

/**
 * 三级任务树（实时：span 到达即渲染，叶行落库即终态）：
 * 主控调度智能体（根，耗时=activation 全程真实值）
 *   ├ 海防研判graph：航迹窗口获取 + 逐目标意图/威胁行
 *   └ 态势分析智能体：多目标态势分析（算子+AI 文案聚合）+ 综合态势推送
 * 根状态聚合含收尾 span（activation/round 兜底，finally 最晚落库）——
 * 「父完成=全部子孙完成」铁律由它天然保证。
 */
const taskTree = computed<TaskRow[]>(() => {
  if (!hasRound.value) return [];
  const all = orderedSpans.value;
  const byIface = (iface: string) => all.filter((s) => s.interface === iface);

  // 海防研判graph
  const windowSpans = byIface('tracks_window');
  const intentSpans = byIface('assess_intent');
  const threatSpans = byIface('evaluate_threat');
  const windowRow =
    windowSpans.length > 0
      ? spanRow('window', NAME_WINDOW, windowSpans.at(-1)!)
      : currentIface.value === 'tracks_window'
        ? runRow('window', NAME_WINDOW)
        : null;
  const maritimeChildren = [
    windowRow,
    ...targetRows('assess_intent', NAME_INTENT),
    ...targetRows('evaluate_threat', NAME_THREAT),
  ].filter((r): r is TaskRow => r !== null);
  const maritimeRow = groupRow(
    'maritime',
    '海防研判graph',
    maritimeChildren,
    [...windowSpans, ...intentSpans, ...threatSpans],
  );

  // 态势分析智能体
  const analysisSpans = [...byIface('assess_situation'), ...byIface('situation_agent')];
  const pushSpans = byIface('c2_push_situation');
  const analysisRunning =
    !roundDone.value &&
    currentIface.value !== null &&
    ANALYSIS_PHASE_IFACES.has(currentIface.value);
  const analysisRow = mergedRow(
    'analysis',
    NAME_ANALYSIS,
    analysisSpans,
    analysisRunning,
  );
  const pushRow =
    pushSpans.length > 0
      ? spanRow('push', NAME_PUSH, pushSpans.at(-1)!)
      : currentIface.value === 'c2_push_situation'
        ? runRow('push', NAME_PUSH)
        : null;
  const situationChildren = [analysisRow, pushRow].filter(
    (r): r is TaskRow => r !== null,
  );
  const situationRow = groupRow(
    'situation',
    '态势分析智能体',
    situationChildren,
    [...analysisSpans, ...pushSpans],
  );

  // 根：主控调度智能体——直属收尾 span（activation 优先，旧轮回退
  // maritime_round）参与状态聚合；耗时=收尾 span 真实全程，缺席（进行中）
  // 回退当前覆盖区间
  const rootLeaf =
    all.find((s) => s.interface === 'supervisor_activation') ??
    all.find((s) => s.interface === 'maritime_round');
  const childBadges = [maritimeRow, situationRow]
    .filter((r): r is TaskRow => r !== null)
    .map((r) => r.badge);
  const rootBadge = aggBadge([
    ...childBadges,
    rootLeaf ? (rootLeaf.ok ? 'done' : 'fail') : 'run',
  ]);
  const rootMeta = rootLeaf
    ? fmtDur(rootLeaf.duration_ms ?? null)
    : (fmtDur(wallMs(all)));
  return [
    {
      badge: rootBadge,
      children: [maritimeRow, situationRow].filter(
        (r): r is TaskRow => r !== null,
      ),
      key: 'supervisor',
      meta: rootMeta,
      name: '主控调度智能体',
    },
  ];
});

/** 按需任务行（方案/简报独立链路）：按 interface 聚合——同类型多次执行
 *  （自动推方案/生成方案按钮/对话 route_to_coa 三入口）合并一行显
 *  「执行 N 次 · 末次 耗时」，消除逐条平铺的重复行观感；单条保持耗时
 *  形态不变。条目最新在前（backend id 倒序），分组保持首次出现序；
 *  执行次数以最近 6 条窗口内计数（backend arecent_summaries limit=6，
 *  超出不累计） */
const demandRows = computed(() => {
  const groups = new Map<string, InsightApi_DemandTask[]>();
  for (const d of props.demandTasks ?? []) {
    const k = d.interface ?? '';
    const list = groups.get(k);
    if (list) list.push(d);
    else groups.set(k, [d]);
  }
  return [...groups.entries()].map(([iface, list]) => {
    const last = list.at(0); // 最新在前——末次耗时取组内首条
    const lastDur =
      typeof last?.duration_ms === 'number' ? fmtDur(last.duration_ms) : null;
    const meta =
      list.length > 1
        ? `执行 ${list.length} 次${lastDur ? ` · 末次 ${lastDur}` : ''}`
        : (lastDur ?? '--');
    return {
      badge: 'demand' as const,
      key: `demand-${iface}`,
      locate: last
        ? { iface: iface || undefined, ts: last.ts ?? undefined }
        : undefined,
      meta,
      name: rowName(iface || null),
    };
  });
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
              :style="{ '--sd': `${i * 0.45}s` }"
              :title="`${STAGE_COLS[i]!.num}${STAGE_COLS[i]!.label} · ${STATE_META[cell]!.title}`"
            >
              <i class="d"></i>
            </span>
          </div>
          <p v-if="matrixRows.length === 0" class="mx-empty">窗口无目标</p>
        </div>
      </div>

      <!-- 任务流水（智能体任务层级树：根 → 智能体组 → 子任务，缩进表达层级） -->
      <div class="tasks">
        <h5 class="sec-title">任务流水</h5>
        <div class="tasks__list">
          <template v-for="root in taskTree" :key="root.key">
            <div
              class="tk tk--root"
              :class="`is-${root.badge}`"
              :title="`${root.name} · ${root.meta}`"
            >
              <span class="ic"></span>
              <span class="nm">{{ root.name }}</span>
              <span class="bdg" :class="BADGE_META[root.badge]!.cls">
                {{ BADGE_META[root.badge]!.text }}
              </span>
              <span class="meta num">{{ root.meta }}</span>
            </div>
            <template v-for="g in root.children" :key="g.key">
              <div
                class="tk tk--group"
                :class="`is-${g.badge}`"
                :title="`${g.name} · ${g.meta}`"
              >
                <span class="ic"></span>
                <span class="nm">{{ g.name }}</span>
                <span class="bdg" :class="BADGE_META[g.badge]!.cls">
                  {{ BADGE_META[g.badge]!.text }}
                </span>
                <span class="meta num">{{ g.meta }}</span>
              </div>
              <div
                v-for="c in g.children"
                :key="c.key"
                class="tk tk--child"
                :class="`is-${c.badge}`"
                :title="`${c.name} · ${c.meta}`"
              >
                <span class="nm">{{ c.name }}</span>
                <span class="bdg" :class="BADGE_META[c.badge]!.cls">
                  {{ BADGE_META[c.badge]!.text }}
                </span>
                <span class="meta num">{{ c.meta }}</span>
                <button
                  v-if="c.locate"
                  class="lk-view"
                  title="链路追踪查看 JSON"
                  type="button"
                  @click.stop="emit('inspect', c.locate)"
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
              </div>
            </template>
          </template>
          <div
            v-for="t in demandRows"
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
            <button
              v-if="t.locate"
              class="lk-view"
              title="链路追踪查看 JSON"
              type="button"
              @click.stop="emit('inspect', t.locate)"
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
          </div>
          <p
            v-if="taskTree.length === 0 && demandRows.length === 0"
            class="mx-empty"
          >
            暂无任务
          </p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
/* 整面板滚动：高度锁死解除——内容自然堆叠撑开，超高由壳层 .p-body
   （overflow:auto）出整面板滚动条；min-height 保证内容少时仍撑满面板 */
.sup {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-height: 100%;
}

/* flex:1 拉伸占满整区（height:100% 在内容撑开的 auto 高父级失效） */
.state-note {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 1;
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

/* 格态复刻原型 .cell：17px 高 + 内嵌圆点三态 + 边框态色 + 状态渐变过渡。
   --sd 列级错峰（0s/0.45s/0.9s…按叙事序）：同批多列状态变化（flush 去抖
   + 缓存 + 轮询把 Ⅰ done 与 Ⅱ done 折进同一渲染帧）按 Ⅰ→Ⅱ→Ⅲ 错峰显现；
   跨批变化本有真实间隔，delay 恒定 0.45s 档位对 1s 轮询节奏不可感知。
   错峰仅作用于点亮方向——熄灭方向（→ idle 轮复位）由 is-idle 目的态
   transition: none 零过渡瞬达（第二轮开始整行立即变灰） */
.mx-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 16px;
  border: 1px solid rgba(122, 147, 176, 0.16);
  border-radius: 2px;
  transition:
    border-color 0.5s var(--sd, 0s),
    background 0.5s var(--sd, 0s);
}

.mx-cell .d {
  width: 6px;
  height: 6px;
  background: #39507a;
  border-radius: 50%;
  transition:
    background 0.5s var(--sd, 0s),
    box-shadow 0.5s var(--sd, 0s);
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

/* idle：按需阶段本轮未触发——灰点静默（不参与回放点亮，不误读为失败）。
   transition: none = 轮复位瞬达：transition 取目的态规则，熄灭方向
   （done/hold/run → idle，第二轮锚定即整行复位）零过渡立即变灰，
   不被基础规则的 --sd 错峰延迟拖成逐列渐进式变暗；点亮方向
   （idle → run/done/hold）仍走基础 0.5s + 列级 --sd 错峰 */
.mx-cell.is-idle {
  border-color: rgba(122, 147, 176, 0.1);
  transition: none;
}

.mx-cell.is-idle .d {
  background: #2a3a55;
  transition: none;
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

.sec-title {
  margin: 0;
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 2px;
  color: rgba(0, 229, 255, 0.65);
}

/* 任务流水：垂直列，原型 .tk 行 */
.tasks {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  gap: 2px;
}

.tasks__list {
  display: flex;
  flex-direction: column;
  gap: 3px;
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

/* 层级缩进：根行（加重字重+分隔上边距，首行紧贴标题）→ 智能体组 → 子任务 */
.tk--root {
  margin-top: 4px;
  font-weight: 600;
}

.tasks__list > .tk--root:first-child {
  margin-top: 0;
}

.tk--root .nm {
  color: var(--txt);
}

.tk--group {
  margin-left: 12px;
}

.tk--child {
  margin-left: 24px;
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
