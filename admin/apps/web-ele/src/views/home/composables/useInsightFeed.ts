import { computed, onUnmounted, ref, watch, type Ref } from 'vue';

import {
  fetchC2Scenario,
  fetchInsightOverview,
  type InsightApi,
  type SimulationApi,
} from '#/api';

import { TARGET_COLORS } from '../constants/insight';

/**
 * 智能体透视大屏数据入口：单接口单请求轮询 + 焦点/锁定派生。
 *
 * 数据渠道严格划分（与渲染区块一一对应）：
 * - 目标队列/W1 行身份基座 ← window_targets（track_registry 实时，
 *   与研判链 graph 同源；friendly 已滤）；
 * - 意图/威胁叠加列（海图意图标签）← pipeline.intents/threats（最新研判
 *   轮算子 span 输出，当轮口径）；
 * - W2/W3 ← 按 resolvedTids.w2/w3 从 lastIntentByTid/lastThreatByTid
 *   （末次已知算子输出跨轮持久，轮切空窗保持上次结果；ts 与结果同源
 *   绑定）取 + targetById/target_history（历轮态势卡抽取的意图+威胁双键
 *   历史，两窗口共用）；
 * - 队列研判进度条/W1 矩阵前Ⅲ列 ← stageStatesByTid（研判轮 span 三段
 *   状态单一真相源，SupervisorPanel/TargetQueue 双消费同源同步）；
 * - 综合态势/告警 ticker ← card（态势综合算子）；
 * - W5 行动方案并行推演 ← coa（coa_by_sid 最近 8 帧，算子/智能体/
 *   指挥员三来源对比）；
 * - 海图 tracks ← 仿真推送原文（与研判窗口正交）。
 *
 * 焦点/锁定（1+N 混排）：全局焦点 focusTid 单值（点选优先、消失自动回退
 * 末次已知威胁指数降序第一——跨轮持久排序键，轮切不归零不跳位）；
 * 锁按钮把当前焦点钉进某窗口（lockedTids[win]），焦点再切不影响被锁
 * 窗口——「1」=全局焦点，「N」=N 个钉住的窗口。锁定目标出窗（TTL
 * 过期/换剧本）自动解锁回随焦点。
 *
 * 轮询范式沿用 useSimulationFeed：inFlight 防重入 + 每拍 AbortController +
 * FAIL_THRESHOLD=3 降级 2s 慢轮询 + onUnmounted 清理 + isAbortError 静默。
 */

/** 轮询链路状态：idle 首拍未回 | running 正常 | degraded 连续失败降级（2s 慢轮询） */
export type FeedStatus = 'degraded' | 'idle' | 'running';

const POLL_INTERVAL_MS = 1000;
const POLL_INTERVAL_DEGRADED_MS = 2000;
const FAIL_THRESHOLD = 3;

/**
 * 可锁定窗口（「1+N」混排的 N）：锁按钮钉住该窗口的展示目标，全局焦点
 * 再切不影响；W1 研判矩阵/壳窗口（W4/W6）无单目标锁定语义不参与。
 */
export const LOCKABLE_WINDOWS = ['map', 'w2', 'w3', 'w5', 'w7'] as const;
export type LockableWindow = (typeof LOCKABLE_WINDOWS)[number];

/** 单段状态：done 完成 | hold 失败 | run 进行中 | idle 未开工（未触发） */
export type StageState = 'done' | 'hold' | 'idle' | 'run';

/** 研判三段状态（Ⅰ 主控智能体 → Ⅱ 海防研判graph → Ⅲ 态势分析智能体） */
export interface StageTrio {
  s1: StageState;
  s2: StageState;
  s3: StageState;
}

/** 末次已知算子输出缓存条目（输出 + 所属轮 round_ts 快照——头部轮次
 *  时刻与所显示结果同源绑定，轮切空窗不脱节） */
