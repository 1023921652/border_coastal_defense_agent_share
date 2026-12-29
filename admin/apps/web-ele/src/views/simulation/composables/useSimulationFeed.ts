import { computed, onUnmounted, reactive, ref, watch } from 'vue';

import {
  completeTaskApi,
  fetchSimulationState,
  postCoaTaskApi,
  requestCoaApi,
  startScriptApi,
  stopScriptApi,
  submitReportReviewApi,
  type SimulationApi,
} from '#/api';

/** 轮询链路状态：idle 首拍未回 | running 正常 | degraded 连续失败降级（2s 慢轮询） */
export type FeedStatus = 'degraded' | 'idle' | 'running';

/** 流水条目（最新在前；统一上限 30 条——priority 三档已随 V1.0 契约删除） */
export interface TimelineEntry {
  card: SimulationApi.SituationCard;
  /** 本地生成的时间展示 HH:MM:SS */
  time: string;
  /** seq 稳定 key */
  key: string;
}

/** COA 按钮/展示四态 */
export type CoaState = 'done' | 'error' | 'generating' | 'none';

/** 任务终结按钮三态：done 简报已生成（点击=回看）| generating 简报生成中 | none 可终结（未下发过任务） */
export type ReportState = 'done' | 'generating' | 'none';

const TIMELINE_MAX = 30;
const FAIL_THRESHOLD = 3;
const POLL_INTERVAL_MS = 1000;
const POLL_INTERVAL_DEGRADED_MS = 2000;
/** 简报生成超时兜底：task-complete 恒返 {ok} 后简报帧经轮询回流，若
 * backend 生成失败且 error 帧推送亦失败（帧永不回流），按钮将永久停在
 * 生成中——超时复位生成态让「任务终结」可重试（接口幂等：生成中重复
 * 请求 backend 静默跳过，重试安全） */
const REPORT_GEN_TIMEOUT_MS = 180_000;

/** ok 非 true 防御分支的哨兵文案（视图层凭此识别本地 throw 并兜底
 *  toast——axios 错误已由全局拦截器弹错，本地 throw 无提示） */
export const TASK_COMPLETE_REJECTED_MSG = '任务终结请求未被受理';
/** 本地任务号计数器 key（1~9999 循环；taskId 由指控侧生成——admin 模拟指控） */
const TASK_ID_SEQ_KEY = 'sim-task-id-seq';

function isAbortError(e: unknown): boolean {
  return (
    e instanceof Error &&
    (e.name === 'AbortError' || e.name === 'CanceledError')
  );
}

/** 本地取号：localStorage 计数器 1~9999 循环 */
function nextTaskId(): string {
  const prev = Number(localStorage.getItem(TASK_ID_SEQ_KEY) ?? '0');
  const seq = prev >= 9999 ? 1 : prev + 1;
  localStorage.setItem(TASK_ID_SEQ_KEY, String(seq));
  return String(seq);
}

/** 本地帧时刻（YYYY-MM-DD HH:MM:SS，与服务端收帧盖章格式一致——
 * coa-post 不再回环推帧，本地写帧时自盖 createTime） */
