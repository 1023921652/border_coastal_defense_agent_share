<script lang="ts" setup>
import { computed } from 'vue';

import { THREAT_LEVELS, typeLabelOf } from '../constants/insight';

/**
 * V3 左列目标队列（数据渠道严格划分）：行身份 ← 航迹窗口目标
 * （track_registry 实时，含友方——新目标秒级出现不等研判，友方行显
 * 「友方 · 不参与研判」专态）；意图/威胁列 ← 最新研判轮对应算子输出
 * 叠加（无研判数据显「意图待定」/「--」）；排序 ← 威胁算子
 * threat_index 降序（友方无值垫底）。告警红标已移除（告警归综合态势
 * 顶栏 ticker）。
 */
defineOptions({ name: 'TargetQueue' });

const props = defineProps<{
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（行高亮） */
  focusTid?: null | string;
  /** 意图研判算子输出（uuid → IntentSpanOut；缺席=待研判） */
  intentByTid?: Map<string, InsightApi_IntentSpanOut>;
  /** 航迹窗口目标（身份基座） */
  targets: InsightApi_WindowTarget[];
  /** 威胁评估算子输出（uuid → ThreatSpanOut；缺席=待研判） */
  threatByTid?: Map<string, InsightApi_ThreatSpanOut>;
}>();

const emit = defineEmits<{ select: [uuid: string] }>();

type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_IntentSpanOut = import('#/api').InsightApi.IntentSpanOut;
type InsightApi_ThreatSpanOut = import('#/api').InsightApi.ThreatSpanOut;

interface Row {
  color: string;
  conf: string;
  friendly: boolean;
  grade: { color: string; label: string };
  indexPct: string;
  intentLabel: string;
  isFocus: boolean;
  microWidth: string;
  typeLabel: string;
  uuid: string;
}

const rows = computed<Row[]>(() => {
  const sorted = props.targets.toSorted((a, b) => {
    const ta = props.threatByTid?.get(a.uuid)?.threat?.threatIndex ?? 0;
    const tb = props.threatByTid?.get(b.uuid)?.threat?.threatIndex ?? 0;
    return tb - ta;
  });
  return sorted.map((t) => {
    const intent = props.intentByTid?.get(t.uuid)?.intent;
    const threat = props.threatByTid?.get(t.uuid)?.threat;
    const meta = THREAT_LEVELS[threat?.threatLevel ?? ''];
    const idx = threat?.threatIndex;
    // 友方目标：入窗参与显示（海图绿圈+尾迹）但永不研判——专态占位，
    // 防误导性的「研判中/意图待定」（threatIndex 无值排序天然垫底）
    const friendly = t.iff === 'friendly';
    return {
      color: props.colorMap?.get(t.uuid) ?? 'rgba(0, 229, 255, 0.3)',
      conf: fmtConf(intent?.confidence),
      friendly,
      grade: friendly
        ? { color: '#2ECC71', label: '友方' }
        : meta
          ? { color: meta.color, label: threat?.levelLabel ?? meta.label }
          : { color: '#7C93B0', label: '研判中' },
      indexPct: fmtIndex(idx),
      intentLabel: friendly
        ? '友方 · 不参与研判'
        : intent?.primaryLabel || '意图待定',
      isFocus: t.uuid === props.focusTid,
      microWidth: microWidth(idx),
      typeLabel: typeLabelOf(t),
      uuid: t.uuid,
    };
  });
});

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
      v-for="t in rows"
      :key="t.uuid"
      class="qcard"
      :class="{ focus: t.isFocus }"
      :style="{ borderLeftColor: t.color }"
      @click="emit('select', t.uuid)"
    >
      <div class="r1">
        <span class="cd" :style="{ background: t.color }"></span>
        <span class="tid num">{{ t.uuid }}</span>
        <span class="nm">{{ t.typeLabel }}</span>
        <span class="g num" :style="{ color: t.grade.color }">
          {{ t.grade.label }}
        </span>
      </div>

      <div class="r2">
        <span class="conf num">{{ t.conf }}</span>
        <span class="stg">{{ t.intentLabel }}</span>
        <div class="mp">
          <i :style="{ width: t.microWidth }"></i>
        </div>
        <span class="idx num" :title="`威胁指数 ${t.indexPct}`">
          {{ t.indexPct }}
        </span>
      </div>
    </div>
    <p v-if="rows.length === 0" class="empty">暂无态势目标</p>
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
