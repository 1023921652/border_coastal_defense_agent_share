<script lang="ts" setup>
import { computed } from 'vue';

import { THREAT_LEVELS } from '../constants/insight';

/**
 * V3 左列目标队列：qcard 按（告警加权 + 威胁指数）降序——左侧目标色
 * 边框 + 告警角标 + 定级徽章 + 置信/意图/威胁指数微进度条，点击置焦点。
 *
 * 原型的「阶段文本/任务灯/⚖ 对比」依赖模拟剧本阶段数据（后端无），
 * 按范围裁定不实现；微进度条语义替换为 threat_index（0-1）。
 */
defineOptions({ name: 'TargetQueue' });

const props = defineProps<{
  /** 目标身份色（tid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（行高亮） */
  focusTid?: null | string;
  targets: SimulationApi_CardTarget[];
}>();

const emit = defineEmits<{ select: [tid: string] }>();

type SimulationApi_CardTarget = import('#/api').SimulationApi.CardTarget;

/** 排序权重：告警目标置顶 + 威胁指数降序（原型 alert?100 + score 的真实化） */
const sorted = computed(() =>
  props.targets.toSorted(
    (a, b) =>
      (b.alerts?.length ? 100 : 0) +
      (b.threat_index ?? 0) -
      ((a.alerts?.length ? 100 : 0) + (a.threat_index ?? 0)),
  ),
);

function targetColor(tid: string): string {
  return (
    props.colorMap?.get(tid) ?? 'rgba(0, 229, 255, 0.3)'
  );
}

/** 定级徽章：{文本, 色}——threat_level 四级映射；无威胁数据显「研判中」 */
function grade(t: SimulationApi_CardTarget): { color: string; label: string } {
  const meta = THREAT_LEVELS[t.threat_level ?? ''];
  if (meta) {
    return { color: meta.color, label: t.threat_level_label ?? meta.label };
  }
  return { color: '#7C93B0', label: '研判中' };
}

function fmtConf(v?: number): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? `${Math.round(Math.max(0, Math.min(1, v)) * 100)}%`
    : '--';
}

function fmtIndex(v?: number): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? `${(Math.max(0, Math.min(1, v)) * 100).toFixed(0)}%`
    : '--';
}

function microWidth(v?: number): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? `${Math.max(0, Math.min(1, v)) * 100}%`
    : '0%';
}
</script>

<template>
  <div class="queue">
    <div
      v-for="t in sorted"
      :key="t.tid"
      class="qcard"
      :class="{ focus: t.tid === focusTid }"
      :style="{ borderLeftColor: targetColor(t.tid) }"
      @click="emit('select', t.tid)"
    >
      <span
        v-if="(t.alerts?.length ?? 0) > 0 && t.tid !== focusTid"
        class="alert"
      >
        {{ t.alerts![0] }}
      </span>

      <div class="r1">
        <span class="cd" :style="{ background: targetColor(t.tid) }"></span>
        <span class="tid num">{{ t.tid }}</span>
        <span class="nm">{{ t.name || '--' }}</span>
        <span class="g num" :style="{ color: grade(t).color }">
          {{ grade(t).label }}
        </span>
      </div>

      <div class="r2">
        <span class="conf num">{{ fmtConf(t.intent_confidence) }}</span>
        <span class="stg">{{ t.intent_label || '意图待定' }}</span>
        <div class="mp">
          <i :style="{ width: microWidth(t.threat_index) }"></i>
        </div>
        <span class="idx num" :title="`威胁指数 ${fmtIndex(t.threat_index)}`">
          {{ fmtIndex(t.threat_index) }}
        </span>
      </div>
    </div>
    <p v-if="sorted.length === 0" class="empty">暂无态势目标</p>
  </div>
</template>

<style scoped>
.queue {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.qcard {
  position: relative;
  padding: 8px 10px;
  cursor: pointer;
  background: var(--bg3);
  border: 1px solid rgba(122, 147, 176, 0.22);
  border-left-width: 3px;
  transition:
    background 0.15s ease,
    transform 0.15s ease;
  animation: insight-slidein 0.35s ease;
}

.qcard:hover {
  background: var(--bg4);
  transform: translateX(2px);
}

.qcard.focus {
  background: linear-gradient(120deg, rgba(0, 229, 255, 0.12), var(--bg3));
  border-color: rgba(0, 229, 255, 0.55);
  border-left-color: var(--cyan) !important;
  box-shadow: 0 0 14px rgba(0, 229, 255, 0.22);
}

/* 告警角标（焦点目标自身高亮态让位不叠显） */
.alert {
  position: absolute;
  top: -1px;
  right: -1px;
  max-width: 70%;
  padding: 0 5px;
  overflow: hidden;
  font-size: 9px;
  color: #ffffff;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--red);
  border-radius: 0 2px 0 6px;
  animation: insight-breathe 1.1s ease-in-out infinite;
}

.r1 {
  display: flex;
  gap: 6px;
  align-items: baseline;
  min-width: 0;
}

.cd {
  flex-shrink: 0;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  align-self: center;
}

.tid {
  flex-shrink: 0;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--txt);
}

.nm {
  flex: 1;
  overflow: hidden;
  font-size: 11px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.g {
  flex-shrink: 0;
  margin-left: auto;
  padding: 0 5px;
  font-size: 12px;
  font-weight: 900;
  border: 1px solid currentcolor;
  border-radius: 2px;
}

.r2 {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 5px;
}

.conf {
  flex-shrink: 0;
  font-size: 10px;
  color: var(--txt-dim);
}

.stg {
  flex-shrink: 0;
  max-width: 40%;
  overflow: hidden;
  font-size: 9.5px;
  color: var(--cyan);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mp {
  flex: 1;
  height: 4px;
  background: var(--bg4);
}

.mp i {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, var(--cyan), var(--green));
  transition: width 0.9s cubic-bezier(0.2, 0.8, 0.3, 1);
}

.idx {
  flex-shrink: 0;
  font-size: 10px;
  color: var(--txt-dim);
}

.empty {
  padding: 18px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
