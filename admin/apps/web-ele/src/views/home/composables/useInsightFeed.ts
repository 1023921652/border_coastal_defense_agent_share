import { computed, onUnmounted, ref } from 'vue';

import {
  fetchC2Scenario,
  fetchInsightOverview,
  type InsightApi,
  type SimulationApi,
} from '#/api';

import { TARGET_COLORS } from '../constants/insight';

/**
 * 智能体透视大屏数据入口：单接口单请求轮询 + 焦点派生。
 *
 * 数据渠道严格划分（与渲染区块一一对应）：
 * - 目标队列/W1 行身份基座 ← window_targets（track_registry 实时，
 *   与研判链 graph 同源；friendly 已滤）；
 * - 意图/威胁叠加列 ← pipeline.intents/threats（最新研判轮算子 span 输出）；
 * - W2 ← focusIntent、W3 ← focusThreat + target_history（历轮态势卡抽取的
 *   意图+威胁双键历史，两窗口共用）；
 * - 综合态势/告警 ticker ← card（态势综合算子）；
 * - 海图 tracks ← 仿真推送原文（与研判窗口正交）。
 *
 * 轮询范式沿用 useSimulationFeed：inFlight 防重入 + 每拍 AbortController +
 * FAIL_THRESHOLD=3 降级 2s 慢轮询 + onUnmounted 清理 + isAbortError 静默。
 */

/** 轮询链路状态：idle 首拍未回 | running 正常 | degraded 连续失败降级（2s 慢轮询） */
export type FeedStatus = 'degraded' | 'idle' | 'running';

const POLL_INTERVAL_MS = 1000;
const POLL_INTERVAL_DEGRADED_MS = 2000;
const FAIL_THRESHOLD = 3;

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

  /** 研判轮完成时刻（W2/W3 轮次标识；card 实时 vs 算子轮滞后 ≤8s 可判读） */
  const roundTs = computed(() => pipeline.value?.round_ts ?? null);

  /** 焦点回退：点选目标仍在窗口用之，否则回退 threatIndex 降序第一名 */
  const effectiveFocusTid = computed(() => {
    const list = targets.value;
    if (list.length === 0) return null;
    if (focusTid.value && list.some((t) => t.uuid === focusTid.value)) {
      return focusTid.value;
    }
    return list.toSorted((a, b) => {
      const ta = threatByTid.value.get(a.uuid)?.threat?.threatIndex ?? 0;
      const tb = threatByTid.value.get(b.uuid)?.threat?.threatIndex ?? 0;
      return tb - ta;
    })[0]!.uuid;
  });

  const focusTarget = computed(
    () => targets.value.find((t) => t.uuid === effectiveFocusTid.value) ?? null,
  );
  const focusIntent = computed(
    () =>
      (effectiveFocusTid.value && intentByTid.value.get(effectiveFocusTid.value)) ||
      null,
  );
  const focusThreat = computed(
    () =>
      (effectiveFocusTid.value && threatByTid.value.get(effectiveFocusTid.value)) ||
      null,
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
    operatorLog,
    pipeline,
    supervisor,
    targetHistory,
    targets,
    targetColorMap,
    scenario,
    roundTs,
    // 算子输出（按目标索引）
    intentByTid,
    threatByTid,
    // 焦点
    effectiveFocusTid,
    focusTarget,
    focusIntent,
    focusThreat,
    setFocus,
  };
}
