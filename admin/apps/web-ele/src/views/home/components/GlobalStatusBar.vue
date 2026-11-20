<script lang="ts" setup>
import type { FeedStatus } from '../composables/useInsightFeed';

import { computed, onMounted, onUnmounted, ref } from 'vue';

import { THREAT_LEVELS } from '../constants/insight';

/**
 * V3 顶栏：平台标识 + 焦点行（焦点目标/目标数/tick）+ 最新态势摘要
 * （全局威胁等级徽章/headline/生成时刻 createTime）+ L1 TRACE 入口 +
 * 轮询状态灯 + 实时时钟（priority 徽章已随 V1.0 契约删除）。
 *
 * 原型的六阶段条/人工门禁灯为纯模拟回放特性（后端无对应数据），按范围
 * 裁定不实现；L1 全链路视图改为 TraceOverlay 全屏覆盖（按钮打开）。
 */
defineOptions({ name: 'GlobalStatusBar' });

const props = defineProps<{
  card: null | SimulationApi_SituationCard;
  focusTid?: null | string;
  running?: boolean;
  status: FeedStatus;
  tick?: number;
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

const generatedTime = computed(
  () => (props.card?.createTime ?? '').slice(11, 19) || '--:--:--',
);

/** 综合态势告警汇聚（渠道划分：全局 alerts 在前 + 逐目标 alerts 保序去重） */
const alertList = computed<string[]>(() => {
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

/** 全局威胁等级徽章（色随四级；数据缺席青色占位） */
const levelBadge = computed(() => {
  const level = props.card?.synthesis?.globalThreatLevel ?? '';
  const meta = THREAT_LEVELS[level];
  return {
    color: meta?.color ?? '#00E5FF',
    label: props.card?.synthesis?.globalLevelLabel ?? meta?.label ?? '--',
  };
});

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
});
</script>

<template>
  <header class="top">
    <div class="logo">
      <b>边海防指控平台</b>
      <span>AGENT INSIGHT · 智能体分析透视</span>
    </div>

    <div class="taskid num">
      焦点 <b>{{ focusTid ?? '--' }}</b> ·
      <span>{{ card?.targets?.length ?? 0 }} 目标 · tick <b>{{ tick ?? 0 }}</b></span>
    </div>

    <div class="situation">
      <template v-if="card">
        <span
          class="badge"
          :style="{ borderColor: levelBadge.color, color: levelBadge.color }"
        >
          {{ levelBadge.label }}
        </span>
        <span class="headline" :title="card.headline">{{ card.headline }}</span>
        <span
          v-if="alertList.length > 0"
          class="alert-ticker"
          :title="alertList.join('\n')"
        >
          <i class="alert-ticker__icon">⚠</i>
          <span class="alert-ticker__text">{{ alertList[0] }}</span>
          <b v-if="alertList.length > 1" class="alert-ticker__count num">
            +{{ alertList.length - 1 }}
          </b>
        </span>
        <span class="gentime num">{{ generatedTime }}</span>
      </template>
      <span v-else class="waiting">等待态势推送…</span>
    </div>

    <div class="meta">
      <button class="trace-btn" type="button" @click="emit('open-trace')">
        L1 TRACE
      </button>
      <span
        class="lamp"
        :class="{ 'lamp--pulse': statusMeta.pulse }"
        :style="{ background: statusMeta.color }"
      ></span>
      <span class="meta__text">{{ statusMeta.label }}</span>
      <span class="meta__tick num">
        剧本 {{ running ? '运行' : '停止' }}
      </span>
    </div>

    <div class="clock num">{{ clock }}</div>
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
  flex-shrink: 0;
  flex-direction: column;
  line-height: 1.25;
}

.logo b {
  font-size: 16px;
  letter-spacing: 2px;
  color: #ffffff;
}

.logo span {
  font-size: 10.5px;
  letter-spacing: 3px;
  color: var(--cyan);
}

.taskid {
  flex-shrink: 0;
  font-size: 11.5px;
  color: var(--txt-dim);
}

.taskid b {
  color: var(--orange);
}

.situation {
  display: flex;
  flex: 1;
  gap: 10px;
  align-items: center;
  min-width: 0;
}

.badge {
  flex-shrink: 0;
  padding: 1px 8px;
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 1px;
  border: 1px solid;
  border-radius: 2px;
}

.badge--level {
  border-color: rgba(165, 91, 234, 0.6);
  color: var(--purple);
}

.headline {
  overflow: hidden;
  font-size: 13px;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gentime {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--txt-dim);
}

/* 综合态势告警 ticker（无告警时不渲染、不占位） */
.alert-ticker {
  display: flex;
  flex-shrink: 0;
  gap: 5px;
  align-items: center;
  max-width: 30%;
  padding: 1px 8px;
  background: rgba(255, 71, 87, 0.1);
  border: 1px solid rgba(255, 71, 87, 0.45);
  border-radius: 2px;
}

.alert-ticker__icon {
  flex-shrink: 0;
  font-size: 11px;
  font-style: normal;
  color: #ff4757;
}

.alert-ticker__text {
  overflow: hidden;
  font-size: 11.5px;
  color: #ff6b78;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.alert-ticker__count {
  flex-shrink: 0;
  padding: 0 4px;
  font-size: 10px;
  font-weight: 700;
  color: #ffb3ba;
  background: rgba(255, 71, 87, 0.22);
  border-radius: 2px;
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
  padding: 2px 10px;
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

.meta__tick {
  font-size: 11px;
  color: var(--txt-faint);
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
