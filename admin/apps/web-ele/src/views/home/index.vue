<script lang="ts" setup>
import { ref } from 'vue';

import GlobalStatusBar from './components/GlobalStatusBar.vue';
import HudSeaMap from './components/HudSeaMap.vue';
import HudShellPanel from './components/HudShellPanel.vue';
import IntentWindow from './components/IntentWindow.vue';
import OperatorLogWindow from './components/OperatorLogWindow.vue';
import SupervisorPanel from './components/SupervisorPanel.vue';
import TargetQueue from './components/TargetQueue.vue';
import ThreatMatrix from './components/ThreatMatrix.vue';
import ThreatWindow from './components/ThreatWindow.vue';
import TraceOverlay from './components/TraceOverlay.vue';
import { useInsightFeed } from './composables/useInsightFeed';

/**
 * AGENT INSIGHT V3 · 多目标智能体分析透视大屏（登录默认落地页）。
 *
 * 布局严格对齐 V3 原型：三行（56px 顶栏 / 四列主区 / 216px 底栏）；数据面
 * useInsightFeed 单聚合接口 1s 轮询，渲染渠道严格划分：目标队列/威胁矩阵
 * 行身份 ← 航迹窗口实时、W2 ← 意图算子、W3 ← 威胁算子、综合态势+告警 ←
 * 态势卡、W1 ← 研判轮 trace 聚合、海图 tracks ← 仿真推送、W7 ← 算子流水；
 * W4/W5/W6 为壳空态。L1 Trace 全屏覆盖层挂根容器（顶栏按钮打开，组件内
 * 部 5s 轻量轮询 + Esc 关闭，关闭即卸载停止轮询）。
 */
defineOptions({ name: 'HomePage' });

const {
  status,
  running,
  tick,
  card,
  tracks,
  operatorLog,
  targets,
  targetColorMap,
  scenario,
  pipeline,
  supervisor,
  roundTs,
  intentByTid,
  threatByTid,
  effectiveFocusTid,
  focusIntent,
  focusThreat,
  focusFeatures,
  setFocus,
} = useInsightFeed();

const traceOpen = ref(false);
</script>

<template>
  <div class="insight-root">
    <GlobalStatusBar
      :card="card"
      :focus-tid="effectiveFocusTid"
      :running="running"
      :status="status"
      :tick="tick"
      @open-trace="traceOpen = true"
    />

    <div class="main">
      <!-- 列1：目标队列 + 威胁矩阵 -->
      <div class="col col--queue">
        <HudShellPanel title="目标队列">
          <TargetQueue
            :color-map="targetColorMap"
            :focus-tid="effectiveFocusTid"
            :intent-by-tid="intentByTid"
            :targets="targets"
            :threat-by-tid="threatByTid"
            @select="setFocus"
          />
        </HudShellPanel>
        <HudShellPanel title="威胁矩阵 · 目标×因子热力">
          <ThreatMatrix
            :color-map="targetColorMap"
            :focus-tid="effectiveFocusTid"
            :targets="targets"
            :threat-by-tid="threatByTid"
            @select="setFocus"
          />
        </HudShellPanel>
      </div>

      <!-- 列2：W2 意图识别 + W3 威胁评估 -->
      <div class="col">
        <IntentWindow
          :has-round="pipeline !== null"
          :result="focusIntent"
          :round-ts="roundTs"
        />
        <ThreatWindow
          :features="focusFeatures"
          :has-round="pipeline !== null"
          :result="focusThreat"
          :round-ts="roundTs"
        />
      </div>

      <!-- 列3：海图 + W1 主控调度 -->
      <div class="col col--center">
        <HudShellPanel title="多目标态势海图">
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
        <HudShellPanel agent="Supervisor" id="W1" title="主控智能体调度">
          <SupervisorPanel
            :broadcasts="supervisor.broadcasts"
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
        <HudShellPanel agent="API-KG" empty id="W4" title="知识图谱穿透检索" />
        <HudShellPanel
          agent="方案生成智能体"
          empty
          id="W5"
          title="行动方案并行推演"
        />
      </div>
    </div>

    <div class="footer">
      <HudShellPanel
        agent="监控智能体"
        empty
        id="W6"
        title="执行监控 · 时空孪生比对"
      />
      <HudShellPanel agent="API 网关" id="W7" title="智能体数据访问监控">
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
  grid-template-rows: 56px minmax(0, 1fr) 216px;
  gap: 8px;
  box-sizing: border-box;
  padding: 8px;
  /* 常规间距卡片（对齐 views/simulation 布局范式）：vben 内容区默认 padding
     之内，深色 HUD 呈圆角卡片落于页面底色；height:100% 依赖 main 确定高度 */
  height: 100%;
  border-radius: 8px;
  overflow: hidden;
  font-size: 13px;
  color: var(--txt);
  background: var(--bg1);
}

.main {
  display: grid;
  grid-template-columns: 252px 322px minmax(0, 1fr) 322px;
  gap: 8px;
  min-height: 0;
}

.col {
  display: grid;
  grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  min-height: 0;
}

.col--queue {
  grid-template-rows: minmax(0, 1fr) 172px;
}

/* W1 面板：纵向堆叠（统计条+矩阵+播报+垂直任务流水）需 ~340px，海图相应压缩 */
.col--center {
  grid-template-rows: minmax(0, 1fr) 340px;
}

.footer {
  display: grid;
  grid-template-columns: 1.2fr 1fr;
  gap: 8px;
  min-height: 0;
}

@media (max-width: 1600px) {
  .main {
    grid-template-columns: 225px 290px minmax(0, 1fr) 290px;
  }
}
</style>
