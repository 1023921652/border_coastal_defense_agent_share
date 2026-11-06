import { computed, onUnmounted, reactive, ref, watch } from 'vue';

import {
  completeTaskApi,
  fetchSimulationState,
  requestCoaApi,
  startScriptApi,
  stopScriptApi,
  submitReportReviewApi,
  updateCoaApi,
  type SimulationApi,
} from '#/api';

/** 轮询链路状态：idle 首拍未回 | running 正常 | degraded 连续失败降级（2s 慢轮询） */
export type FeedStatus = 'degraded' | 'idle' | 'running';

/** 流水条目（最新在前；P0/P1 上限 30 条、P2 单独上限 10 条） */
export interface TimelineEntry {
  card: SimulationApi.SituationCard;
  /** 本地生成的时间展示 HH:MM:SS */
  time: string;
  /** seq 或 situation_id+generated_at 组合的稳定 key */
  key: string;
}

/** COA 按钮/展示四态 */
export type CoaState = 'done' | 'error' | 'generating' | 'none';

/** 任务终结按钮三态：done 简报已生成（点击=回看）| generating 简报生成中 | none 可终结 */
export type ReportState = 'done' | 'generating' | 'none';

const TIMELINE_MAJOR_MAX = 30;
const TIMELINE_P2_MAX = 10;
const FAIL_THRESHOLD = 3;
const POLL_INTERVAL_MS = 1000;
const POLL_INTERVAL_DEGRADED_MS = 2000;

function isAbortError(e: unknown): boolean {
  return (
    e instanceof Error &&
    (e.name === 'AbortError' || e.name === 'CanceledError')
  );
}

