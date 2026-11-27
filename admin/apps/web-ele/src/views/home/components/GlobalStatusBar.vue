<script lang="ts" setup>
import type { FeedStatus } from '../composables/useInsightFeed';

import { computed, onMounted, onUnmounted, ref, watch } from 'vue';

/**
 * V3 顶栏：平台标识 + 综合态势告警上下轮播（态势徽章/headline/焦点行/
 * 剧本标签已按展示裁定删除）+ 链路追踪入口 + 轮询状态灯 + 实时时钟。
 *
 * 原型的六阶段条/人工门禁灯为纯模拟回放特性（后端无对应数据），按范围
 * 裁定不实现；L1 全链路视图改为 TraceOverlay 全屏覆盖（按钮打开）。
 */
defineOptions({ name: 'GlobalStatusBar' });

const props = defineProps<{
  card: null | SimulationApi_SituationCard;
  status: FeedStatus;
  /** 航迹窗口无目标——不显示旧态势卡遗留告警（等待数据接入语义） */
  waiting?: boolean;
}>();

const emit = defineEmits<{ 'open-trace': [] }>();

/** 仅本文件需要的最小类型引用（避免循环依赖，类型直取 api 层） */
type SimulationApi_SituationCard = import('#/api').SimulationApi.SituationCard;

const statusMeta = computed(() => {
  switch (props.status) {
    case 'degraded': {
      return { color: '#FF9F43', label: '链路降级', pulse: false };
    }
    case 'running': {
      return { color: '#00E5FF', label: '实时', pulse: true };
    }
    default: {
      return { color: 'rgba(122,147,176,0.6)', label: '连接中', pulse: false };
    }
  }
});

/** 综合态势告警汇聚（渠道划分：全局 alerts 在前 + 逐目标 alerts 保序去重；
 *  无目标时返回空——card 仍是最后一张旧卡，防旧告警在等待期残留轮播） */
const alertList = computed<string[]>(() => {
  if (props.waiting) return [];
  const synthesis = props.card?.synthesis;
  const raw: string[] = [];
  const globalAlerts = synthesis?.alerts;
  if (Array.isArray(globalAlerts)) raw.push(...globalAlerts);
  const summaries = synthesis?.targetSummaries;
  if (Array.isArray(summaries)) {
    for (const s of summaries) {
      if (Array.isArray(s?.alerts)) raw.push(...s.alerts);
    }
  }
  return [...new Set(raw.filter((a) => typeof a === 'string' && a))];
});

// --- 告警上下轮播 ---
const ALERT_ROTATE_MS = 4000;
const alertIndex = ref(0);
let tickerTimer: null | ReturnType<typeof setInterval> = null;

/** 分级告警前缀 → 播报色（对齐算子 synthesis.py 告警四类文案前缀；
 *  空域/海域事件、持续监视无级别前缀 → 平台青色中性提示色） */
const ALERT_COLORS: Record<string, string> = {
  '红色告警：': '#FF4755',
  '橙色告警：': '#FF9F43',
  '黄色告警：': '#FECA57',
};

function alertColor(text: string): string {
  for (const [prefix, color] of Object.entries(ALERT_COLORS)) {
    if (text.startsWith(prefix)) return color;
  }
  return '#00E5FF';
}

/** 告警列表内容变化：重置到首条 + 重建定时器（单条静止不轮播；旧定时器
 *  必须清理，防列表更新后残留定时器推越界索引/错拍）。
 *  watch source 用内容键而非数组引用：1s 轮询每秒给 card 赋新引用，
 *  computed 重算返回新数组引用（内容相同）——直接 watch 会让浅比较
 *  恒不等、每秒重置索引重建定时器，轮播永远停在第一条。NUL 分隔
 *  防 ['ab','c'] 与 ['a','bc'] 拼接歧义 */
watch(
  () => alertList.value.join('\u0000'),
  () => {
    alertIndex.value = 0;
    if (tickerTimer) clearInterval(tickerTimer);
    const list = alertList.value;
    tickerTimer =
      list.length > 1
        ? setInterval(() => {
            // 取模天然防越界（列表并发变化的过渡帧兜底）
            alertIndex.value = (alertIndex.value + 1) % list.length;
          }, ALERT_ROTATE_MS)
        : null;
  },
);