export interface LastOutEntry<T> {
  out: T;
  roundTs: null | string;
}

/**
 * 链路追踪定位请求（W1/W2/W3/W7「查看」按钮 → TraceOverlay 消费）：
 * spanId=W7 算子流水主键（详情直查含 trace_id）；traceId+iface(+targetId)
 * =W1 轮流水叶行（轮锚 + trace 内 interface+target 唯一）；iface+ts
 * =按需任务/历史条目（跨 trace root_interface 或 started_at 邻近匹配）。
 */
export interface TraceLocate {
  spanId?: number;
  traceId?: string;
  iface?: string;
  targetId?: string;
  ts?: string;
}

function isAbortError(e: unknown): boolean {
  return (
    e instanceof Error &&
    (e.name === 'AbortError' || e.name === 'CanceledError')
  );
}

/** 持久表裁剪：出窗目标剔除防无界累积（重入窗下轮落库即恢复） */
function pruneMap<T>(r: Ref<Map<string, T>>, ids: Set<string>) {
  if (r.value.size <= ids.size) return;
  const pruned = new Map([...r.value].filter(([k]) => ids.has(k)));
  if (pruned.size !== r.value.size) r.value = pruned;
}

export function useInsightFeed() {
  // --- 轮询链路 ---
  const status = ref<FeedStatus>('idle');

  // --- 数据面（聚合响应） ---
  const tracks = ref<SimulationApi.TrackPoint[]>([]);
  const card = ref<null | SimulationApi.SituationCard>(null);
  const coa = ref<SimulationApi.CoaResult[]>([]);
  const running = ref(false);
  const tick = ref(0);
  const operatorLog = ref<InsightApi.OperatorLogItem[]>([]);
  const windowTargets = ref<InsightApi.WindowTarget[]>([]);
  const pipeline = ref<InsightApi.PipelineRound | null>(null);
  const supervisor = ref<InsightApi.SupervisorDigest>({});
  const targetHistory = ref<Record<string, InsightApi.TargetHistoryItem[]>>({});

  // --- 焦点目标 ---
  /** 用户点选（null=未点选走自动回退；点选目标消失也自动回退） */
  const focusTid = ref<null | string>(null);

  // --- 窗口锁定（「1+N」混排） ---
  /** 逐窗口锁定目标（win → uuid；null=未锁随全局焦点） */
  const lockedTids = ref<Record<LockableWindow, null | string>>({
    map: null,
    w2: null,
    w3: null,
    w5: null,
    w7: null,
  });

  /** 锁定/解除：未锁 → 钉住当前焦点（无目标 no-op）；已锁 → 解锁回随焦点 */
  function toggleLock(win: LockableWindow) {
    lockedTids.value[win] = lockedTids.value[win]
      ? null
      : (effectiveFocusTid.value ?? null);
  }

  // --- 海图想定（zones/border 静态数据，启动期一次；失败置 null 不重试不阻塞轮询） ---
  const scenario = ref<InsightApi.C2Scenario | null>(null);

  let timer: null | ReturnType<typeof setInterval> = null;
  let abortController: AbortController | null = null;
  let inFlight = false;
  let failCount = 0;
  let lastPollAt = 0;

  async function poll() {
    if (inFlight) return; // 上一拍未返回，本拍跳过（防重入堆积）
    if (
      status.value === 'degraded' &&
      Date.now() - lastPollAt < POLL_INTERVAL_DEGRADED_MS
    ) {
      return;
    }
    inFlight = true;
    lastPollAt = Date.now();
    abortController = new AbortController();
    try {
      const resp = await fetchInsightOverview(abortController.signal);
      tracks.value = resp.tracks ?? [];
      card.value = resp.card ?? null;
      coa.value = resp.coa?.items ?? [];
      running.value = Boolean(resp.running);
      tick.value = resp.tick ?? 0;
      operatorLog.value = resp.operator_log?.items ?? [];
      windowTargets.value = resp.window_targets ?? [];
      pipeline.value = resp.pipeline ?? null;
      supervisor.value = resp.supervisor ?? {};
      targetHistory.value = resp.target_history ?? {};
      failCount = 0;
      status.value = 'running';
    } catch (error) {
      if (isAbortError(error)) return;
      failCount += 1;
      if (failCount >= FAIL_THRESHOLD) status.value = 'degraded';
    } finally {
      inFlight = false;
    }
  }

  function startPolling() {
    if (timer) return;
    timer = setInterval(poll, POLL_INTERVAL_MS);
    void poll();
  }

  /** 想定一次拉取：失败仅置 null（海图降级不画海域），永不重试不抛 */
  async function loadScenario() {
    try {
      const resp = await fetchC2Scenario();
      scenario.value = resp ?? null;
    } catch {
      scenario.value = null;
    }
  }

  function stopPolling() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
    abortController?.abort();
  }

  // --- 派生：身份基座（航迹窗口目标） ---
  const targets = computed(() => windowTargets.value);

  /** 目标身份色（窗口 uuid 原序索引 % 3 循环；队列边框/海图尾迹/矩阵色点/W7 色点同源） */
  const targetColorMap = computed(() => {
    const m = new Map<string, string>();
    targets.value.forEach((t, i) => {
      m.set(t.uuid, TARGET_COLORS[i % TARGET_COLORS.length]!);
    });
    return m;
  });

  // --- 派生：研判轮算子输出（按目标索引） ---
  const intentByTid = computed(() => {
    const m = new Map<string, InsightApi.IntentSpanOut>();
    for (const [tid, v] of Object.entries(pipeline.value?.intents ?? {})) {
      if (v) m.set(tid, v);
    }
    return m;
  });

  const threatByTid = computed(() => {
    const m = new Map<string, InsightApi.ThreatSpanOut>();
    for (const [tid, v] of Object.entries(pipeline.value?.threats ?? {})) {
      if (v) m.set(tid, v);
    }
    return m;
  });

  // --- 派生：末次已知意图/威胁输出（跨轮持久，W2/W3 轮切空窗保持上次结果） ---
  /** uuid → {out, roundTs}：算子输出落库即合并保留，轮切换（intents/threats
   *  清空）不清洗——新轮该目标输出落库前 W2/W3 持续显示上次结果；仅收录
   *  ok 且 response 有值的 span（backend 已滤），失败降级不覆盖末次有效结果 */
  const lastIntentByTid = ref<Map<string, LastOutEntry<InsightApi.IntentSpanOut>>>(
    new Map(),
  );
  const lastThreatByTid = ref<Map<string, LastOutEntry<InsightApi.ThreatSpanOut>>>(
    new Map(),
  );

  /** 末次输出合并：空表（轮切换空窗期）跳过保留末次值；内容 stringify 比较
   *  ——轮询重复解析同内容不触发 ref 更新（与 lastThreatIndexByTid 同范式，
   *  持久层仅随真实新数据变化）；roundTs=合并时 pipeline.round_ts 快照 */
  function mergeLastOut<T>(
    target: Ref<Map<string, LastOutEntry<T>>>,
    incoming: Map<string, T>,
    roundTs: null | string,
  ) {
    if (incoming.size === 0) return;
    let changed = false;
    const next = new Map(target.value);
    for (const [tid, v] of incoming) {
      const prev = next.get(tid);
      if (!prev || JSON.stringify(prev.out) !== JSON.stringify(v)) {
        next.set(tid, { out: v, roundTs });
        changed = true;
      }
    }
    if (changed) target.value = next;
  }

  watch(intentByTid, (m) =>
    mergeLastOut(lastIntentByTid, m, pipeline.value?.round_ts ?? null),
  );
  watch(threatByTid, (m) =>
    mergeLastOut(lastThreatByTid, m, pipeline.value?.round_ts ?? null),
  );

  // --- 派生：末次已知威胁指数（跨轮持久排序键） ---
  /** uuid → 0~1：威胁输出落库即合并保留，轮切换（threats 清空）不清洗——
   *  队列排序/焦点回退统一取本表，顺序仅随真实新数据变化，消除
   *  「轮切归零退窗口序 → 算子落库回升」的整列跳位 */
  const lastThreatIndexByTid = ref<Map<string, number>>(new Map());
  watch(threatByTid, (m) => {
    if (m.size === 0) return; // 轮切换空窗期：保留末次值，不清洗
    let changed = false;
    const next = new Map(lastThreatIndexByTid.value);
    for (const [tid, v] of m) {
      const idx = v.threat?.threatIndex;
      if (
        typeof idx === 'number' &&
        Number.isFinite(idx) &&
        next.get(tid) !== idx
      ) {
        next.set(tid, idx);
        changed = true;
      }
    }
    if (changed) lastThreatIndexByTid.value = next;
  });

  /** 焦点回退：点选目标仍在窗口用之，否则回退末次已知威胁指数降序第一
   *  （跨轮持久排序键——轮切换不归零，自动回退目标不随轮切跳动） */
  const effectiveFocusTid = computed(() => {
    const list = targets.value;
    if (list.length === 0) return null;
    if (focusTid.value && list.some((t) => t.uuid === focusTid.value)) {
      return focusTid.value;
    }
    return list.toSorted((a, b) => {
      const ta = lastThreatIndexByTid.value.get(a.uuid) ?? 0;
      const tb = lastThreatIndexByTid.value.get(b.uuid) ?? 0;
      return tb - ta;
    })[0]!.uuid;
  });

  /** 锁定目标出窗（TTL 300s 过期 / 剧本换目标）自动解锁——窗口回随全局
   *  焦点不空窗；顺带裁剪三张持久表（末次指数/末次意图/末次威胁）防无界
   *  累积（重入窗下轮落库即恢复） */
  watch(targets, (list) => {
    const ids = new Set(list.map((t) => t.uuid));
    for (const win of LOCKABLE_WINDOWS) {
      const tid = lockedTids.value[win];
      if (tid && !ids.has(tid)) lockedTids.value[win] = null;
    }
    pruneMap(lastThreatIndexByTid, ids);
    pruneMap(lastIntentByTid, ids);
    pruneMap(lastThreatByTid, ids);
  });

  /** 逐窗口有效展示目标：锁定值优先（watch 已保证在窗），兜底回全局焦点 */
  const resolvedTids = computed<Record<LockableWindow, null | string>>(() => {
    const out = {} as Record<LockableWindow, null | string>;
    for (const win of LOCKABLE_WINDOWS) {
      out[win] = lockedTids.value[win] ?? effectiveFocusTid.value;
    }
    return out;
  });

  /** 目标身份基座（uuid → WindowTarget）：index.vue 按各窗口 resolvedTid 组装 */
  const targetById = computed(
    () => new Map(targets.value.map((t) => [t.uuid, t])),
  );

  /** 逐目标研判三段状态（uuid → {s1,s2,s3}；友方不进 Map——队列按 iff 显
   *  「友方目标不参与研判」）：W1 矩阵前Ⅲ列 + 目标队列进度条的**单一真相
   *  源**，SupervisorPanel / TargetQueue 双消费，两端同源天然同步。
   *  判据迁移自 SupervisorPanel（行为零变化，逐条等价）：
   *  - Ⅰ 主控智能体（链路级）：graph 开工（dispatch span 在轮）→
   *    chainState([supervisor_dispatch, tracks_window])；轮已收尾（空窗轮
   *    /LLM 失败，dispatch 未落）→ activation ok? done : hold；轮进行中
   *    未开工 → run（LLM 请求中脉冲）；pipeline null → idle（无轮全灰）；
   *  - Ⅱ 海防研判graph（逐目标）：graph 开工 → chainState([assess_intent,
   *    evaluate_threat], tid)（意图+威胁双算子，任一失败 hold）；未开工
   *    idle；
   *  - Ⅲ 态势分析智能体（链路级）：态势装配开工（activate_situation_agent
   *    span 在轮）→ chainState([assess_situation, maritime_analyze,
   *    situation_agent, c2_push_situation])；未开工 idle。
   *  chainState：空集→run（开工未落库）、任一失败→hold、全 ok→done、
   *  部分→run；lastOf=同 interface+target 按 id 序取末个（最新尝试）——
   *  SupervisorPanel 的 TOPO 稳定排序在同 interface 内保持 id 序，at(-1)
   *  等价。 */
  const stageStatesByTid = computed<Map<string, StageTrio>>(() => {
    const hasRound = pipeline.value !== null;
    const spans = pipeline.value?.spans ?? [];
    const lastOf = (iface: string, tid?: string) =>
      spans
        .filter(
          (s) =>
            s.interface === iface && (tid === undefined || s.target_id === tid),
        )
        .at(-1);
    const chainState = (ifaces: string[], tid?: string): StageState => {
      const found = ifaces
        .map((i) => lastOf(i, tid))
        .filter((s): s is InsightApi.RoundSpan => s !== undefined);
      if (found.length === 0) return 'run';
      if (found.some((s) => !s.ok)) return 'hold';
      return found.length === ifaces.length ? 'done' : 'run';
    };
    const graphStarted = spans.some(
      (s) => s.interface === 'supervisor_dispatch',
    );
    const situationStarted = spans.some(
      (s) => s.interface === 'activate_situation_agent',
    );
    const roundDone = spans.some(
      (s) =>
        s.interface === 'supervisor_activation' ||
        s.interface === 'maritime_round',
    );
    const s1: StageState = !hasRound
      ? 'idle'
      : graphStarted
        ? chainState(['supervisor_dispatch', 'tracks_window'])
        : roundDone
          ? (spans.find((s) => s.interface === 'supervisor_activation')?.ok ===
              false
              ? 'hold'
              : 'done')
          : 'run';
    const s3: StageState = situationStarted
      ? chainState([
          'assess_situation',
          'maritime_analyze',
          'situation_agent',
          'c2_push_situation',
        ])
      : 'idle';
    const m = new Map<string, StageTrio>();
    for (const t of targets.value) {
      if (t.iff === 'friendly') continue;
      m.set(t.uuid, {
        s1,
        s2: graphStarted
          ? chainState(['assess_intent', 'evaluate_threat'], t.uuid)
          : 'idle',
        s3,
      });
    }
    return m;
  });

  function setFocus(tid: string) {
    focusTid.value = tid;
  }

  onUnmounted(stopPolling);
  startPolling();
  void loadScenario();

  return {
    // 轮询链路
    status,
    // 剧本心跳
    running,
    tick,
    // 数据面
    tracks,
    card,
    coa,
    operatorLog,
    pipeline,
    supervisor,
    targetHistory,
    targets,
    targetColorMap,
    scenario,
    // 算子输出（按目标索引；intentByTid 供海图意图标签）
    intentByTid,
    // 末次已知意图/威胁输出（跨轮持久，W2/W3 轮切空窗保持上次结果）
    lastIntentByTid,
    lastThreatByTid,
    // 末次已知威胁指数（跨轮持久排序键，队列排序/焦点回退同源）
    lastThreatIndexByTid,
    // 逐目标研判三段状态（W1 矩阵前Ⅲ列 + 队列进度条单一真相源）
    stageStatesByTid,
    // 焦点
    effectiveFocusTid,
    setFocus,
    // 窗口锁定（1+N 混排）
    lockedTids,
    toggleLock,
    resolvedTids,
    targetById,
  };
}
