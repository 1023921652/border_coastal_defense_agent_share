<script lang="ts" setup>
import { computed, ref } from 'vue';

import GlobalStatusBar from './components/GlobalStatusBar.vue';
import CoaWindow from './components/CoaWindow.vue';
import HudSeaMap from './components/HudSeaMap.vue';
import HudShellPanel from './components/HudShellPanel.vue';
import IntentWindow from './components/IntentWindow.vue';
import LockButton from './components/LockButton.vue';
import OperatorLogWindow from './components/OperatorLogWindow.vue';
import SupervisorPanel from './components/SupervisorPanel.vue';
import TargetQueue from './components/TargetQueue.vue';
import ThreatWindow from './components/ThreatWindow.vue';
import TraceOverlay from './components/TraceOverlay.vue';
import { type TraceLocate, useInsightFeed } from './composables/useInsightFeed';

/**
 * AGENT INSIGHT V3 · 多目标智能体分析透视大屏（登录默认落地页）。
 *
 * 布局对齐 V3 原型（三行：顶栏 / 四列主区 / 底栏），根高锚定 vben 内容区
 * 实测高度变量 + 全轨道 clamp 弹性化——任何窗口尺寸页面级不出滚动条，溢出
 * 一律退化为面板内自滚；数据面 useInsightFeed 单聚合接口 1s 轮询，渲染渠道
 * 严格划分：目标队列行身份 ← 航迹窗口实时、W2 ← 意图算子、W3 ← 威胁算子、综合态势+告警 ←
 * 态势卡、W1 ← 研判轮 trace 聚合、海图 tracks ← 仿真推送、W5 ← 方案帧（coa_by_sid）、
 * W7 ← 算子流水；W4/W6 为壳空态。链路追踪（L1 Trace）全屏覆盖层挂根容器（顶栏按钮打开，组件内
 * 部 5s 轻量轮询 + Esc 关闭，关闭即卸载停止轮询）。
 *
 * 「1+N」混排：目标队列恒驻全队列态势；海图/W2/W3/W5/W7 标题栏锁按钮把
 * 当前全局焦点钉进该窗口（lockedTids），焦点再切不影响被锁窗口——未锁
 * 窗口随 effectiveFocusTid，逐窗有效目标由 resolvedTids 统一解析。
 */
defineOptions({ name: 'HomePage' });

const {
  status,
  tick,
  card,
  coa,
  tracks,
  operatorLog,
  targets,
  targetColorMap,
  scenario,
  pipeline,
  supervisor,
  targetHistory,
  intentByTid,
  lastIntentByTid,
  lastThreatByTid,
  lastThreatIndexByTid,
  stageStatesByTid,
  effectiveFocusTid,
  setFocus,
  lockedTids,
  toggleLock,
  resolvedTids,
  targetById,
} = useInsightFeed();

const traceOpen = ref(false);

// --- 链路追踪定位（W1/W2/W3/W7「查看」按钮 → 覆盖层按 spanId/轮锚/
//     iface+ts 解析目标链路与 span 自动选中滚动——每次点击构造新对象
//     引用，TraceOverlay 引用判重消费不重复触发） ---
const locateReq = ref<null | TraceLocate>(null);

function openTrace(loc: TraceLocate) {
  locateReq.value = loc;
  traceOpen.value = true;
}

// --- 逐窗口有效目标组装（W2/W3：锁定值优先，未锁随全局焦点） ---
function tidOf(win: 'w2' | 'w3'): null | string {
  return resolvedTids.value[win];
}

const w2Target = computed(
  () => targetById.value.get(tidOf('w2') ?? '') ?? null,
);
// W2/W3 结果 ← 末次已知输出持久表（跨轮持久——轮切空窗保持上次结果；
// roundTs 取条目快照，头部时刻恒与所显示结果同轮）
const w2Entry = computed(
  () => (tidOf('w2') && lastIntentByTid.value.get(tidOf('w2')!)) || null,
);
const w2Intent = computed(() => w2Entry.value?.out ?? null);
const w3Target = computed(
  () => targetById.value.get(tidOf('w3') ?? '') ?? null,
);
const w3Entry = computed(
  () => (tidOf('w3') && lastThreatByTid.value.get(tidOf('w3')!)) || null,
);
const w3Threat = computed(() => w3Entry.value?.out ?? null);

