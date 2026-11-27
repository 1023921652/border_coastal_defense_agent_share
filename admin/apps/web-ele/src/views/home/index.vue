<script lang="ts" setup>
import { computed, ref } from 'vue';

import GlobalStatusBar from './components/GlobalStatusBar.vue';
import HudSeaMap from './components/HudSeaMap.vue';
import HudShellPanel from './components/HudShellPanel.vue';
import IntentWindow from './components/IntentWindow.vue';
import OperatorLogWindow from './components/OperatorLogWindow.vue';
import SupervisorPanel from './components/SupervisorPanel.vue';
import TargetQueue from './components/TargetQueue.vue';
import ThreatWindow from './components/ThreatWindow.vue';
import TraceOverlay from './components/TraceOverlay.vue';
import { useInsightFeed } from './composables/useInsightFeed';

/**
 * AGENT INSIGHT V3 · 多目标智能体分析透视大屏（登录默认落地页）。
 *
 * 布局对齐 V3 原型（三行：顶栏 / 四列主区 / 底栏），根高锚定 vben 内容区
 * 实测高度变量 + 全轨道 clamp 弹性化——任何窗口尺寸页面级不出滚动条，溢出
 * 一律退化为面板内自滚；数据面 useInsightFeed 单聚合接口 1s 轮询，渲染渠道
 * 严格划分：目标队列行身份 ← 航迹窗口实时、W2 ← 意图算子、W3 ← 威胁算子、综合态势+告警 ←
 * 态势卡、W1 ← 研判轮 trace 聚合、海图 tracks ← 仿真推送、W7 ← 算子流水；
 * W4/W5/W6 为壳空态。链路追踪（L1 Trace）全屏覆盖层挂根容器（顶栏按钮打开，组件内
 * 部 5s 轻量轮询 + Esc 关闭，关闭即卸载停止轮询）。
 */
defineOptions({ name: 'HomePage' });

const {
  status,
  tick,
  card,
  tracks,
  operatorLog,
  targets,
  targetColorMap,
  scenario,
  pipeline,
  supervisor,
  targetHistory,
  roundTs,
  intentByTid,
  threatByTid,
  effectiveFocusTid,
  focusTarget,
  focusIntent,
  focusThreat,
  setFocus,
} = useInsightFeed();

const traceOpen = ref(false);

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
            :intent-by-tid="intentByTid"
            :targets="targets"
            :threat-by-tid="threatByTid"
            @select="setFocus"
          />
        </HudShellPanel>
      </div>

      <!-- 列2：W2 意图研判 + W3 威胁评估 -->
      <div class="col">
        <IntentWindow
          :has-round="pipeline !== null"
          :history-map="targetHistory"
          :result="focusIntent"
          :round-ts="roundTs"
          :target="focusTarget"
          :waiting="waitingData"
        />
        <ThreatWindow
          :has-round="pipeline !== null"
          :history-map="targetHistory"
          :result="focusThreat"
          :round-ts="roundTs"
          :target="focusTarget"
          :waiting="waitingData"
        />
      </div>

      <!-- 列3：海图 + W1 主控调度 -->
      <div class="col col--center">
        <HudShellPanel
          title="多目标态势海图"
          :empty="waitingData"
          empty-text="等待数据接入"
        >
          <HudSeaMap
            :color-map="targetColorMap"
            :focus-tid="effectiveFocusTid"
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
          title="主控智能体调度"
          :empty="waitingData"
          empty-text="等待数据接入"
        >
          <SupervisorPanel
            :color-map="targetColorMap"
            :demand-tasks="supervisor.demand_tasks"
            :pipeline="pipeline"
            :targets="targets"
            @select="setFocus"
          />
        </HudShellPanel>
      </div>

      <!-- 列4：W4 知识图谱 / W5 方案推演（壳） -->
      <div class="col">
        <HudShellPanel
          agent="API-KG"
          empty
          id="W4"
          title="知识图谱穿透检索"
          :empty-text="waitingData ? '等待数据接入' : '业务待接入'"
        />
        <HudShellPanel
          agent="方案生成智能体"
          empty
          id="W5"
          title="行动方案并行推演"
          :empty-text="waitingData ? '等待数据接入' : '业务待接入'"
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
        </template>
        <OperatorLogWindow
          :color-map="targetColorMap"
          :focus-tid="effectiveFocusTid"
          :log="operatorLog"
          @select="setFocus"
        />
      </HudShellPanel>
    </div>

    <!-- L1 全链路透视覆盖层（v-if 按需挂载：打开才开始轮询，关闭即卸载） -->
    <TraceOverlay v-if="traceOpen" @close="traceOpen = false" />
  </div>
</template>

<style>
/* 跨窗口共享工具类（scoped 隔离不到，随 CSS 变量挂在根容器命名空间下） */
.insight-root .num {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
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
   比例让位于可用性（矩阵/任务流水各自内部滚动），此时海图 minmax(0,2fr)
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