/** 本地实时时钟（HH:MM:SS，每秒刷新） */
const clock = ref('--:--:--');
function fmtClock(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
let clockTimer: null | ReturnType<typeof setInterval> = null;
onMounted(() => {
  clock.value = fmtClock(new Date());
  clockTimer = setInterval(() => {
    clock.value = fmtClock(new Date());
  }, 1000);
});
onUnmounted(() => {
  if (clockTimer) clearInterval(clockTimer);
  if (tickerTimer) clearInterval(tickerTimer);
});
</script>

<template>
  <header class="top">
    <div class="logo">
      <b>智能体透视平台</b>
    </div>

    <div class="situation">
      <template v-if="card && !waiting">
        <span
          v-if="alertList.length > 0"
          class="alert-ticker"
          :title="alertList.join('\n')"
        >
          <Transition name="ticker-slide" mode="out-in">
            <span :key="alertIndex" class="alert-ticker__row">
              <i
                class="alert-ticker__icon"
                :style="{ color: alertColor(alertList[alertIndex] ?? '') }"
                >⚠</i
              >
              <span
                class="alert-ticker__text"
                :style="{ color: alertColor(alertList[alertIndex] ?? '') }"
              >
                {{ alertList[alertIndex] }}
              </span>
              <b
                v-if="alertList.length > 1"
                class="alert-ticker__count num"
                :style="{ color: alertColor(alertList[alertIndex] ?? '') }"
              >
                {{ alertIndex + 1 }}/{{ alertList.length }}
              </b>
            </span>
          </Transition>
        </span>
        <span v-else class="no-alert">✓ 当前无告警</span>
      </template>
      <span v-else class="waiting">等待态势推送…</span>
    </div>

    <div class="top__right">
      <div class="meta">
        <button class="trace-btn" type="button" @click="emit('open-trace')">
          链路追踪
        </button>
        <span
          class="lamp"
          :class="{ 'lamp--pulse': statusMeta.pulse }"
          :style="{ background: statusMeta.color }"
        ></span>
        <span class="meta__text">{{ statusMeta.label }}</span>
      </div>

      <div class="clock num">{{ clock }}</div>
    </div>
  </header>
</template>

<style scoped>
.top {
  display: flex;
  flex-shrink: 0;
  gap: 14px;
  align-items: center;
  padding: 0 16px;
  font-size: 13px;
  color: var(--txt);
  background: linear-gradient(90deg, var(--bg3), var(--bg2));
  border: 1px solid var(--cyan-dim);
}

.logo {
  display: flex;
  /* 左右两区等宽弹性（flex-basis 0 对称）：中段 situation 锚定页面几何中心 */
  flex: 1 1 0;
  flex-direction: column;
  line-height: 1.25;
}

.logo b {
  font-size: 16px;
  letter-spacing: 2px;
  color: #ffffff;
}

.situation {
  display: flex;
  /* 内容自适应宽（原 flex:1 吃满剩余空间）——由左右等宽区精确安置在页面中心；
   * 空间紧张时优先收缩（min-width:0 + 内部 ellipsis 兜底） */
  flex: 0 1 auto;
  gap: 10px;
  align-items: center;
  justify-content: center;
  min-width: 0;
}

/* 右侧组（meta + clock 归组）：与左区 logo 等宽弹性，内容右对齐 */
.top__right {
  display: flex;
  flex: 1 1 0;
  gap: 14px;
  align-items: center;
  justify-content: flex-end;
}

/* 综合态势告警上下翻转轮播外框（无底纯文字大字播报，独占态势区居中；
 *  perspective 供翻牌单元 rotateX 立体感；组内居中，长文本挤压 ellipsis
 *  防挤两侧） */
.alert-ticker {
  display: flex;
  flex: 0 1 auto;
  align-items: center;
  justify-content: center;
  min-width: 0;
  overflow: hidden;
  perspective: 400px;
}

/* 翻牌单元：图标+文字+计数一行整体翻转（Transition :key 挂本元素）——
 *  min-width: 0 解除 flex 子收缩钳制，保长文本 ellipsis 链 */
.alert-ticker__row {
  display: flex;
  gap: 6px;
  align-items: center;
  min-width: 0;
}

/* 颜色唯一来源走 alertColor()（按告警级别前缀动态着色） */
.alert-ticker__icon {
  flex-shrink: 0;
  font-size: 14px;
  font-style: normal;
}

.alert-ticker__text {
  overflow: hidden;
  font-size: 16px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.alert-ticker__count {
  flex-shrink: 0;
  padding: 0 4px;
  font-size: 11px;
  font-weight: 700;
}

/* 告警轮播上下翻转过渡（绕横轴翻牌：新条从底边翻入、旧条向上翻出） */
.ticker-slide-enter-active,
.ticker-slide-leave-active {
  transition:
    transform 0.4s ease,
    opacity 0.4s ease;
}

.ticker-slide-enter-from {
  transform: rotateX(90deg);
  opacity: 0;
}

.ticker-slide-leave-to {
  transform: rotateX(-90deg);
  opacity: 0;
}

/* 态势正常安全态占位（与红色告警播报同位互斥，风格统一无边框） */
.no-alert {
  flex-shrink: 0;
  padding: 1px 8px;
  font-size: 13px;
  letter-spacing: 1px;
  color: #2ed573;
  background: rgba(46, 213, 115, 0.08);
}

.waiting {
  font-size: 12px;
  letter-spacing: 2px;
  color: var(--txt-faint);
}

.meta {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
}

.trace-btn {
  padding: 6px 10px;
  font-family: var(--mono);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 2px;
  color: var(--purple);
  cursor: pointer;
  background: rgba(165, 91, 234, 0.08);
  border: 1px solid rgba(165, 91, 234, 0.45);
  border-radius: 2px;
  transition: all 0.2s;
}

.trace-btn:hover {
  color: #c99bf5;
  background: rgba(165, 91, 234, 0.18);
  box-shadow: 0 0 8px rgba(165, 91, 234, 0.35);
}

.lamp {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.lamp--pulse {
  animation: lamp-pulse 1.6s ease-in-out infinite;
}

.meta__text {
  font-size: 12px;
  color: var(--txt-dim);
}

.clock {
  flex-shrink: 0;
  font-size: 15px;
  color: var(--cyan);
  text-shadow: 0 0 10px rgba(0, 229, 255, 0.6);
}

@keyframes lamp-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(0, 229, 255, 0.5);
  }

  50% {
    box-shadow: 0 0 8px 2px rgba(0, 229, 255, 0.45);
  }
}
</style>