function formatBjTime(d: Date): string {
  const pad2 = (n: number) => String(n).padStart(2, '0');
  return (
    `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ` +
    `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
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
  /** 单卡槽：最新卡原位替换，无人工关闭 */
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
  /** situationId → 最新方案帧 */
  const coaBySid = reactive<Record<string, SimulationApi.CoaResult>>({});
  const generatingSids = reactive<Record<string, boolean>>({});
  const lastCoaSid = ref<null | string>(null);
  /** 刚回流待弹框的 sid（消费后置回 null，防同帧重复触发） */
  const coaArrivedSid = ref<null | string>(null);

  // --- 任务链闭环（下发任务 → 任务终结 → 简报帧；均按 taskId 索引） ---
  /** 最近下发任务的 taskId（本地取号、POST /agent/coa-post 落库；任务终结按键） */
  const lastTaskId = ref<null | string>(null);
  /** taskId → 最新任务简报帧 */
  const reportByTaskId = reactive<Record<string, SimulationApi.ReportResult>>(
    {},
  );
  /** 简报生成中（任务终结已下发，帧未回流） */
  const generatingReportTasks = reactive<Record<string, boolean>>({});
  /** 刚回流待弹框的简报 taskId（消费后置回 null） */
  const reportArrivedTaskId = ref<null | string>(null);
  /** 简报生成超时兜底定时器（taskId → timer；帧回流/异常/组件卸载三路清理，
   *  见 REPORT_GEN_TIMEOUT_MS 注释） */
  const reportGenTimers = new Map<string, ReturnType<typeof setTimeout>>();

  function clearReportGenTimer(tid: string) {
    const t = reportGenTimers.get(tid);
    if (t) {
      clearTimeout(t);
      reportGenTimers.delete(tid);
    }
  }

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

  /** 简报面板当前展示帧（恒最新任务） */
  const currentReport = computed(() => {
    const tid = lastTaskId.value;
    return tid ? (reportByTaskId[tid] ?? null) : null;
  });

  /** 任务终结按钮三态（按最近下发任务） */
  const reportState = computed<ReportState>(() => {
    const tid = lastTaskId.value;
    if (!tid) return 'none';
    if (reportByTaskId[tid]) return 'done';
    return generatingReportTasks[tid] ? 'generating' : 'none';
  });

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
    // createTime 为 `YYYY-MM-DD HH:MM:SS`，slice(11,19) 取 HH:MM:SS
    const time = (card.createTime ?? '').slice(11, 19) || '--:--:--';
    timeline.value.unshift({ card, key: seqKey, time });
    // 统一 30 条上限（priority 分档已随契约删除），保时间倒序
    if (timeline.value.length > TIMELINE_MAX) {
      timeline.value = timeline.value.slice(0, TIMELINE_MAX);
    }

    // 单卡槽语义：所有新卡替换内容
    activeCard.value = card;
  }

  function handleCoa(frame: SimulationApi.CoaResult, silent = false) {
    const sid = String(frame.situationId ?? '');
    if (!sid) return;
    coaBySid[sid] = frame;
    generatingSids[sid] = false;
    lastCoaSid.value = sid;
    // silent=首拍 events 重放的存量帧（刷新恢复不是新事件，弹框留给会话期间
    // 真正的新到达帧，回看走按钮）；coa-post 本地写帧也走 silent（用户刚在
    // 编辑框主动确认，重弹打扰）
    if (!silent) {
      coaArrivedSid.value = sid;
    }
  }

  function handleReport(frame: SimulationApi.ReportResult, silent = false) {
    const tid = String(frame.taskId ?? '');
    if (!tid) return;
    reportByTaskId[tid] = frame;
    generatingReportTasks[tid] = false;
    clearReportGenTimer(tid);
    // 新生成帧自动弹简报模态框；silent=首拍重放帧不弹（与 handleCoa 同口径）
    if (!silent) {
      reportArrivedTaskId.value = tid;
    }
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

    // 简报帧同款合并语义（taskId 键；首拍/truncated 全量，平时只补缺失；不触发弹框）
    let mergedLastTaskId: null | string = null;
    for (const [tid, frame] of Object.entries(resp.report_by_sid ?? {})) {
      if (first || resp.truncated || !(tid in reportByTaskId)) {
        reportByTaskId[tid] = frame;
        generatingReportTasks[tid] = false;
        mergedLastTaskId = tid;
      }
    }
    if (mergedLastTaskId && !lastTaskId.value) {
      lastTaskId.value = mergedLastTaskId;
    }

    const events = [...(resp.events ?? [])].sort((a, b) => a.seq - b.seq);
    for (const ev of events) {
      const frame = ev.frame;
      if (!frame || typeof frame !== 'object') continue;
      if (frame.type === 'card') {
        const data = (frame as { data?: SimulationApi.SituationCard }).data;
        if (data) handleCard(data, String(ev.seq));
      } else if (frame.type === 'coa_result') {
        // 首拍重放的存量帧静默（刷新浏览器不重复弹框，truncated 重放不受影响）
        handleCoa(frame as SimulationApi.CoaResult, first);
      } else if (frame.type === 'report_result') {
        handleReport(frame as SimulationApi.ReportResult, first);
      }
      // 其他帧型向前兼容：忽略
    }
    cursor = resp.next_cursor;

    // 游标撕裂（客户端落后环头）：以服务端最新卡片重建单卡槽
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
      const resp = await fetchSimulationState(
        cursor,
        100,
        abortController.signal,
      );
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
    // 卸载清场：残留超时定时器不再触碰已卸载的响应式状态
    for (const t of reportGenTimers.values()) clearTimeout(t);
    reportGenTimers.clear();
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

  /** 方案生成请求（generating 态按当前展示卡 situationId 即时置位；
   * 结果帧回流时清除并自动弹框） */
  async function submitCoa(params: SimulationApi.CoaRequestParams) {
    const sid = displayCard.value?.situationId;
    if (!sid) return;
    generatingSids[sid] = true;
    try {
      await requestCoaApi(params);
      void poll();
    } catch (e) {
      generatingSids[sid] = false;
      throw e;
    }
  }

  /**
   * 指控下发任务（6.4 coa-post）：编辑定稿方案 → 本地取号 taskId（1~9999
   * 循环）→ POST /agent/coa-post（backend 落卡行 task_id + override，不再
   * 回环推帧）→ 本地写定稿帧刷新大屏方案面板（silent 不重弹框）→ taskId
   * 供任务终结（task-complete?taskId=）。
   */
  async function postCoaTask(
    plan: SimulationApi.CoaPlanPayload,
  ): Promise<null | string> {
    const sid = plan.situationId ?? lastCoaSid.value;
    if (!sid) return null;
    const taskId = nextTaskId();
    await postCoaTaskApi({
      headline: plan.headline ?? '',
      situationId: sid,
      targetPlans: plan.targetPlans ?? [],
      taskId,
    });
    lastTaskId.value = taskId;
    // 大屏刷新：本地构造定稿帧写 coaBySid（backend 6.4 修订后不再回环推帧；
    // silent——用户刚确认编辑不重弹框；首拍合并语义 !(sid in coaBySid)
    // 保证轮询旧帧不覆盖本地新帧）
    handleCoa(
      {
        type: 'coa_result',
        situationId: sid,
        headline: plan.headline ?? '',
        targetPlans: plan.targetPlans ?? [],
        createTime: formatBjTime(new Date()),
      },
      true,
    );
    void poll();
    return taskId;
  }

  /** 任务终结（GET task-complete?taskId=；正常恒返 {ok:true}（信封已由
   *  拦截器解包）——非 ok 防御性按失败处理；简报帧回流清生成态并自动弹框；
   *  帧永不回流（生成与 error 帧推送双失败）由 180s 超时兜底复位可重试） */
  async function completeTask() {
    const tid = lastTaskId.value;
    if (!tid) return;
    generatingReportTasks[tid] = true;
    reportGenTimers.set(
      tid,
      setTimeout(() => {
        reportGenTimers.delete(tid);
        if (generatingReportTasks[tid]) {
          generatingReportTasks[tid] = false;
        }
      }, REPORT_GEN_TIMEOUT_MS),
    );
    try {
      const r = await completeTaskApi(tid);
      if (!r?.ok) {
        // 端点契约恒 ok（失败路径直接抛走拦截器弹错）；此分支仅防契约漂移
        throw new Error(TASK_COMPLETE_REJECTED_MSG);
      }
      void poll();
    } catch (e) {
      clearReportGenTimer(tid);
      generatingReportTasks[tid] = false;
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
    lastCoaSid,
    lastTaskId,
    locked,
    lockToggle,
    postCoaTask,
    showCardFromTimeline,
    submitCoa,
    timeline,
    // 任务链闭环
    completeTask,
    currentReport,
    reportArrivedTaskId,
    reportByTaskId,
    reportState,
    submitReportReview,
  };
}
