<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, ref, watch } from 'vue';

import {
  ElButton,
  ElMessage,
  ElMessageBox,
  ElSplitter,
  ElSplitterPanel,
} from 'element-plus';

import CoaDialog from './components/CoaDialog.vue';
import CoaRequestDialog from './components/CoaRequestDialog.vue';
import JudgmentTimeline from './components/JudgmentTimeline.vue';
import ReportDialog from './components/ReportDialog.vue';
import SituationPanel from './components/SituationPanel.vue';
import { useSimulationFeed } from './composables/useSimulationFeed';

/**
 * 指控平台仿真页：剧本推航迹（backend app/simulation）→ 研判链推卡 →
 * 上下可拖拽分割的态势/流水面板 + 方案模态框；HTTP 1s 轮询。
 */
defineOptions({ name: 'SimulationPage' });

const feed = useSimulationFeed();

const dialogOpen = ref(false);
const dialogCard = ref<null | SimulationApi.SituationCard>(null);
const submitting = ref(false);

/** 处置方案模态框：生成结果回流（awaiting）自动弹、显示方案/流水回看手动开 */
const coaDialogOpen = ref(false);

/** 方案编辑「任务生成」提交中（与 submitting 互斥的独立锁） */
const overrideSubmitting = ref(false);

/** 方案编辑「下发任务」提交中（按钮 loading 双锁之一） */
const dispatchSubmitting = ref(false);

/** 下发成功后的短暂展示态（按钮置「已下发」，定时复位；无后端下发接口，
 * 刷新重置属本期预期） */
const coaDispatched = ref(false);

/** 任务简报模态框：简报回流（reportArrivedSid）自动弹、footer「查看简报」手动开 */
const reportDialogOpen = ref(false);

/** 简报评审提交中 */
const reviewSubmitting = ref(false);

/** 评审对象（实际下发方案）：内存最新方案帧五键；miss（刷新页面）时
 * ReportDialog 内部按 sid GET 兜底回读（override ?? structured） */
const reportPlan = computed(() => {
  const frame = feed.currentCoa.value;
  if (!frame || frame.error) return null;
  return {
    planText: frame.planText,
    resourceUsage: frame.resourceUsage,
    summary: frame.summary,
    targetPlans: frame.targetPlans,
    timeline: frame.timeline,
  };
});

watch(feed.coaArrivedSid, (sid) => {
  if (!sid) return;
  coaDialogOpen.value = true;
  feed.coaArrivedSid.value = null; // 消费即清，防同帧重复触发
});

watch(feed.reportArrivedTaskId, (tid) => {
  if (!tid) return;
  reportDialogOpen.value = true;
  feed.reportArrivedTaskId.value = null; // 消费即清，防同帧重复触发
});

function formatStart(ts: null | number): string {
  if (!ts) return '--';
  return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false });
}

async function confirmStop() {
  try {
    await ElMessageBox.confirm('确定停止仿真剧本推流？', '停止剧本', {
      confirmButtonText: '停止',
      cancelButtonText: '取消',
      type: 'warning',
    });
  } catch {
    return; // 取消
  }
  await feed.stopScript();
}

/** 态势 footer「生成方案」：以当前显示卡（锁定时为 lockedCard）打开生成确认框 */
function onRequestCoaFromPanel() {
  dialogCard.value = feed.displayCard.value;
  dialogOpen.value = true;
}

async function onSubmitCoa(payload: SimulationApi.CoaRequestParams) {
  submitting.value = true;
  try {
    await feed.submitCoa(payload);
    dialogOpen.value = false;
  } catch {
    // 错误提示已由全局响应拦截器弹出；对话框保持打开可重试
  } finally {
    submitting.value = false;
  }
}

/** 方案编辑「任务生成」：回写修改后方案（override 同行覆盖）；成功关框 */
async function onSubmitCoaOverride(override: SimulationApi.CoaPlanPayload) {
  if (!feed.currentCoa.value) return;
  overrideSubmitting.value = true;
  try {
    await feed.submitCoaOverride(override);
    coaDialogOpen.value = false;
  } catch {
    // 全局响应拦截器弹错；弹框保持打开可重试
  } finally {
    overrideSubmitting.value = false;
  }
}

/** 方案编辑「下发任务」（6.4 任务推送）：若有未保存修改先 PUT override
 * 定稿（复用回写链）→ 本地取号 taskId（1~9999 循环）→ POST /agent/task
 * （backend 按 taskId upsert 落库并回显）→ 提示回显 taskId */