/** 无目标等待态（航迹窗口空=剧本未跑/停推）：全页面板统一盖
 *  「等待数据接入」空态层（复用 HudShellPanel empty 机制），目标
 *  入窗即自动恢复——页面布局壳保持不变 */
const waitingData = computed(() => targets.value.length === 0);
</script>

<template>
  <div class="insight-root">
    <GlobalStatusBar
      :card="card"
      :status="status"
      :waiting="waitingData"
      @open-trace="traceOpen = true"
    />

    <div class="main">
      <!-- 列1：目标队列 -->
      <div class="col col--queue">
        <HudShellPanel
          title="目标队列"
          :empty="waitingData"
          empty-text="等待数据接入"
        >
          <TargetQueue
            :color-map="targetColorMap"
            :focus-tid="effectiveFocusTid"
            :last-threat-index-by-tid="lastThreatIndexByTid"
            :locked-tids="lockedTids"
            :round-key="pipeline?.trace_id ?? ''"
            :stage-states-by-tid="stageStatesByTid"
            :targets="targets"
            @select="setFocus"
          />
        </HudShellPanel>
      </div>

      <!-- 列2：W2 意图研判 + W3 威胁评估（锁定值优先，未锁随全局焦点） -->
      <div class="col">
        <IntentWindow
          :has-round="pipeline !== null"
          :history-map="targetHistory"
          :lock-tid="lockedTids.w2"
          :locked="lockedTids.w2 !== null"
          :result="w2Intent"
          :round-ts="w2Entry?.roundTs ?? null"
          :target="w2Target"
          :waiting="waitingData"
          @inspect="openTrace"
          @toggle-lock="toggleLock('w2')"
        />
        <ThreatWindow
          :has-round="pipeline !== null"
          :history-map="targetHistory"
          :lock-tid="lockedTids.w3"
          :locked="lockedTids.w3 !== null"
          :result="w3Threat"
          :round-ts="w3Entry?.roundTs ?? null"
          :target="w3Target"
          :waiting="waitingData"
          @inspect="openTrace"
          @toggle-lock="toggleLock('w3')"
        />
      </div>

      <!-- 列3：海图（锁定=高亮钉住） + W1 主控调度（不加锁，全队列研判矩阵） -->
      <div class="col col--center">
        <HudShellPanel
          title="多目标态势海图"
          :empty="waitingData"
          empty-text="等待数据接入"
        >
          <template #header-extra>
            <LockButton
              :disabled="waitingData"
              :lock-tid="lockedTids.map"
              :locked="lockedTids.map !== null"
              @toggle="toggleLock('map')"
            />
          </template>
          <HudSeaMap
            :color-map="targetColorMap"
            :focus-tid="resolvedTids.map"
            :intent-by-tid="intentByTid"
            :scenario="scenario"
            :tick="tick"
            :tracks="tracks"
            @select="setFocus"
          />
        </HudShellPanel>
        <HudShellPanel
          agent="Supervisor"
          id="W1"
          title="主控调度智能体"
          :empty="waitingData"
          empty-text="等待数据接入"
        >
          <SupervisorPanel
            :color-map="targetColorMap"
            :demand-tasks="supervisor.demand_tasks"
            :pipeline="pipeline"
            :stage-states-by-tid="stageStatesByTid"
            :targets="targets"
            @inspect="openTrace"
            @select="setFocus"
          />
        </HudShellPanel>
      </div>

      <!-- 列4：W4 知识图谱（壳） / W5 方案并行推演 -->
      <div class="col">
        <HudShellPanel
          agent="API-KG"
          empty
          id="W4"
          title="知识图谱穿透检索"
          :empty-text="waitingData ? '等待数据接入' : '业务待接入'"
        />
        <CoaWindow
          :frames="coa"
          :lock-tid="lockedTids.w5"
          :locked="lockedTids.w5 !== null"
          :waiting="waitingData"
          @toggle-lock="toggleLock('w5')"
        />
      </div>
    </div>

    <div class="footer">
      <HudShellPanel
        agent="监控智能体"
        empty
        id="W6"
        title="执行监控 · 时空孪生比对"
        :empty-text="waitingData ? '等待数据接入' : '业务待接入'"
      />
      <HudShellPanel
        agent="API 网关"
        id="W7"
        title="智能体数据访问监控"
        :empty="waitingData"
        empty-text="等待数据接入"
      >
        <template #header-extra>
          <span class="lamp lamp--run"></span>
          <span>只读 · 全程审计</span>
          <LockButton
            :disabled="waitingData"
            :lock-tid="lockedTids.w7"
            :locked="lockedTids.w7 !== null"
            @toggle="toggleLock('w7')"
          />
        </template>
        <OperatorLogWindow
          :color-map="targetColorMap"
          :focus-tid="resolvedTids.w7"
          :lock-tid="lockedTids.w7"
          :log="operatorLog"
          @inspect="openTrace"
          @select="setFocus"
        />
      </HudShellPanel>
    </div>

    <!-- L1 全链路透视覆盖层（v-if 按需挂载：打开才开始轮询，关闭即卸载；
         focusTid 接线=焦点目标过滤器可用；locate=四窗口「查看」定位请求） -->
    <TraceOverlay
      v-if="traceOpen"
      :focus-tid="effectiveFocusTid"
      :locate="locateReq"
      @close="traceOpen = false"
    />
  </div>
