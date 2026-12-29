import { computed, onUnmounted, ref, watch } from 'vue';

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
 * 数据渠道严格划分（与渲染区块一一对应，研判结果全部卡源——态势卡是
 * 现行直连研判链的真相源，spans 聚合路径已随主控激活移除退役）：
 * - 目标队列/W2/W3/海图意图标签/排序 ← lastVerdictByTid（逐目标最新
 *   研判结果：最新卡 targets[] 覆盖 + target_history 首条铺底，两源同出
 *   situation_cards；卡源天然跨轮持久，无 span 轮切空窗问题）；
 * - 综合态势/告警 ticker/W1 态势 AI 研判 ← card（算子 synthesis +
 *   海防智能体 aiAssess 四段文案）；
 * - W5 行动方案并行推演 ← coa（coa_by_sid 最近 8 帧，算子/智能体/
 *   指挥员三来源对比）；
 * - W7 ← operator_log（接口调用流水）；海图 tracks ← 仿真推送原文。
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
 * 再切不影响；W1（态势 AI 研判，全队列级）/壳窗口（W4/W6）无单目标
 * 锁定语义不参与。
 */
export const LOCKABLE_WINDOWS = ['map', 'w2', 'w3', 'w5', 'w7'] as const;
export type LockableWindow = (typeof LOCKABLE_WINDOWS)[number];

/**
 * 链路追踪定位请求（W2/W3/W7「查看」按钮 → TraceOverlay 消费）：
 * spanId=W7 算子流水主键（详情直查含 trace_id）；traceId+iface(+targetId)
 * =轮流水叶行（轮锚 + trace 内 interface+target 唯一）；ifaces+ts
 * =历史条目（候选接口优先级列表——链路演进接口名漂移的跨代匹配，如
 * W2 意图旧链 assess_intent / 现行直连链综合算子 assess_situation；
 * 跨 trace root_interface 或 started_at 邻近匹配；与 iface 单值二选一，
 * ifaces 优先）。
 */
export interface TraceLocate {
  spanId?: number;
  traceId?: string;
  iface?: string;
  ifaces?: string[];
  targetId?: string;
  ts?: string;
}

function isAbortError(e: unknown): boolean {
  return (
    e instanceof Error &&
    (e.name === 'AbortError' || e.name === 'CanceledError')
  );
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

  /** 目标身份色（窗口 uuid 原序索引 % 3 循环；队列边框/海图尾迹/W7 色点同源） */
  const targetColorMap = computed(() => {
    const m = new Map<string, string>();
    targets.value.forEach((t, i) => {
      m.set(t.uuid, TARGET_COLORS[i % TARGET_COLORS.length]!);
    });
    return m;
  });

  // --- 派生：逐目标最新研判结果（卡源单一真相源） ---
  /** uuid → 意图+威胁视图：target_history 首条铺底（历轮卡抽取的最新一条，
   *  backend TTL 缓存 10s）→ 最新卡 targets[] 覆盖（同拍更新更即时）。两源
   *  均产自 situation_cards，天然跨轮持久——新目标首卡未出的短暂缺席即
   *  「待研判」空态，目标消失后键随服务端 20 卡窗口自然滚出，无需本地清洗 */
  const lastVerdictByTid = computed<Map<string, InsightApi.TargetHistoryItem>>(
    () => {
      const m = new Map<string, InsightApi.TargetHistoryItem>();
      for (const [tid, arr] of Object.entries(targetHistory.value)) {
        const first = arr?.[0];
        if (first) m.set(tid, first);
      }
      const c = card.value;
      if (c) {
        for (const t of c.targets ?? []) {
          if (!t?.uuid) continue;
          m.set(t.uuid, {
            ts: c.createTime ?? null,
            intentLabel: t.intentLabel ?? null,
            intentConfidence: t.intentConfidence ?? null,
            threatIndex: t.threatIndex ?? null,
            threatLevel: t.threatLevel ?? null,
            threatLevelLabel: t.threatLevelLabel ?? null,
            intentBetp: t.intentBetp ?? null,
            threatCriteria: t.threatCriteria ?? null,
          });
        }
      }
      return m;
    },
  );

  /** 末次已知威胁指数（跨轮持久排序键；队列排序/焦点回退统一取本表） */
  const lastThreatIndexByTid = computed(() => {
    const m = new Map<string, number>();
    for (const [tid, v] of lastVerdictByTid.value) {
      if (typeof v.threatIndex === 'number' && Number.isFinite(v.threatIndex)) {
        m.set(tid, v.threatIndex);
      }
    }
    return m;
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
   *  焦点不空窗（研判结果表为卡源派生，无本地持久层无需裁剪） */
  watch(targets, (list) => {
    const ids = new Set(list.map((t) => t.uuid));
    for (const win of LOCKABLE_WINDOWS) {
      const tid = lockedTids.value[win];
      if (tid && !ids.has(tid)) lockedTids.value[win] = null;
    }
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
    targetHistory,
    targets,
    targetColorMap,
    scenario,
    // 逐目标最新研判结果（卡源；W2/W3/队列/海图意图标签共用）
    lastVerdictByTid,
    // 末次已知威胁指数（跨轮持久排序键，队列排序/焦点回退同源）
    lastThreatIndexByTid,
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
