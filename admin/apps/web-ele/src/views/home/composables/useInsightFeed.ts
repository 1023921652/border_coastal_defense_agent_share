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
 * 与 useSimulationFeed 的差异（范式沿用：inFlight 防重入 + 每拍
 * AbortController + FAIL_THRESHOLD=3 降级 2s 慢轮询 + onUnmounted 清理 +
 * isAbortError 静默）：
 * - 数据全部来自聚合端点 GET /v1/agent/insight/overview（每拍唯一请求），
 *   不维护 cursor/timeline/coa/report——字段缺席即空态。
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
      scenario.value = resp?.data ?? null;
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

  // --- 派生：态势卡侧 ---
  const targets = computed(() => card.value?.targets ?? []);

  /** 目标身份色（card.targets 原序索引 % 3 循环；队列边框/海图尾迹/矩阵色点/W7 色点同源） */
  const targetColorMap = computed(() => {
    const m = new Map<string, string>();
    targets.value.forEach((t, i) => {
      m.set(t.tid, TARGET_COLORS[i % TARGET_COLORS.length]!);
    });
    return m;
  });

  /** synthesis.target_summaries 按 tid 索引（算子降级时无此键 → 空 Map） */
  const summariesMap = computed(() => {
    const m = new Map<string, InsightApi.TargetSummary>();
    const arr = card.value?.synthesis?.target_summaries;
    if (Array.isArray(arr)) {
      for (const s of arr as InsightApi.TargetSummary[]) {
        if (s?.tid) m.set(s.tid, s);
      }
    }
    return m;
  });

  /** 卡片存在但 synthesis 无 target_summaries（综合算子降级运行） */
  const summariesDegraded = computed(() => {
    if (!card.value) return false;
    return !Array.isArray(card.value.synthesis?.target_summaries);
  });

  /** 焦点回退：点选目标仍在卡内用之，否则回退 threat_index 降序第一名 */
  const effectiveFocusTid = computed(() => {
    const list = targets.value;
    if (list.length === 0) return null;
    if (focusTid.value && list.some((t) => t.tid === focusTid.value)) {
      return focusTid.value;
    }
    return list.toSorted(
      (a, b) => (b.threat_index ?? 0) - (a.threat_index ?? 0),
    )[0]!.tid;
  });

  const focusTarget = computed(
    () => targets.value.find((t) => t.tid === effectiveFocusTid.value) ?? null,
  );
  const focusSummary = computed(
    () =>
      (effectiveFocusTid.value && summariesMap.value.get(effectiveFocusTid.value)) ||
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
    targets,
    targetColorMap,
    scenario,
    summariesMap,
    summariesDegraded,
    // 焦点
    effectiveFocusTid,
    focusTarget,
    focusSummary,
    setFocus,
  };
}