export function useSimulationFeed() {
  // --- 轮询链路 ---
  const status = ref<FeedStatus>('idle');
  const lastUpdatedAt = ref<number | null>(null);

  // --- 剧本状态 ---
  const scriptRunning = ref(false);
  const tick = ref(0);
  const startedAt = ref<null | number>(null);
  const scriptBusy = ref(false);

  // --- 数据面 ---
  /** 单卡槽：最新卡（含 P2）原位替换，无人工关闭 */
  const activeCard = ref<null | SimulationApi.SituationCard>(null);
  /** 锁定快照（lockToggle 锁定时拍的 activeCard 副本；解锁后保留至下次推送） */
  const lockedCard = ref<null | SimulationApi.SituationCard>(null);
  /** 锁定中：displayCard 显 lockedCard，忽略 activeCard 变化 */
  const locked = ref(false);
  /** 解锁后等下次推送的标志：解锁瞬间 displayCard 仍显 lockedCard，
   *  下次 activeCard 变化时清零 → displayCard 切回 activeCard（按需求语义：
   *  解锁不立即跳最新，等下一次推送） */
  const pendingUnlock = ref(false);
  /** 实际呈现的卡片：锁定 / 解锁等待中显 lockedCard，否则显 activeCard */
  const displayCard = computed(() => {
    if (locked.value || pendingUnlock.value) return lockedCard.value;
    return activeCard.value;
  });
  /** 流水（最新在前） */
  const timeline = ref<TimelineEntry[]>([]);
  /** situation_id → 最新方案帧 */
  const coaBySid = reactive<Record<string, SimulationApi.CoaResult>>({});
  const generatingSids = reactive<Record<string, boolean>>({});
  const lastCoaSid = ref<null | string>(null);
  /** 刚回流待弹框的 sid（消费后置回 null，防同帧重复触发） */
  const coaArrivedSid = ref<null | string>(null);

  // --- 任务终结闭环（简报帧） ---
  /** situation_id → 最新任务简报帧 */
  const reportBySid = reactive<Record<string, SimulationApi.ReportResult>>({});
  /** 简报生成中（任务终结已下发，帧未回流） */
  const generatingReportSids = reactive<Record<string, boolean>>({});
  const lastReportSid = ref<null | string>(null);
  /** 刚回流待弹框的简报 sid（消费后置回 null） */
  const reportArrivedSid = ref<null | string>(null);

  let cursor = -1;
  let timer: ReturnType<typeof setInterval> | null = null;
  let abortController: AbortController | null = null;
  let inFlight = false;
  let failCount = 0;
  let lastPollAt = 0;

  /** 方案面板当前展示帧（恒为最新：查看历史方案的入口已删除） */
  const currentCoa = computed(() => {
    const sid = lastCoaSid.value;
    return sid ? (coaBySid[sid] ?? null) : null;
  });
  const currentCoaGenerating = computed(() => {
    const sid = lastCoaSid.value;
    return sid ? Boolean(generatingSids[sid]) : false;
  });
  /** 是否已有可显示的方案帧（error 帧也可查看，按 sid 存在判定） */
  const hasCoa = computed(() => lastCoaSid.value !== null);

  function coaStateFor(sid: string | undefined): CoaState {
    if (!sid) return 'none';
    const frame = coaBySid[sid];
    if (frame) return frame.error ? 'error' : 'done';
    return generatingSids[sid] ? 'generating' : 'none';
  }

  /** 简报面板当前展示帧（恒为最新） */
  const currentReport = computed(() => {
    const sid = lastReportSid.value;
    return sid ? (reportBySid[sid] ?? null) : null;
  });

  function reportStateFor(sid: string | undefined): ReportState {
    if (!sid) return 'none';
    if (reportBySid[sid]) return 'done';
    return generatingReportSids[sid] ? 'generating' : 'none';
  }

  /** 锁定/解锁切换：锁定时快照当前 displayCard；解锁时保留显示等下次推送 */
  function lockToggle() {
    if (locked.value) {
      // 解锁：保留 lockedCard 显示，等下次 activeCard 变化时切换（pendingUnlock 标志）
      locked.value = false;
      pendingUnlock.value = true;
    } else {
      // 锁定：快照当前 displayCard（无卡片时不锁定，调用方应保证按钮 disabled）
      const snap = displayCard.value;
      if (!snap) return;
      lockedCard.value = { ...snap };
      locked.value = true;
    }
  }

  // 解锁后 pendingUnlock 状态下首次 activeCard 变化（推送/流水回看/truncated 重建）
  // → 清标志，displayCard 切回 activeCard
  watch(activeCard, () => {
    if (pendingUnlock.value) pendingUnlock.value = false;
  });

  function handleCard(card: SimulationApi.SituationCard, seqKey: string) {
    const time = (card.generated_at ?? '').slice(11, 19) || '--:--:--';
    timeline.value.unshift({ card, key: seqKey, time });

    // 分级裁剪：P0/P1 合计 30、P2 单独 10（防心跳卡挤掉历史态势），
    // 从列表尾端按类丢弃，保持时间倒序不被打乱
    let majorCount = 0;
    let minorCount = 0;
    const kept: TimelineEntry[] = [];
    for (const e of timeline.value) {
      if (e.card.priority === 'P2') {
        if (minorCount >= TIMELINE_P2_MAX) continue;
        minorCount += 1;
      } else {
        if (majorCount >= TIMELINE_MAJOR_MAX) continue;
        majorCount += 1;
      }
      kept.push(e);
    }
    timeline.value = kept;

    // 单卡槽语义：所有新卡（含 P2）替换内容
    activeCard.value = card;
  }

  function handleCoa(frame: SimulationApi.CoaResult) {
    const sid = String(frame.situation_id ?? '');
    if (!sid) return;
    coaBySid[sid] = frame;
    generatingSids[sid] = false;
    lastCoaSid.value = sid;
    // 新生成帧（admin 按钮 / 值班员对话入口）都自动弹框；override 刷新帧不弹
    //（PUT 提交后用户刚主动关框，重弹打扰）；首拍 coa_by_sid 恢复走合并路径不进此函数
    if (frame.source !== 'override') {
      coaArrivedSid.value = sid;
    }
  }

  function handleReport(frame: SimulationApi.ReportResult) {
    const sid = String(frame.situation_id ?? '');
    if (!sid) return;
    reportBySid[sid] = frame;
    generatingReportSids[sid] = false;
    lastReportSid.value = sid;
    // 新生成帧自动弹简报模态框（当前帧源恒 generate；首拍恢复走合并路径不进此函数）
    reportArrivedSid.value = sid;
  }

  function applyResponse(resp: SimulationApi.SimulationStateResp) {
    scriptRunning.value = resp.running;
    tick.value = resp.tick;
    startedAt.value = resp.started_at;

    // 首拍恢复 / 游标撕裂重放：全量合并；平时只合并本地缺失的 sid——
    // 防每拍给已有 sid 赋新引用（下游 computed/watch 抖动）+ 旧帧误清 generating 态。
    // 已有 sid 的更新走 events 增量回流（handleCoa，cursor 单调必达）
    const first = cursor === -1;
    let mergedLastSid: null | string = null;
    for (const [sid, frame] of Object.entries(resp.coa_by_sid ?? {})) {
      if (first || resp.truncated || !(sid in coaBySid)) {
        coaBySid[sid] = frame;
        generatingSids[sid] = false;
        mergedLastSid = sid;
      }
    }
    // 首拍全量恢复：只补「显示处置方案」可用的最新位，不触发自动弹框
    if (mergedLastSid && !lastCoaSid.value) lastCoaSid.value = mergedLastSid;

    // 简报帧同款合并语义（首拍/truncated 全量，平时只补缺失 sid；不触发弹框）
    let mergedLastReportSid: null | string = null;
    for (const [sid, frame] of Object.entries(resp.report_by_sid ?? {})) {
      if (first || resp.truncated || !(sid in reportBySid)) {
        reportBySid[sid] = frame;
        generatingReportSids[sid] = false;
        mergedLastReportSid = sid;
      }
    }
    if (mergedLastReportSid && !lastReportSid.value) {
      lastReportSid.value = mergedLastReportSid;
    }

    const events = [...(resp.events ?? [])].sort((a, b) => a.seq - b.seq);
    for (const ev of events) {
      const frame = ev.frame;
      if (!frame || typeof frame !== 'object') continue;
      if (frame.type === 'card') {
        const data = (frame as { data?: SimulationApi.SituationCard }).data;
        if (data) handleCard(data, String(ev.seq));
      } else if (frame.type === 'coa_result') {
        handleCoa(frame as SimulationApi.CoaResult);
      } else if (frame.type === 'report_result') {
        handleReport(frame as SimulationApi.ReportResult);
      }
      // 其他帧型向前兼容：忽略
    }
    cursor = resp.next_cursor;

    // 游标撕裂（客户端落后环头）：以服务端最新卡片重建单卡槽（任意优先级）
    if (resp.truncated) {
      const latest = timeline.value[0];
      if (latest) {
        activeCard.value = latest.card;
      }
    }
    lastUpdatedAt.value = Date.now();
  }

  async function poll() {
    if (inFlight) return; // 上一拍未返回，本拍跳过（防重入堆积）
    if (status.value === 'degraded' && Date.now() - lastPollAt < POLL_INTERVAL_DEGRADED_MS) {
      return;
    }
    inFlight = true;
    lastPollAt = Date.now();
    abortController = new AbortController();
    try {
      const resp = await fetchSimulationState(cursor, 100, abortController.signal);
      applyResponse(resp);
      failCount = 0;
      status.value = 'running';
    } catch (e) {
      if (isAbortError(e)) return;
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

  function stopPolling() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
    abortController?.abort();
  }

  /** 流水「显示态势」回看：把历史卡放回单卡槽 */
  function showCardFromTimeline(entry: TimelineEntry) {
    activeCard.value = entry.card;
  }

  async function startScript() {
    scriptBusy.value = true;
    try {
      const r = await startScriptApi();
      scriptRunning.value = r.running;
      tick.value = r.tick;
      startedAt.value = r.started_at;
      void poll();
    } finally {
      scriptBusy.value = false;
    }
  }

  async function stopScript() {
    scriptBusy.value = true;
    try {
      const r = await stopScriptApi();
      scriptRunning.value = r.running;
      tick.value = r.tick;
    } finally {
      scriptBusy.value = false;
    }
  }

  /** 方案生成请求（generating 态本地即时置位；结果帧回流时清除并自动弹框） */
  async function submitCoa(params: SimulationApi.CoaRequestParams) {
    generatingSids[params.situation_id] = true;
    try {
      await requestCoaApi(params);
      void poll();
    } catch (e) {
      generatingSids[params.situation_id] = false;
      throw e;
    }
  }

  /** 指挥员修改后方案回写（PUT 同行覆盖 override 列；帧回流刷新 coaBySid） */
  async function submitCoaOverride(override: SimulationApi.CoaStructuredPlan) {
    const sid = lastCoaSid.value;
    if (!sid) return;
    // 不立即本地应用 override——backend 推帧后下一拍轮询回流覆盖（真相源是 MySQL）
    await updateCoaApi(sid, override);
    void poll();
  }

  /** 任务终结（指控语义 GET 传送态势 id；简报帧回流时清除生成态并自动弹框） */
  async function completeTask(sid: string) {
    generatingReportSids[sid] = true;
    try {
      await completeTaskApi(sid);
      void poll();
    } catch (e) {
      generatingReportSids[sid] = false;
      throw e;
    }
  }

  /** 专家评审提交（逐目标合理性 + 调整意见；落 expert_review 列，无帧回流） */
  async function submitReportReview(
    sid: string,
    params: SimulationApi.ReportReviewParams,
  ) {
    await submitReportReviewApi(sid, params);
  }

  onUnmounted(stopPolling);
  startPolling();

  return {
    // 轮询链路
    lastUpdatedAt,
    pollNow: poll,
    status,
    // 剧本
    scriptBusy,
    scriptRunning,
    startScript,
    startedAt,
    stopScript,
    tick,
    // 数据面
    activeCard,
    coaArrivedSid,
    coaBySid,
    coaStateFor,
    currentCoa,
    currentCoaGenerating,
    displayCard,
    hasCoa,
    locked,
    lockToggle,
    showCardFromTimeline,
    submitCoa,
    submitCoaOverride,
    timeline,
    // 任务终结闭环
    completeTask,
    currentReport,
    reportArrivedSid,
    reportBySid,
    reportStateFor,
    submitReportReview,
  };
}