async function onDispatchCoa(
  plan: SimulationApi.CoaPlanPayload,
  dirty: boolean,
) {
  if (!feed.currentCoa.value) return;
  dispatchSubmitting.value = true;
  try {
    if (dirty) await feed.submitCoaOverride(plan);
    const taskId = await feed.pushTask();
    ElMessage.success(`任务已下发（taskId ${taskId ?? '--'}）`);
    coaDispatched.value = true;
    setTimeout(() => {
      coaDispatched.value = false;
    }, 2500);
  } catch {
    // 全局响应拦截器弹错；不提示已下发（可重试）
  } finally {
    dispatchSubmitting.value = false;
  }
}

/** footer「任务终结」：以最近下发 taskId 通知任务执行完成（简报帧回流自动弹框） */
async function onCompleteTaskFromPanel() {
  try {
    await feed.completeTask();
  } catch {
    // 全局响应拦截器弹错（预校验失败 400/404 等）；生成态已复位可重试
  }
}

/** 简报模态框「提交评审」：逐目标合理性 + 调整意见回传（落 expert_review 列）；成功关框 */
async function onSubmitReview(params: SimulationApi.ReportReviewParams) {
  const sid = feed.lastCoaSid.value;
  if (!sid) return;
  reviewSubmitting.value = true;
  try {
    await feed.submitReportReview(sid, params);
    reportDialogOpen.value = false;
  } catch {
    // 全局响应拦截器弹错；弹框保持打开可重试
  } finally {
    reviewSubmitting.value = false;
  }
}
</script>

<template>
  <div
    class="sim-root"
    :class="`threat-${feed.activeCard.value?.synthesis?.globalThreatLevel ?? ''}`"
  >
    <!-- 顶部控制条 -->
    <div class="ctrl">
      <span class="title">指控平台仿真</span>
      <span class="dot" :class="feed.status.value"></span>
      <span class="status-text">
        {{ feed.status.value === 'running' ? '轮询正常' : feed.status.value === 'degraded' ? '链路降级 · 慢速重试' : '首次拉取中' }}
      </span>
      <span class="sep"></span>
      <ElButton
        v-if="!feed.scriptRunning.value"
        type="primary"
        size="small"
        :loading="feed.scriptBusy.value"
        @click="feed.startScript()"
      >
        启动剧本
      </ElButton>
      <template v-else>
        <span class="tick mono">
          第 {{ feed.tick.value }} 拍 · T+{{ feed.tick.value }}s
        </span>
        <span class="start-at mono">起播 {{ formatStart(feed.startedAt.value) }}</span>
        <ElButton
          size="small"
          type="danger"
          plain
          :loading="feed.scriptBusy.value"
          @click="confirmStop"
        >
          停止剧本
        </ElButton>
      </template>
      <!-- 最新方案查看入口（原综合态势 footer 右按钮）：无方案时禁用 -->
      <ElButton
        size="small"
        :disabled="!feed.hasCoa.value"
        @click="coaDialogOpen = true"
      >
        显示处置方案
      </ElButton>
      <!-- 最新任务简报查看入口：无简报时禁用 -->
      <ElButton
        size="small"
        :disabled="!feed.currentReport.value"
        @click="reportDialogOpen = true"
      >
        显示任务简报
      </ElButton>
    </div>

    <!-- 降级横幅：数据冻结不白屏，恢复自动消失 -->
    <div v-if="feed.status.value === 'degraded'" class="degraded-banner">
      数据链路降级：网络异常或服务不可达，正在以 2s 间隔慢速重试，已接收数据保持展示
    </div>

    <!-- 主区：上综合态势 / 下研判流水，中间可拖拽调整占比 -->
    <div class="main">
      <ElSplitter layout="vertical" class="splitter">
        <ElSplitterPanel min="120px" size="50%">
          <SituationPanel
            :card="feed.displayCard.value"
            :coa-state="feed.coaStateFor(feed.displayCard.value?.situationId)"
            :locked="feed.locked.value"
            :report-state="feed.reportState.value"
            @lock-toggle="feed.lockToggle"
            @request-coa="onRequestCoaFromPanel"
            @complete-task="onCompleteTaskFromPanel"
            @view-report="reportDialogOpen = true"
          />
        </ElSplitterPanel>
        <ElSplitterPanel min="120px" size="50%">
          <JudgmentTimeline
            :entries="feed.timeline.value"
            @view-card="feed.showCardFromTimeline"
          />
        </ElSplitterPanel>
      </ElSplitter>
    </div>

    <CoaDialog
      v-model:open="coaDialogOpen"
      :coa="feed.currentCoa.value"
      :dispatched="coaDispatched"
      :dispatching="dispatchSubmitting"
      :generating="feed.currentCoaGenerating.value"
      :submitting="overrideSubmitting"
      @dispatch="onDispatchCoa"
      @submit="onSubmitCoaOverride"
    />

    <CoaRequestDialog
      v-model:open="dialogOpen"
      :card="dialogCard"
      :submitting="submitting"
      @submit="onSubmitCoa"
    />

    <ReportDialog
      v-model:open="reportDialogOpen"
      :plan="reportPlan"
      :report="feed.currentReport.value"
      :sid="feed.lastCoaSid.value"
      :submitting="reviewSubmitting"
      @submit="onSubmitReview"
    />
  </div>
