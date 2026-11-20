<script lang="ts" setup>
import { computed } from 'vue';

import { THREAT_LEVELS } from '../constants/insight';

/**
 * V3 左下威胁矩阵（数据源=威胁评估算子 evaluate_threat span 输出）：
 * 行 = 航迹窗口目标按威胁算子 threat_index 降序；列 = criteria 四因子
 * 中文键（热力值/指数/定级全部来自威胁算子）；身份行（tid/色点）来自
 * 窗口目标；点击行首切焦点。
 */
defineOptions({ name: 'ThreatMatrix' });

const props = defineProps<{
  colorMap?: Map<string, string>;
  focusTid?: null | string;
  /** 航迹窗口目标（身份基座） */
  targets: InsightApi_WindowTarget[];
  /** 威胁评估算子输出（uuid → ThreatSpanOut；缺席=待研判灰底） */
  threatByTid: Map<string, InsightApi_ThreatSpanOut>;
}>();

const emit = defineEmits<{ select: [uuid: string] }>();

type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_ThreatSpanOut = import('#/api').InsightApi.ThreatSpanOut;

/** 兜底因子列（operator 固定四因子；实际以数据键序为准） */
const FALLBACK_FACTORS = ['目标能力', '意图威胁', '时空紧迫', '要地价值'];

const factorKeys = computed(() => {
  for (const v of props.threatByTid.values()) {
    const keys = Object.keys(v.threat?.criteria ?? {});
    if (keys.length > 0) return keys;
  }
  return FALLBACK_FACTORS;
});

/** 列模板随因子键数自适应（64px 行首 + N 因子 + 34px 定级） */
const gridCols = computed(
  () => `64px repeat(${factorKeys.value.length}, minmax(0, 1fr)) 34px`,
);

interface Row {
  color: string;
  factors: Array<number | undefined>;
  grade: { color: string; label: string };
  isFocus: boolean;
  name: string;
  uuid: string;
}

/** 行 = 窗口目标按威胁算子指数降序；因子值缺失/非数 → undefined（灰底 --） */
const rows = computed<Row[]>(() => {
  const sorted = props.targets.toSorted((a, b) => {
    const ta = props.threatByTid.get(a.uuid)?.threat?.threatIndex ?? 0;
    const tb = props.threatByTid.get(b.uuid)?.threat?.threatIndex ?? 0;
    return tb - ta;
  });
  return sorted.map((t) => {
    const threat = props.threatByTid.get(t.uuid)?.threat;
    const meta = THREAT_LEVELS[threat?.threatLevel ?? ''];
    return {
      color: props.colorMap?.get(t.uuid) ?? '#7C93B0',
      factors: factorKeys.value.map((k) => {
        const v = threat?.criteria?.[k];
        return typeof v === 'number' && Number.isFinite(v)
          ? Math.max(0, Math.min(1, v))
          : undefined;
      }),
      grade: meta
        ? { color: meta.color, label: threat?.levelLabel ?? meta.label }
        : { color: '#7C93B0', label: '--' },
      isFocus: t.uuid === props.focusTid,
      name: t.uuid,
      uuid: t.uuid,
    };
  });
});

function cellBg(v: number | undefined): string {
  return v === undefined ? 'rgba(122, 147, 176, 0.12)' : `rgba(255, 159, 67, ${v * 0.75})`;
}

function cellText(v: number | undefined): string {
  return v === undefined ? '--' : String(Math.round(v * 100));
}
</script>

<template>
  <div class="tm">
    <div
      class="tm-grid"
      :style="{ gridTemplateColumns: gridCols }"
    >
      <span class="h">目标</span>
      <span v-for="k in factorKeys" :key="k" class="h" :title="k">{{ k }}</span>
      <span class="h">定级</span>
    </div>

    <div
      v-for="row in rows"
      :key="row.uuid"
      class="tm-grid tm-grid--row"
      :class="{ 'is-focus': row.isFocus }"
      :style="{ gridTemplateColumns: gridCols }"
    >
      <button
        class="rowname num"
        :class="{ 'is-focus': row.isFocus }"
        type="button"
        :title="row.name"
        @click="emit('select', row.uuid)"
      >
        <i :style="{ background: row.color }"></i>{{ row.uuid }}
      </button>
      <div
        v-for="(v, i) in row.factors"
        :key="i"
        class="cell num"
        :style="{ background: cellBg(v) }"
        :title="`${factorKeys[i]} = ${v === undefined ? '--' : v.toFixed(2)}`"
      >
        <span>{{ cellText(v) }}</span>
      </div>
      <span class="tm-g num" :style="{ color: row.grade.color }">
        {{ row.grade.label }}
      </span>
    </div>

    <p v-if="rows.length === 0" class="tm-empty">暂无威胁因子数据</p>
  </div>
</template>

<style scoped>
.tm {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-height: 0;
}

.tm-grid {
  display: grid;
  gap: 3px;
  flex-shrink: 0;
  align-items: stretch;
}

.h {
  overflow: hidden;
  padding: 0 2px;
  font-size: 8.5px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tm-grid--row.is-focus .cell {
  outline: 1px solid rgba(0, 229, 255, 0.5);
}

.rowname {
  display: flex;
  gap: 4px;
  align-items: center;
  overflow: hidden;
  padding: 0;
  font-size: 9.5px;
  color: var(--txt-dim);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  background: none;
  border: none;
}

.rowname i {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.rowname.is-focus {
  font-weight: 700;
  color: var(--cyan);
}

.cell {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 15px;
}

.cell span {
  font-size: 7.5px;
  color: rgba(7, 11, 20, 0.9);
}

.tm-g {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  font-weight: 900;
}

.tm-empty {
  padding: 18px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
