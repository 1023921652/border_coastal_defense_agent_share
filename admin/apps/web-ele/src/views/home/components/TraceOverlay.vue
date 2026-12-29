<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import type { InsightApi } from '#/api';

import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';

import {
  fetchInsightTraces,
  fetchSpanDetail,
  fetchSpanSearch,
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
 * 直连研判循环 → 算子 → 推卡 → 方案 → 简报，每轮链路（trace）的全部 span 流水。
 *
 * 数据三端点轻量轮询（5s）：traces 列表 + 选中链路 spans（span 数变化才
 * 重拉）；span 详情按需单查（payload_json 含 request/response/attributes
 * 原文）。左列为**两级嵌套管线树**（镜像现行直连研判链拓扑）：「主控咨询
 * 智能体」值班员对话轮居首——主控轮根 + 挂载工具及其内部透传链
 * （ToolTraceMiddleware 埋点 interface=工具名，算子/LLM/c2 span 经
 * contextvar 合一落同 trace）**竖向箭头流程图**渲染；根「研判轮次」为
 * 直连循环（trace maritime-direct-*：航迹窗口 → 想定拉取 → 综合态势算子
 * → 态势智能体 LLM → 推卡五步流程图——自上而下 ↓ 串联、只含实际执行
 * 步骤（未执行不渲染）、断流红；
 * 轮根/激活/收尾锚点 span 展示层隐藏）；旧定时激活链存量 trace
 * （supervisor_dispatch / assess_intent / evaluate_threat）归「主控调度
 * 智能体（旧链）」组树形渲染，span 驱动自然点亮；Ⅳ/Ⅵ 方案/复盘独立
 * 链路同为竖向流程图（Ⅴ 恒空闲隐藏）；未匹配的轮次/收尾/拉取类 span 入
 * 尾部「链路支撑」节点不丢失。节点带状态徽章
 * （父=全部子孙叶聚合：任一失败=fail、轮完成且无失败=done、有 span 轮
 * 未完=run、无 span=idle）与区间耗时（并行不重复计费）；叶行甘特条按
 * trace 时间轴绝对定位（并行算子左对齐同起点）。两级节点均可折叠，叶行/
 * 流程节点单行（序号圆+名称+×N+状态点+状态·耗时）点击右列看完整
 * request/response 全参数。Esc 关闭。
 *
 * 空闲节点隐藏（visibleTree）：无 span 的链路（badge=idle，含Ⅳ~Ⅵ 未
 * 触发链路与 consult 轮的研判叙事组）不渲染不占版面——有 span 即自动
 * 出现（数据驱动的结构稳定性，不靠占位）；filter 过滤下无匹配 span 的
 * 节点同样隐藏。
 *
 * consult 轮归组分流：工具内部透传 span（综合算子/态势智能体/研判算子/
 * route_to_coa 方案链）经 backend contextvar 落 consult trace——它们是
 * 咨询触发的子活动而非研判轮/方案链产物，树构建时改派 consult 直属叶
 * （流程图步骤按 interface 过滤命中骨架），研判叙事（研判轮次/旧链组）
 * 与Ⅳ~Ⅵ节点恒空闲。
 */
defineOptions({ name: 'TraceOverlay' });

const props = defineProps<{
  /** 大屏当前焦点目标（过滤器 focus 用） */
  focusTid?: null | string;
  /** 外部定位请求（四窗口「查看」按钮跳入：按 spanId/traceId+iface+ts
   *  解析目标链路与 span，自动选中+滚动+右列 JSON——对象引用判重消费） */
  locate?: null | TraceLocate;
}>();

const emit = defineEmits<{ close: [] }>();

const POLL_MS = 5000;

const traces = ref<InsightApi.TraceSummary[]>([]);
const selectedTraceId = ref('');
const spans = ref<InsightApi.TraceSpan[]>([]);
/** 最近一次定位的检索命中（backend /spans/search 直查 DB——目标轮被
 *  挤出 traces 列表窗口后唯一可靠路径）：traceCandidates 消费产候选、
 *  matchSpan 消费按 span id 精确定位；runLocate 开头清空防跨请求残留 */
const searchedSpans = ref<InsightApi.SpanSearchItem[]>([]);

/** 右列详情条目（流程 ×N 节点=该步骤全部 span 的逐次结果；叶行/定位=单条）。
 *  detail=null 该条详情拉取失败——行摘要兜底降级，不拖垮其他条 */
interface DetailItem {
  detail: InsightApi.SpanDetail | null;
  span: InsightApi.TraceSpan;
}
const detailItems = ref<DetailItem[]>([]);
/** 选中 span id 集合（组选=全部条 id；叶行高亮/流程节点 active 判定） */
const selectedSpanIds = ref<number[]>([]);
/** 详情代际：连点不同节点时旧请求在每个 await 后短路（后发先至丢弃） */
let detailGen = 0;
const loading = ref(false);

let timer: null | ReturnType<typeof setInterval> = null;
let abortController: AbortController | null = null;

// ---------- 数据拉取 ----------

async function refreshTraces(): Promise<void> {
  // 100 条（/traces 端点上限）：覆盖 W2/W3 历史条目（20 张卡）时间窗的
  // 手动浏览；定位主路径已由 /spans/search 直查承接，此处只兜启发式降级
  const resp = await fetchInsightTraces(100, abortController?.signal);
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
    selectedSpanIds.value = [];
    detailItems.value = [];
  }
  await refreshSpans(true);
}