</template>

<style scoped>
.sim-root {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
  padding: 12px;
  background: var(--el-bg-color-page);
  border-radius: 8px;
}

.ctrl {
  display: flex;
  gap: 12px;
  align-items: center;
  flex: none;
  padding: 10px 14px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}

.title {
  font-size: 15px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  letter-spacing: 3px;
}

.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.dot.running {
  background: var(--el-color-success);
  box-shadow: 0 0 6px
    color-mix(in srgb, var(--el-color-success) 70%, transparent);
}

.dot.degraded {
  background: var(--el-color-danger);
  box-shadow: 0 0 6px
    color-mix(in srgb, var(--el-color-danger) 70%, transparent);
}

.dot.idle {
  background: var(--el-text-color-secondary);
}

.status-text {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.sep {
  flex: 1;
}

.tick {
  font-size: 13px;
  color: var(--el-color-primary);
}

.start-at {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.degraded-banner {
  flex: none;
  padding: 8px 14px;
  font-size: 12px;
  color: var(--el-color-warning);
  background: color-mix(in srgb, var(--el-color-warning) 10%, transparent);
  border: 1px solid
    color-mix(in srgb, var(--el-color-warning) 40%, transparent);
  border-radius: 8px;
}

.main {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

.splitter {
  height: 100%;
}

/* 隐藏分隔条视觉线（保留拖拽热区与功能） */
.splitter :deep(.el-splitter-bar__dragger::after),
.splitter :deep(.el-splitter-bar__dragger::before) {
  background-color: transparent;
}

/* 面板间留缝：相邻 pane 各让 6px，露出页面背景 */
.splitter :deep(.el-splitter-panel:first-child) {
  padding-bottom: 6px;
}

.splitter :deep(.el-splitter-panel:last-child) {
  padding-top: 6px;
}

.mono {
  font-family: 'Consolas', monospace;
}

/* severe/high 整页背景告警闪烁（0.83Hz 低于光敏安全阈值；只动
   background-color 与 inset 阴影——无重排，子面板不透明背景不受影响；
   priority P0/P1 三档已随 V1.0 契约退役，等级语义改 globalThreatLevel） */
.sim-root.threat-severe {
  animation: page-flash-severe 1.2s ease-in-out infinite;
}

.sim-root.threat-high {
  animation: page-flash-high 1.2s ease-in-out infinite;
}

@keyframes page-flash-severe {
  0%,
  100% {
    background-color: var(--el-bg-color-page);
    box-shadow: none;
  }

  50% {
    background-color: color-mix(
      in srgb,
      var(--el-color-danger) 18%,
      var(--el-bg-color-page)
    );
    box-shadow: inset 0 0 140px
      color-mix(in srgb, var(--el-color-danger) 28%, transparent);
  }
}

@keyframes page-flash-high {
  0%,
  100% {
    background-color: var(--el-bg-color-page);
    box-shadow: none;
  }

  50% {
    background-color: color-mix(
      in srgb,
      var(--el-color-warning) 15%,
      var(--el-bg-color-page)
    );
    box-shadow: inset 0 0 140px
      color-mix(in srgb, var(--el-color-warning) 22%, transparent);
  }
}

/* 无障碍降级：系统「减少动态效果」时停止脉动，保留静态着色级别提示 */
@media (prefers-reduced-motion: reduce) {
  .sim-root.threat-severe {
    animation: none;
    background-color: color-mix(
      in srgb,
      var(--el-color-danger) 10%,
      var(--el-bg-color-page)
    );
  }

  .sim-root.threat-high {
    animation: none;
    background-color: color-mix(
      in srgb,
      var(--el-color-warning) 8%,
      var(--el-bg-color-page)
    );
  }
}
</style>