</template>

<style>
/* 跨窗口共享工具类（scoped 隔离不到，随 CSS 变量挂在根容器命名空间下） */
.insight-root .num {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}

/* 链路「查看」按钮（W1/W2/W3/W7 条目行尾共用，青色系同锁按钮——点击
   跳链路追踪定位对应 span JSON） */
.insight-root .lk-view {
  display: inline-flex;
  flex-shrink: 0;
  gap: 2px;
  align-items: center;
  justify-content: center;
  padding: 0 4px;
  font-size: 9px;
  letter-spacing: 1px;
  color: var(--cyan);
  cursor: pointer;
  background: rgba(0, 229, 255, 0.06);
  border: 1px solid rgba(0, 229, 255, 0.35);
  border-radius: 2px;
  transition:
    background 0.15s ease,
    box-shadow 0.15s ease;
}

.insight-root .lk-view:hover {
  background: rgba(0, 229, 255, 0.18);
  box-shadow: 0 0 8px rgba(0, 229, 255, 0.3);
}

.insight-root .lk-view svg {
  width: 9px;
  height: 9px;
}

.insight-root .lk-view i {
  font-style: normal;
  font-weight: 700;
}

.insight-root .lamp {
  display: inline-block;
  flex-shrink: 0;
  width: 8px;
  height: 8px;
  background: #39507a;
  border-radius: 50%;
}

.insight-root .lamp--run {
  background: var(--cyan);
  animation: insight-breathe 1.6s ease-in-out infinite;
}

.insight-root .lamp--done {
  background: var(--green);
}

.insight-root .lamp--wait {
  background: var(--orange);
  animation: insight-breathe 1.2s ease-in-out infinite;
}

/* 全页滚动条统一为 W3（HudShellPanel p-body）4px 青色样式：webkit 伪元素
   无法跨 scoped 组件下发，挂根容器命名空间统一覆盖（含 TraceOverlay /
   JsonTreeView / SupervisorPanel / OperatorLogWindow 内部滚动容器）；
   Firefox 走标准 scrollbar-width/color 等效细条 */
.insight-root ::-webkit-scrollbar {
  width: 4px;
  height: 4px;
}

.insight-root ::-webkit-scrollbar-thumb {
  background: var(--cyan-dim);
}