/** 批量加载详情（allSettled：单条失败不拖垮其他条，失败条 detail=null
 *  占位降级）；过期代际丢弃防连点竞态 */
async function loadDetails(list: InsightApi.TraceSpan[]): Promise<void> {
  if (list.length === 0) return;
  const gen = ++detailGen;
  selectedSpanIds.value = list.map((s) => s.id);
  const rs = await Promise.allSettled(
    list.map((s) => fetchSpanDetail(s.id, abortController?.signal)),
  );
  if (gen !== detailGen) return;
  detailItems.value = list.map((s, i) => ({
    span: s,
    detail: rs[i]!.status === 'fulfilled' ? rs[i]!.value : null,
  }));
}

/** 叶行/外部定位单条路径（语义不变：一条 span 一份详情） */
async function loadDetail(span: InsightApi.TraceSpan): Promise<void> {
  await loadDetails([span]);
}

/** 流程节点点击：该步骤全部 span 批量拉详情（×N 逐次结果右列分段渲染） */
function loadStepDetail(step: FlowStep): void {
  void loadDetails(step.spans);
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

// ---------- 外部定位（W1/W2/W3/W7「查看」按钮跳入） ----------

const rootEl = ref<HTMLDivElement | null>(null);
/** 已消费的定位请求（对象引用判重——同条目重复点击不重跑；新对象=新意图） */
let lastLocate: null | TraceLocate = null;
/** 定位代际：连点不同条目时旧流程在每个 await 后短路（终态=最后一次点击） */
let locateGen = 0;
const locateMsg = ref('');
let locateMsgTimer: null | ReturnType<typeof setTimeout> = null;

onUnmounted(() => {
  if (locateMsgTimer) clearTimeout(locateMsgTimer);
  locateMsgTimer = null;
});

/** 定位失败轻提示（5s 自清——不阻塞手动浏览） */
function locateFail(msg: string): void {
  locateMsg.value = msg;
  if (locateMsgTimer) clearTimeout(locateMsgTimer);
  locateMsgTimer = setTimeout(() => {
    locateMsg.value = '';
  }, 5000);
}

/** 等 traces 首拍到达（打开瞬间 pollOnce 未返回/首拍失败等下一拍） */
function waitForTraces(timeoutMs = 10_000): Promise<void> {
  if (traces.value.length > 0) return Promise.resolve();
  return new Promise((resolve) => {
    const stop = watch(traces, (v) => {
      if (v.length > 0) {
        stop();
        clearTimeout(timer);
        resolve();
      }
    });
    const timer = setTimeout(() => {
      stop();
      resolve();
    }, timeoutMs);
  });
}

/** 候选接口归一：ifaces 优先级列表优先（历史条目跨代匹配），iface 单值
 *  兼容（W7 轮流水/traceId 轮锚路径） */
function ifaceListOf(v: TraceLocate): string[] {
  return v.ifaces ?? (v.iface ? [v.iface] : []);
}

/** 候选 trace 解析：spanId→详情反查 trace_id；traceId→直用；iface(s)→
 *  优先 /spans/search 跨链路直查（backend 按目标命中+ts 邻近排序，命中
 *  stash 进 searchedSpans 供 matchSpan 精确定位），失败/空降级列表内
 *  root_interface 精确匹配（方案/简报轮根稳定）优先，否则 started_at 与
 *  ts 邻近前 3（研判轮根 interface 无稳定值——历史条目只能邻近猜 +
 *  spans 硬校验 miss 顺延下一条） */
async function traceCandidates(v: TraceLocate): Promise<string[]> {
  if (v.spanId !== undefined) {
    // 已选详情恰为同一 span：免查直用（组选多详情无单值捷径，走查询）
    const sole =
      detailItems.value.length === 1 ? detailItems.value[0]!.detail : null;
    if (sole?.id === v.spanId && sole.trace_id) {
      return [sole.trace_id];
    }
    try {
      const d = await fetchSpanDetail(v.spanId, abortController?.signal);
      return d.trace_id ? [d.trace_id] : [];
    } catch {
      return [];
    }
  }
  if (v.traceId) return [v.traceId];
  const ifaceList = ifaceListOf(v);
  if (ifaceList.length === 0) return [];
  // 优先 backend 跨链路检索（interface+ts 直查 DB，不受本组件 traces 列表
  // 窗口限制——目标研判轮被 consult/coa 轮挤出 100 条窗口后，下方列表内
  // 启发式必然全落空）；失败/空结果降级启发式
  try {
    const resp = await fetchSpanSearch(
      {
        interfaces: ifaceList,
        targetId: v.targetId ?? undefined,
        ts: v.ts,
      },
      abortController?.signal,
    );
    const hits = (resp.items ?? []).filter((s) => s.trace_id);
    if (hits.length > 0) {
      searchedSpans.value = hits;
      return [...new Set(hits.map((s) => s.trace_id!))].slice(0, 3);
    }
  } catch {
    // 检索端点不可用/网络故障——降级列表内启发式
  }
  searchedSpans.value = [];
  const ts = v.ts ? Date.parse(v.ts) : Number.NaN;
  let pool = traces.value.filter((t) => t.trace_id);
  const exact = pool.filter((t) =>
    ifaceList.includes(t.root_interface ?? ''),
  );
  if (exact.length > 0) pool = exact;
  const sorted = pool.toSorted(
    (a, b) =>
      Math.abs(Date.parse(a.started_at ?? '') - ts) -
      Math.abs(Date.parse(b.started_at ?? '') - ts),
  );
  // ts 缺失取最新一条；有效则限 180s 容差（一轮墙钟上界量级）防误匹配他轮
  const cand = Number.isNaN(ts)
    ? sorted.slice(0, 1)
    : sorted.filter(
        (t) => Math.abs(Date.parse(t.started_at ?? '') - ts) <= 180_000,
      );
  return cand.slice(0, 3).map((t) => t.trace_id);
}

/** trace 内 span 匹配：spanId 精确；检索命中优先（stash 中属于当前链路
 *  的首条——backend 已按目标命中+ts 邻近排序即最优，span id 直取；
 *  spans 未含该 id 属数据竞态，落回接口匹配路径）；候选接口逐个尝试
 *  （ifaces 优先级序，首个有命中的接口即止）。目标过滤优先（单目标 span
 *  精确命中）——空则回退该接口全量：现行直连链 assess_situation 为多目标
 *  span（target_id=null），历史条目带 targetId 时靠回退命中（response
 *  含逐目标结果）。多命中且请求带 ts 取邻近（span.ts=完成时刻口径） */
function matchSpan(v: TraceLocate): InsightApi.TraceSpan | null {
  if (v.spanId !== undefined) {
    return spans.value.find((s) => s.id === v.spanId) ?? null;
  }
  const stashed = searchedSpans.value.find(
    (s) => s.trace_id === selectedTraceId.value,
  );
  if (stashed) {
    const exact = spans.value.find((s) => s.id === stashed.id);
    if (exact) return exact;
  }
  const ts = v.ts ? Date.parse(v.ts) : Number.NaN;
  for (const iface of ifaceListOf(v)) {
    const all = spans.value.filter((s) => s.interface === iface);
    if (all.length === 0) continue;
    const scoped = v.targetId
      ? all.filter((s) => s.target_id === v.targetId)
      : all;
    const pool = scoped.length > 0 ? scoped : all;
    if (pool.length === 1 || Number.isNaN(ts)) {
      return pool[0] ?? null;
    }
    return (
      pool.toSorted(
        (a, b) =>
          Math.abs(Date.parse(a.ts ?? '') - ts) -
          Math.abs(Date.parse(b.ts ?? '') - ts),
      )[0] ?? null
    );
  }
  return null;
}

/** 定位主流程：解析候选 trace → 复位过滤/折叠 → 逐候选选链+匹配 span →
 *  选中详情 + 滚动居中。任一环节失败走 locateFail 提示，不阻塞手动浏览 */
async function runLocate(v: TraceLocate, gen: number): Promise<void> {
  const stale = () => gen !== locateGen;
  try {
    searchedSpans.value = []; // 上一次检索命中不跨请求（spanId/traceId 路径无需 stash）
    if (traces.value.length === 0) await waitForTraces();
    if (stale()) return;
    const cands = await traceCandidates(v);
    if (stale()) return;
    if (cands.length === 0) {
      locateFail('未找到对应链路（span 不存在或已滚出追踪窗口）');
      return;
    }
    // filter 会滤掉目标叶行、折叠 v-show 挡 scrollIntoView——先复位
    filter.value = 'all';
    collapsedKeys.value = [];
    for (const tid of cands) {
      await selectTrace(tid, true);
      if (stale()) return;
      const hit = matchSpan(v);
      if (!hit) continue;
      await loadDetail(hit);
      if (stale()) return;
      await nextTick();
      rootEl.value
        ?.querySelector(`[data-span-id="${hit.id}"]`)
        ?.scrollIntoView({ block: 'center', behavior: 'smooth' });
      return;
    }
    locateFail('未定位到对应 span（可能已滚出追踪窗口）');
  } catch {
    // 覆盖层关闭期 abort/网络异常——组件已卸载时设置 ref 无视觉影响
    locateFail('定位失败（网络异常）');
  }
}

watch(
  () => props.locate,
  (v) => {
    if (!v || v === lastLocate) return;
    lastLocate = v;
    locateMsg.value = '';
    void runLocate(v, ++locateGen);
  },
  { immediate: true },
);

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

/** 轮完成判定：trace 含收尾 span 即完（判定基于全量 spans——不受过滤器
 *  影响，父节点不会因过滤提前「完成」）。各链路收尾锚点：研判轮
 *  supervisor_activation（activator 整轮外围 finally 最晚落库；旧轮数据
 *  回退 maritime_round 存在性）/ consult 轮 supervisor_consult / 方案链
 *  coa_round / 简报链 report_round（后两者 service 在工作返回后落库，
 *  存在即完成；五键恰为 REDIRECT_BY_ROOT 的根 + 研判旧链锚） */
const ROUND_DONE_ANCHORS = new Set([
  'supervisor_activation',
  'maritime_round',
  'supervisor_consult',
  'coa_round',
  'report_round',
]);
const roundDone = computed(() =>
  spans.value.some((s) => ROUND_DONE_ANCHORS.has(s.interface ?? '')),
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

/** L1 不展示的 span（语义与已展示节点重复，不属「链路支撑」）；
 *  数据仍落库（roundDone 判定 / atraces 根摘要消费）——仅展示层过滤 */
const HIDDEN_IFACES = new Set([
  // 调度变体经 ToolTraceMiddleware 记的工具 span，与旧链 service 层
  // supervisor_dispatch 叙事 span 语义重复（同指「跑了一轮研判」）
  'run_maritime_round',
  // 两段式开工锚点（LLM 调用前落库）——与收尾 supervisor_activation
  // 展示重复；数据照常落库（roundDone 判定仍消费）
  'supervisor_activation_start',
  // 研判轮流程图五步之外的锚点/叙事 span（轮根/激活/综合收尾）——
  // 数据照常落库（roundDone 判定仍消费 maritime_round），仅展示层隐藏
  'maritime_round',
  'activate_situation_agent',
  'maritime_analyze',
  // 方案链轮根锚点（同 maritime_round 先例——generate_defense_plan/plan_text
  // 已承载工作本体）；方案 trace 与 consult trace 内 route_to_coa 产的
  // coa_round 均经 owner 失命中走此拦截，防掉「链路支撑」桶
  'coa_round',
  // 主控算子直调工具壳 span——与其内部算子 span（assess_intent/
  // evaluate_threat，payload 完整）展示重复，仅展示层隐藏；防掉桶同上
  'op_intent',
  'op_threat',
]);

/** 管线树结构（两级嵌套，镜像现行直连研判链拓扑）：「主控咨询智能体」（值班员
 *  对话轮，backend ToolTraceMiddleware 埋点 + supervisor_consult 轮根）
 *  居首——14 步流程图（主控轮根 + 前置时间查询 + 挂载工具透传链；骨架
 *  序=能力面排列，LLM 动态决定实际调用序/次数——点亮态与 ×N 徽章反映
 *  真实调用；算子直调工具壳 op_intent/op_threat 与内部算子 span 展示
 *  重复，HIDDEN_IFACES 隐藏；已下线工具不入骨架，恢复挂载时 span 掉
 *  「链路支撑」桶不丢失）；
 *  「研判轮次」= 直连循环五步流程图（flow=true：leaves 声明序即流程序——
 *  窗口/想定 → 综合态势算子 → 态势智能体 LLM → 推卡；轮根/激活/收尾
 *  锚点 HIDDEN_IFACES 隐藏）；「主控调度智能体（旧链）」承接旧定时激活链
 *  存量 trace（span 驱动点亮，无 span 自然隐藏）；Ⅳ/Ⅵ 方案/复盘链路同
 *  为流程图。Ⅴ 任务监控智能体暂无数据源恒 idle 置灰，未来接入执行链路
 *  打点后自动点亮——节点恒渲染保结构稳定；MCP 动态名工具等未声明 span
 *  归尾部「链路支撑」other 桶不丢失 */
const PIPELINE_NODES = [
  {
    key: 'consult',
    label: '主控咨询智能体',
    flow: true,
    leaves: [
      'supervisor_consult',
      'get_current_time',
      'route_to_rag_search',
      'route_to_situation_agent',
      'assess_situation',
      'situation_agent',
      'assess_intent',
      'evaluate_threat',
      'route_to_coa',
      'c2_get_scenario',
      'c2_get_knowledge',
      'generate_defense_plan',
      'plan_text',
      'c2_push_coa',
    ],
  },
  {
    key: 'round',
    label: '研判轮次',
    flow: true,
    leaves: [
      'tracks_window',
      'scenario_context',
      'assess_situation',
      'situation_agent',
      'c2_push_situation',
    ],
  },
  {
    key: 'supervisor',
    label: '主控调度智能体（旧链）',
    // start 开工锚点不展示（HIDDEN_IFACES——与收尾 activation 行重复）；
    // activation=轮收尾；dispatch=研判分发，叶行归 Ⅰ 阶段叙事
    leaves: ['supervisor_activation', 'supervisor_dispatch'],
    children: [
      {
        key: 'maritime',
        label: '海防研判graph',
        leaves: ['assess_intent', 'evaluate_threat'],
      },
    ],
  },
  {
    key: 'plan',
    label: '方案生成轮次',
    flow: true,
    // 六步：想定/知识库拉取 → 研判回灌（assess_situation 逐目标意图/威胁）
    // → 方案生成 → planText 总结 → 推送；回灌 span owner 交叉命中 round/plan
    // 两组，归组由 REDIRECT_BY_ROOT 按 trace 根改派（见分配循环）
    leaves: [
      'c2_get_scenario',
      'c2_get_knowledge',
      'assess_situation',
      'generate_defense_plan',
      'plan_text',
      'c2_push_coa',
    ],
  },
  { key: 'monitor', label: 'Ⅴ 任务监控智能体', leaves: [] },
  {
    key: 'review',
    label: 'Ⅵ 任务复盘智能体',
    flow: true,
    leaves: ['c2_get_target_history', 'report_round', 'c2_push_report'],
  },
] as const;

interface NodeSpec {
  children?: readonly {
    key: string;
    label: string;
    leaves: readonly string[];
  }[];
  /** flow=true：叶行以竖向流程图渲染（leaves 即流程步骤骨架） */
  flow?: boolean;
  key: string;
  label: string;
  leaves: readonly string[];
}

interface TreeNode {
  badge: NodeBadge;
  children: TreeNode[];
  failCount: number;
  flow: boolean;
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
 *  全部完成铁律）；节点 meta = span 数 · 区间耗时（并行不重复计费）。
 *  trace 根分流（REDIRECT_BY_ROOT，见分配循环内注释）：跨组声明的 span
 *  按 root_interface 改派所属组直属叶（流程图步骤按 interface 命中
 *  骨架）——consult/方案/研判轮 trace 各自不误点亮他组 */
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
  // trace 根决定归属（root_interface 判定，存量旧链路同样命中）：consult
  // 轮工具透传 span（综合算子/态势智能体/研判算子/route_to_coa 方案链）
  // 是咨询触发的子活动 → 改派 consult；方案链回灌 assess_situation（owner
  // 命中 round 组）→ 改派 plan，方案 trace 不误点亮「研判轮次」组；研判
  // 轮内同 span owner=plan（后声明覆盖）→ 经 maritime_round 键改派回
  // round——三键互为反向兜底，各组流程图步骤均按 interface 过滤命中骨架
  const REDIRECT_BY_ROOT: Record<string, string> = {
    supervisor_consult: 'consult',
    coa_round: 'plan',
    maritime_round: 'round',
  };
  const redirect =
    REDIRECT_BY_ROOT[selectedTrace.value?.root_interface ?? ''] ?? null;
  for (const s of filteredSpans.value) {
    const o = owner.get(s.interface ?? '');
    if (redirect && o && o.nodeKey !== redirect) {
      own.get(redirect)?.push(s);
    } else if (!o) {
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
    flow = false,
  ): TreeNode => {
    // 聚合口径：直属叶 + 全部子孙叶（父状态/耗时铁律）
    const all = [...list, ...childNodes.flatMap((c) => c.spans)];
    return {
      badge: nodeBadge(all),
      children: childNodes,
      failCount: all.filter((s) => !s.ok).length,
      flow,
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
      n.flow ?? false,
    ),
  );
  // 链路支撑（轮次根 span / 研判收尾 / 想定知识库拉取等）仅在有数据时追加
  if (other.length > 0) nodes.push(build('other', '链路支撑', other, []));
  return nodes;
});

/** 展示树：空闲节点隐藏（badge=idle——本轮未涉及的链路不占版面；一层
 *  与二层子节点同规则过滤；数据驱动的结构稳定性保留——未来接入打点有
 *  span 即自动出现）。filter（fail/focus）下无匹配 span 的节点同样隐藏；
 *  尾部「链路支撑」桶仅有数据才建，天然不受影响 */
const visibleTree = computed(() =>
  tree.value
    .filter((n) => n.badge !== 'idle')
    .map((n) => ({
      ...n,
      children: n.children.filter((c) => c.badge !== 'idle'),
    })),
);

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

/** flow 节点流程步骤（骨架来自 leaves 声明序）：逐步聚合该接口全部 span
 *  （count>1=多目标逐次调用/重跑，显 ×N 徽章，点击右列看全部逐次结果）；
 *  无 span 步骤不渲染——流程图只含实际执行步骤，序号连续重编；prevBadge
 *  基于过滤后相邻已执行步骤驱动箭头着色（fail 红=断流 / 其余青）。组非
 *  idle ⇒ own spans ⊆ leaves 声明集 ⇒ 流程图恒非空（无空态防御必要） */
interface FlowStep {
  badge: NodeBadge;
  /** 同接口 span 数（多目标逐次调用/重跑，节点显 ×N 徽章） */
  count: number;
  iface: string;
  label: string;
  prevBadge: null | NodeBadge;
  /** 首条 span（title/耗时展示锚点；完整列表看 spans） */
  span: InsightApi.TraceSpan | null;
  /** 该步骤全部 span（点击节点批量拉详情，右列逐次渲染） */
  spans: InsightApi.TraceSpan[];
}

function flowStepsOf(node: TreeNode): FlowStep[] {
  const spec = specsOfKey(node.key);
  const executed = (spec?.leaves ?? [])
    .map((iface) => {
      const list = node.spans.filter((s) => s.interface === iface);
      return {
        iface,
        label: OPERATOR_LABELS[iface] ?? iface,
        span: list[0] ?? null,
        spans: list,
        count: list.length,
        badge: nodeBadge(list),
      };
    })
    .filter((s) => s.span !== null);
  return executed.map((s, i) => ({
    ...s,
    prevBadge: i > 0 ? executed[i - 1]!.badge : null,
  }));
}

function specsOfKey(key: string): NodeSpec | undefined {
  const specs: readonly NodeSpec[] = PIPELINE_NODES;
  return specs.find((n) => n.key === key);
}

const selectedTrace = computed(
  () => traces.value.find((t) => t.trace_id === selectedTraceId.value) ?? null,
);

/** 单条选中（叶行/定位/单次流程步骤）：detail=null 表示该条拉取失败 */
const soleDetail = computed(
  () =>
    (detailItems.value.length === 1 ? detailItems.value[0]!.detail : null),
);
const soleSpan = computed(
  () => (detailItems.value.length === 1 ? detailItems.value[0]!.span : null),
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
 *  逐目标行「{tid}意图研判」格式（旧链存量 trace 可读性保留） */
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
  <div ref="rootEl" class="trace-overlay">
    <header class="tr-head">
      <div class="tr-head__title">
        <b>链路追踪</b>
        <div class="tr-head__sub">
          <span>研判链路：直连研判循环（航迹窗口 → 想定上下文 → 综合态势算子 → 态势分析智能体 → 综合收尾推卡）→ 方案生成智能体 → 任务监控智能体 → 任务复盘智能体</span>
          <span>咨询链路：指控员常规问询 → 主控咨询智能体 → 调用相关工具 → 流式输出响应</span>
        </div>
      </div>

      <select
        v-model="selectedTraceId"
        class="tr-head__select num"
        @change="selectTrace(selectedTraceId)"
      >
        <option v-if="traces.length === 0" value="">暂无链路</option>
        <!-- 定位到已挤出列表窗口的链路时补合成项（否则 select 显示空白） -->
        <option
          v-if="
            selectedTraceId &&
            !traces.some((t) => t.trace_id === selectedTraceId)
          "
          :value="selectedTraceId"
        >
          {{ selectedTraceId }}（已滚出列表）
        </option>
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

    <!-- 定位失败轻提示（外部「查看」跳入未命中——5s 自清不阻塞手动浏览） -->
    <p v-if="locateMsg" class="tr-locate-err">{{ locateMsg }}</p>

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
              v-for="node in visibleTree"
              :key="node.key"
              class="tr-node"
              :class="{
                'is-empty': node.badge === 'idle',
                'tr-node--flow': node.flow,
              }"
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
              <div
                v-show="!isCollapsed(node.key)"
                class="tr-node__kids"
                :class="{ 'tr-node__kids--flow': node.flow }"
              >
                <!-- flow 节点：竖向箭头流程图（只含实际执行步骤，序号连续
                     重编；箭头色随前驱状态——fail 红=断流 / 其余青） -->
                <div v-if="node.flow" class="tr-flow">
                  <template
                    v-for="(step, si) in flowStepsOf(node)"
                    :key="step.iface"
                  >
                    <i
                      v-if="si > 0"
                      class="tr-flow__arrow"
                      :class="step.prevBadge ? `is-${step.prevBadge}` : ''"
                    ></i>
                    <button
                      class="tr-flow__node"
                      :class="[
                        `is-${step.badge}`,
                        {
                          'is-active': step.spans.some((s) =>
                            selectedSpanIds.includes(s.id),
                          ),
                        },
                      ]"
                      :data-span-id="step.span?.id"
                      :title="step.span?.error ?? step.span?.input_summary ?? ''"
                      type="button"
                      @click="loadStepDetail(step)"
                    >
                      <i class="tr-flow__idx num">{{ si + 1 }}</i>
                      <span class="tr-flow__label">{{ step.label }}</span>
                      <i
                        v-if="step.count > 1"
                        class="tr-flow__retry num"
                        title="多目标逐次调用/重跑次数，点击查看全部结果"
                      >
                        ×{{ step.count }}
                      </i>
                      <span class="tr-flow__meta">
                        <i
                          class="tr-flow__dot"
                          :class="`is-${step.badge}`"
                        ></i>
                        {{ NODE_BADGE_TEXT[step.badge] }} ·
                        {{ fmtDur(step.span?.duration_ms) }}
                      </span>
                    </button>
                  </template>
                </div>

                <template v-else>
                <button
                  v-for="s in node.spans"
                  :key="s.id"
                  :data-span-id="s.id"
                  class="tr-row"
                  :class="{
                    'is-active': selectedSpanIds.includes(s.id),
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
                      :data-span-id="s.id"
                      class="tr-row"
                      :class="{
                        'is-active': selectedSpanIds.includes(s.id),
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
                </template>
              </div>
            </section>
            <p v-if="visibleTree.length === 0" class="tr-list__empty">
              暂无匹配数据（空闲链路已隐藏）
            </p>
          </template>
          <p v-else class="tr-list__empty">
            暂无链路记录（跑一轮研判后生成）
          </p>
        </div>
      </div>

      <!-- 右列：选中 span 详情（流程 ×N 节点=全部逐次结果分段渲染） -->
      <div class="tr-detail">
        <!-- 单条成功：完整字段布局（叶行/定位/单次步骤） -->
        <template v-if="soleDetail">
          <h5 class="tr-detail__title">
            {{ soleDetail.name || soleDetail.interface }}
            <span
              class="tr-detail__agent"
              :style="{
                color: agentColor(soleDetail.agent),
                borderColor: agentColor(soleDetail.agent),
              }"
            >
              {{ AGENT_LABELS[soleDetail.agent ?? ''] ?? soleDetail.agent }}
            </span>
          </h5>
          <dl class="tr-detail__fields">
            <div><dt>阶段</dt><dd>{{ STAGE_LABELS[soleDetail.stage_no ?? 0] ?? soleDetail.stage_no }}</dd></div>
            <div><dt>接口</dt><dd class="num">{{ soleDetail.interface }}</dd></div>
            <div><dt>目标</dt><dd class="num">{{ soleDetail.target_id ?? '链路级' }}</dd></div>
            <div><dt>态势</dt><dd class="num">{{ soleDetail.task_id ?? '--' }}</dd></div>
            <div><dt>耗时</dt><dd class="num">{{ fmtDur(soleDetail.duration_ms) }}</dd></div>
            <div><dt>时刻</dt><dd class="num">{{ fmtTime(soleDetail.ts) }}</dd></div>
            <div><dt>状态</dt><dd :class="soleDetail.ok ? 'is-ok' : 'is-fail'">
              {{ soleDetail.ok ? '成功' : '失败' }}
            </dd></div>
            <div v-if="soleDetail.trace_id"><dt>链路</dt><dd class="num">{{ soleDetail.trace_id }}</dd></div>
          </dl>
          <p v-if="soleDetail.error" class="tr-detail__summary is-fail">
            <b>错</b>{{ soleDetail.error }}
          </p>
          <div class="tr-detail__json">
            <!-- payload 摊平渲染（对话面 span 的 SystemMessage/HumanMessage/
                 ToolMessage/AIMessage 等键即顶层键） -->
            <JsonTreeView :data="{ ...(soleDetail.payload ?? {}) }" />
          </div>
        </template>

        <!-- 多条（×N 步骤）：组头一次 + 逐次调用分段（目标/状态/耗时/JSON） -->
        <template v-else-if="detailItems.length > 1">
          <header class="tr-detail__grp">
            <h5 class="tr-detail__title">
              {{ detailItems[0]!.span.name || detailItems[0]!.span.interface }}
              <span
                class="tr-detail__agent"
                :style="{
                  color: agentColor(detailItems[0]!.span.agent),
                  borderColor: agentColor(detailItems[0]!.span.agent),
                }"
              >
                {{ AGENT_LABELS[detailItems[0]!.span.agent ?? ''] ?? detailItems[0]!.span.agent }}
              </span>
              <span class="tr-detail__times num">×{{ detailItems.length }} 次调用</span>
            </h5>
            <p class="tr-detail__grp-meta num">
              {{ detailItems[0]!.span.interface }} ·
              {{ STAGE_LABELS[detailItems[0]!.span.stage_no ?? 0] ?? detailItems[0]!.span.stage_no }}
            </p>
          </header>
          <section
            v-for="(it, i) in detailItems"
            :key="it.span.id"
            class="tr-detail__item"
            :class="{ 'is-fail': !it.span.ok }"
          >
            <div class="tr-detail__item-head">
              <i class="tr-flow__dot" :class="it.span.ok ? 'is-done' : 'is-fail'"></i>
              <b class="num">{{ it.span.target_id ?? `第 ${i + 1} 次` }}</b>
              <span class="num">
                {{ it.span.ok ? '成功' : '失败' }} ·
                {{ fmtDur(it.span.duration_ms) }} ·
                {{ fmtTime(it.span.ts) }}
              </span>
            </div>
            <p v-if="it.span.error" class="tr-detail__summary is-fail">
              <b>错</b>{{ it.span.error }}
            </p>
            <div v-if="it.detail" class="tr-detail__json">
              <JsonTreeView :data="{ ...(it.detail.payload ?? {}) }" />
            </div>
            <p v-else class="tr-detail__item-err">
              详情拉取失败（网络异常），以上为列表行摘要
            </p>
          </section>
        </template>

        <!-- 单条拉取失败：行摘要降级（不再误显「点击左侧」空文案） -->
        <template v-else-if="soleSpan">
          <h5 class="tr-detail__title">
            {{ soleSpan.name || soleSpan.interface }}
          </h5>
          <p class="tr-detail__item-err">详情拉取失败（网络异常），以下为列表行摘要</p>
          <dl class="tr-detail__fields">
            <div><dt>目标</dt><dd class="num">{{ soleSpan.target_id ?? '链路级' }}</dd></div>
            <div><dt>耗时</dt><dd class="num">{{ fmtDur(soleSpan.duration_ms) }}</dd></div>
            <div><dt>时刻</dt><dd class="num">{{ fmtTime(soleSpan.ts) }}</dd></div>
            <div><dt>状态</dt><dd :class="soleSpan.ok ? 'is-ok' : 'is-fail'">
              {{ soleSpan.ok ? '成功' : '失败' }}
            </dd></div>
          </dl>
          <p v-if="soleSpan.error" class="tr-detail__summary is-fail">
            <b>错</b>{{ soleSpan.error }}
          </p>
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

