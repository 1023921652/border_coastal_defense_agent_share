<script lang="ts" setup>
import { computed } from 'vue';

import {
  IFF_COLORS,
  IFF_LABELS,
  THREAT_LEVELS,
  typeLabelOf,
} from '../constants/insight';

/**
 * V3 左列目标队列（数据渠道严格划分）：行身份 ← 航迹窗口目标
 * （track_registry 实时，含友方——新目标秒级出现不等研判，友方行显
 * 「友方目标不参与研判」专态）；右上角敌我徽章 ← iff（敌方/友方/未知，
 * 与 W2/W3 身份行同源色板）；排序 ← 末次已知威胁指数降序（卡源跨轮
 * 持久排序键——轮切换不归零防整列跳位，友方/新目标无值垫底）；行尾
 * 研判结果双 tag ← lastVerdictByTid（卡源逐目标最新研判：意图 label +
 * 威胁定级/指数，威胁色与 W3 定级同源 THREAT_LEVELS）。
 * 意图/威胁明细列已移除（明细由 W2/W3 服务焦点目标），告警红标已移除
 * （告警归综合态势顶栏 ticker）。
 */
defineOptions({ name: 'TargetQueue' });

const props = defineProps<{
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（行高亮） */
  focusTid?: null | string;
  /** 逐窗口锁定目标（win → uuid；行上显示锁定标记——恒显全量语义不变） */
  lockedTids?: Record<string, null | string>;
  /** 航迹窗口目标（身份基座） */
  targets: InsightApi_WindowTarget[];
  /** 末次已知威胁指数（uuid → 0~1，卡源跨轮持久排序键；友方/新目标无值垫底） */
  lastThreatIndexByTid?: Map<string, number>;
  /** 逐目标最新研判结果（卡源；行尾意图/威胁双 tag 数据源） */
  verdictByTid?: Map<string, InsightApi_TargetHistoryItem>;
}>();

const emit = defineEmits<{ select: [uuid: string] }>();

type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_TargetHistoryItem =
  import('#/api').InsightApi.TargetHistoryItem;

interface Row {
  color: string;
  /** 友方专态（不参与研判，行尾固定文案） */
  friendly: boolean;
  iff: { color: string; label: string };
  isFocus: boolean;
  lockCount: number;
  /** 行尾研判结果（null 且非友方=「待研判」灰占位） */
  verdict: null | {
    intentConfidence: null | string;
    intentLabel: null | string;
    threatColor: string;
    threatIdx: string;
    threatLabel: string;
  };
  typeLabel: string;
  uuid: string;
}