.insight-root ::-webkit-scrollbar-track {
  background: transparent;
}

/* Firefox 等效（scrollbar-width 不继承，须逐元素下发；scrollbar-color
   随之一并置齐） */
.insight-root * {
  scrollbar-width: thin;
  scrollbar-color: var(--cyan-dim) transparent;
}

@keyframes insight-breathe {
  50% {
    opacity: 0.35;
  }
}

@keyframes insight-slidein {
  from {
    opacity: 0;
    transform: translateX(-14px);
  }
}

@keyframes insight-fadein {
  from {
    opacity: 0;
  }
}

/* 队列研判进度条流光扫描（TargetQueue .prog.is-run 消费） */
@keyframes insight-prog-flow {
  from {
    background-position: 0% 0;
  }

  to {
    background-position: -200% 0;
  }
}
</style>

<style scoped>
.insight-root {
  /* V3 原型配色 token（组件样式统一 var() 引用） */
  --bg0: #070b14;
  --bg1: #0a0e1a;
  --bg2: #0d1526;
  --bg3: #101b30;
  --bg4: #16233d;
  --cyan: #00e5ff;
  --cyan-dim: rgba(0, 229, 255, 0.25);
  --cyan-faint: rgba(0, 229, 255, 0.08);
  --purple: #a55bea;
  --purple-deep: #8e44ad;
  --orange: #ff9f43;
  --red: #ff4757;
  --green: #2ecc71;
  --txt: #d8e6f5;
  --txt-dim: #7c93b0;
  --txt-faint: #4a5f7d;
  --mono: 'Consolas', 'Courier New', monospace;

  position: relative;
  display: grid;
  /* 底栏弹性：常规 21dvh≈199~216px，矮窗降至 120px 下限（W7 表格内部滚动） */
  grid-template-rows: 56px minmax(0, 1fr) clamp(120px, 21dvh, 216px);
  gap: 8px;
  box-sizing: border-box;
  padding: 8px;
  /* vben 布局链高度断裂（vben-layout 根 min-h-full 高度随内容增长，main 无
     min-height:0），height:100% 退化为内容高度 → 矮视口下 html 出垂直滚动条。
     改锚内容区运行时实测高度变量（use-layout-style ResizeObserver 写入 :root，
     = 100dvh - header 50 - tabbar 38 - padding 0）；变量缺席（首帧未写入）
     时 fallback 数值版等价公式兜底。根容器锁进视口后，一切溢出由各面板
     内部 overflow 兜底，页面级永不出现滚动条 */
  height: var(--vben-content-height, calc(100dvh - 88px));
  border-radius: 8px;
  overflow: hidden;
  font-size: 13px;
  color: var(--txt);
  background: var(--bg1);
}

/* 四列 clamp 弹性：大视口封顶于 V3 原型宽（252/322），窄窗按 dvw 降档至
   下限（200/230，合计 ~712px），中心列 minmax(0,1fr) 吃掉全部剩余/收缩 */
.main {
  display: grid;
  grid-template-columns:
    clamp(200px, 16dvw, 252px)
    clamp(230px, 19dvw, 322px)
    minmax(0, 1fr)
    clamp(230px, 19dvw, 322px);
  gap: 8px;
  min-height: 0;
}

.col {
  display: grid;
  grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  min-height: 0;
}

/* 目标队列独占整列（显式 minmax(0,1fr) 防单行 auto 被卡片内容撑破） */
.col--queue {
  grid-template-rows: minmax(0, 1fr);
}

/* 中心列垂向 2:1：海图占 2、主控调度占 1。W1 保 180px 下限——极矮窗下
   比例让位于可用性（W1 内容全展开由面板壳整滚），此时海图 minmax(0,2fr)
   相应收缩；常规窗口严格 2:1 */
.col--center {
  grid-template-rows: minmax(0, 2fr) minmax(180px, 1fr);
}

.footer {
  display: grid;
  grid-template-columns: 1.2fr 1fr;
  gap: 8px;
  min-height: 0;
}
</style>