/* 定位失败轻提示（普通流占一行防 header 高度不定的定位计算） */
.tr-locate-err {
  flex-shrink: 0;
  padding: 3px 14px;
  font-size: 11px;
  letter-spacing: 1px;
  color: var(--red);
  text-align: center;
  background: rgba(255, 71, 87, 0.12);
  border: 1px solid rgba(255, 71, 87, 0.5);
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

.tr-head__sub {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin-top: 4px; /* 主副标题纵向间距 */
  padding-left: 4px; /* 副标题相对主标题左缘微缩进 */
}

.tr-head__sub span {
  font-size: 12px;
  letter-spacing: 1px;
  color: var(--txt-dim);
  white-space: nowrap; /* 两条链路流程名单行完整展示（核心叙事） */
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

/* 纵向 flex：flow 组可 flex:1 吃掉视口余量（其他组照常流排；
   内容超屏时滚动行为不变） */
.tr-list__scroll {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 6px 10px 10px;
  overflow: auto;
}

/* 管线树节点 */
.tr-node {
  margin-bottom: 6px;
}

/* flow 组：拉伸占满视口余量（内容多时退回内容高）——流程图垂直居中载体 */
.tr-node--flow {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.tr-node--flow > .tr-node__kids--flow {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.tr-node__head {
  display: flex;
  flex-shrink: 0;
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

/* 第二层节点（海防研判graph/态势分析智能体）：轻量化头部，嵌在父 kids 连线内 */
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

/* flow 分支容器：去树形缩进连线（流程图自带箭头叙事） */
.tr-node__kids--flow {
  margin-left: 0;
  border-left: none;
}

/* 竖向流程图：占满 kids 并垂直居中（水平居中由节点 align-self 承担） */
.tr-flow {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  padding: 10px 6px 8px;
}

/* 流程节点：单行（序号圆+名称+×N+状态点+状态·耗时），状态色左边条；
   宽度随文字内容自适应并水平居中（min-width 保底防短文节点过窄失衡；
   超长压缩由 label 承担省略，meta 恒显右贴） */
.tr-flow__node {
  width: fit-content;
  min-width: 140px;
  align-self: center;
  display: flex;
  gap: 6px;
  align-items: center;
  padding: 7px 12px;
  font-size: 11px;
  text-align: left;
  background: rgba(13, 21, 38, 0.7);
  border: 1px solid rgba(0, 229, 255, 0.2);
  border-left: 3px solid var(--cyan);
}

.tr-flow__node:hover {
  background: rgba(0, 229, 255, 0.08);
}

.tr-flow__node.is-done {
  border-left-color: var(--green);
}

.tr-flow__node.is-fail {
  border-left-color: var(--red);
  background: rgba(255, 71, 87, 0.07);
}

.tr-flow__node.is-active {
  background: rgba(165, 91, 234, 0.1);
  border-color: rgba(165, 91, 234, 0.45);
}

/* 步骤序号圆 */
.tr-flow__idx {
  flex-shrink: 0;
  width: 14px;
  height: 14px;
  font-size: 9px;
  font-style: normal;
  line-height: 14px;
  color: var(--cyan);
  text-align: center;
  border: 1px solid rgba(0, 229, 255, 0.45);
  border-radius: 50%;
}

/* 步骤名称：单行压缩唯一承载者（flex:1 吃余量、超长省略恒显） */
.tr-flow__label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-weight: 600;
  color: inherit;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tr-flow__retry {
  flex-shrink: 0;
  padding: 0 3px;
  font-size: 9px;
  font-style: normal;
  color: var(--orange);
  border: 1px solid rgba(255, 159, 67, 0.5);
  border-radius: 2px;
}

/* 尾部 meta：状态色点 + 状态·耗时（flex-shrink 0 + 右贴恒显） */
.tr-flow__meta {
  display: flex;
  flex-shrink: 0;
  gap: 5px;
  align-items: center;
  margin-left: auto;
  font-size: 9.5px;
  color: var(--txt-faint);
  white-space: nowrap;
}

.tr-flow__dot {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.tr-flow__dot.is-done {
  background: var(--green);
  box-shadow: 0 0 5px var(--green);
}

.tr-flow__dot.is-run {
  background: var(--cyan);
  box-shadow: 0 0 5px var(--cyan);
}

.tr-flow__dot.is-fail {
  background: var(--red);
  box-shadow: 0 0 5px var(--red);
}

/* 竖向箭头：基线竖柱 + 下三角头（::after），水平居中；颜色随前驱步骤
   状态（fail 红=断流 / 默认青=通畅） */
.tr-flow__arrow {
  position: relative;
  width: 2px;
  height: 22px;
  margin: 3px auto;
  background: rgba(0, 229, 255, 0.5);
}

.tr-flow__arrow::after {
  position: absolute;
  bottom: -1px;
  left: 50%;
  width: 0;
  height: 0;
  content: '';
  transform: translateX(-50%);
  border-right: 4px solid transparent;
  border-left: 4px solid transparent;
  border-top: 6px solid rgba(0, 229, 255, 0.75);
}

.tr-flow__arrow.is-fail {
  background: rgba(255, 71, 87, 0.55);
}

.tr-flow__arrow.is-fail::after {
  border-left-color: rgba(255, 71, 87, 0.8);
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
  overflow-y: auto; /* ×N 分段总高可超列高——整列滚动（单条模式内容恒不溢出无感） */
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

/* ---- ×N 步骤多次调用：组头 + 逐条段 ---- */
.tr-detail__times {
  padding: 0 6px;
  font-size: 10px;
  color: var(--orange);
  background: rgba(255, 159, 67, 0.1);
  border: 1px solid rgba(255, 159, 67, 0.35);
  border-radius: 2px;
}

.tr-detail__grp-meta {
  margin: -4px 0 8px;
  font-size: 10px;
  color: var(--txt-faint);
}

.tr-detail__item {
  padding: 8px 8px 10px;
  margin-bottom: 8px;
  background: rgba(7, 11, 20, 0.35);
  border: 1px solid rgba(0, 229, 255, 0.1);
  border-left: 2px solid rgba(0, 229, 255, 0.45);
}

.tr-detail__item.is-fail {
  border-left-color: rgba(255, 71, 87, 0.65);
}

/* 条目头：状态点 + 目标 id + 状态·耗时·时刻右贴 */
.tr-detail__item-head {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 4px;
  font-size: 11px;
  color: var(--txt);
}

.tr-detail__item-head span {
  margin-left: auto;
  font-size: 10px;
  color: var(--txt-dim);
  white-space: nowrap;
}

/* 分段内 JSON：块级限高内滚（flex:1 在非 flex 父级失效，显式复位） */
.tr-detail__item .tr-detail__json {
  flex: none;
  max-height: 280px;
}

/* 单条/条目级拉取失败占位（行摘要兜底） */
.tr-detail__item-err {
  padding: 6px 8px;
  margin: 4px 0;
  font-size: 10.5px;
  color: var(--orange);
  background: rgba(255, 159, 67, 0.06);
  border: 1px dashed rgba(255, 159, 67, 0.35);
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