const rows = computed<Row[]>(() => {
  const sorted = props.targets.toSorted((a, b) => {
    const ta = props.lastThreatIndexByTid?.get(a.uuid) ?? 0;
    const tb = props.lastThreatIndexByTid?.get(b.uuid) ?? 0;
    return tb - ta;
  });
  return sorted.map((t) => {
    const v = props.verdictByTid?.get(t.uuid) ?? null;
    return {
      color: props.colorMap?.get(t.uuid) ?? 'rgba(0, 229, 255, 0.3)',
      // 敌我徽章（右上角）：iff 枚举缺席/非法值兜底「未知」橙
      iff: {
        color: IFF_COLORS[t.iff ?? ''] ?? '#FF9F43',
        label: IFF_LABELS[t.iff ?? ''] ?? '未知',
      },
      isFocus: t.uuid === props.focusTid,
      friendly: t.iff === 'friendly',
      lockCount: Object.values(props.lockedTids ?? {}).filter(
        (tid) => tid === t.uuid,
      ).length,
      verdict:
        t.iff === 'friendly' || !v
          ? null
          : {
              intentConfidence:
                typeof v.intentConfidence === 'number' &&
                Number.isFinite(v.intentConfidence)
                  ? v.intentConfidence.toFixed(2)
                  : null,
              intentLabel: v.intentLabel ?? null,
              threatColor:
                THREAT_LEVELS[v.threatLevel ?? '']?.color ?? '#7C93B0',
              threatIdx:
                typeof v.threatIndex === 'number' &&
                Number.isFinite(v.threatIndex)
                  ? v.threatIndex.toFixed(2)
                  : '--',
              threatLabel:
                v.threatLevelLabel ??
                THREAT_LEVELS[v.threatLevel ?? '']?.label ??
                '--',
            },
      typeLabel: typeLabelOf(t),
      uuid: t.uuid,
    };
  });
});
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
        <span
          v-if="t.lockCount > 0"
          class="lk"
          :title="`被 ${t.lockCount} 个窗口锁定`"
        >
          <svg
            fill="none"
            stroke="currentColor"
            stroke-linecap="round"
            stroke-width="2.4"
            viewBox="0 0 24 24"
          >
            <rect height="9" rx="2" width="14" x="5" y="11"></rect>
            <path d="M8.5 11V7a3.5 3.5 0 0 1 7 0v4"></path>
          </svg>
          <i class="num">×{{ t.lockCount }}</i>
        </span>
        <span class="iff num" :style="{ color: t.iff.color }">
          {{ t.iff.label }}
        </span>
      </div>

      <!-- 行尾研判结果（卡源：意图 label + 威胁定级/指数，色与 W3 定级同源；
           友方显专态文案，无研判数据灰占位「待研判」） -->
      <div class="r3">
        <template v-if="t.verdict">
          <span class="vtag vtag--intent">
            {{ t.verdict.intentLabel ?? '待研判' }}
            <i v-if="t.verdict.intentConfidence" class="num">
              {{ t.verdict.intentConfidence }}
            </i>
          </span>
          <span
            class="vtag"
            :style="{
              color: t.verdict.threatColor,
              borderColor: t.verdict.threatColor,
            }"
          >
            {{ t.verdict.threatLabel }}
            <i class="num">{{ t.verdict.threatIdx }}</i>
          </span>
        </template>
        <span v-else-if="t.friendly" class="r3__skip">友方目标不参与研判</span>
        <span v-else class="r3__skip">待研判</span>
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

/* 敌我徽章（右上角）：iff 三值描边徽章（友绿/敌红/未知橙，W2/W3 同源） */
.iff {
  flex-shrink: 0;
  margin-left: auto;
  padding: 0 5px;
  font-size: 12px;
  font-weight: 900;
  border: 1px solid currentcolor;
  border-radius: 2px;
}

/* 锁定标记：该目标被 N 个窗口锁定（1+N 混排状态可见性，青色系同锁按钮） */
.lk {
  display: inline-flex;
  flex-shrink: 0;
  gap: 1px;
  align-items: center;
  color: var(--cyan);
}

.lk svg {
  width: 9px;
  height: 9px;
}

.lk i {
  font-size: 9px;
  font-style: normal;
  font-weight: 700;
}

/* 研判结果行：意图/威胁双 tag（威胁色随定级四档，与 W3 定级大字同源；
   友方/无数据走灰文案占位） */
.r3 {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-top: 5px;
  min-height: 16px;
}

.r3__skip {
  flex: 1;
  font-size: 9.5px;
  color: var(--txt-faint);
}

.vtag {
  display: inline-flex;
  flex-shrink: 0;
  gap: 3px;
  align-items: baseline;
  padding: 0 5px;
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.5px;
  border: 1px solid;
  border-radius: 2px;
}

/* 意图 tag 青色系定色（卡源 intentLabel 已中文）；margin 与 .r3 gap
   叠加拉开与威胁 tag 的视觉间距 */
.vtag--intent {
  margin-right: 6px;
  max-width: 60%;
  overflow: hidden;
  color: rgba(0, 229, 255, 0.85);
  border-color: rgba(0, 229, 255, 0.4);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vtag i {
  font-size: 9px;
  font-style: normal;
  font-weight: 400;
  opacity: 0.85;
}

.empty {
  padding: 18px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
