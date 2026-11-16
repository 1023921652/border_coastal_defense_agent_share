<script lang="ts" setup>
import { computed, ref } from 'vue';

import {
  INTENT_AMBIGUOUS_LABEL,
  INTENT_LABELS,
} from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';

/**
 * V3 W2 意图识别分析（数据源=意图研判算子 assess_intent span 输出）：
 * 证据时间线（六证据 BPA 可展开溯源）+ 信念条（betp 降序前三，top 橙/
 * mid 青/low 灰）+ 信念更新口径（Dempster 组合 + 冲突序列 + 归一化分布，
 * 可审计）+ 结论条；头部显示研判轮次时刻（算子轮 vs card 实时滞后 ≤8s）。
 */
defineOptions({ name: 'IntentWindow' });

const props = defineProps<{
  /** 是否已有研判轮（pipeline 节非空）——区分「等待研判」与「该目标无明细」 */
  hasRound?: boolean;
  /** 意图研判算子输出（焦点目标；null=该目标本轮无意图算子输出） */
  result: InsightApi_IntentSpanOut | null;
  /** 研判轮完成时刻（北京 ISO；算子轮标识） */
  roundTs?: null | string;
}>();
type InsightApi_IntentSpanOut = import('#/api').InsightApi.IntentSpanOut;

const intent = computed(() => props.result?.intent ?? null);
const roundTime = computed(() => (props.roundTs ?? '').slice(11, 19) || '');

function clamp01(v: number): number {
  return Math.min(1, Math.max(0, v));
}

/** betp 8 类 → 降序（值 clamp 0-1）；信念条取前三，其余进折叠区 */
const betpSorted = computed(() =>
  Object.entries(intent.value?.betp ?? {})
    .filter(([, v]) => typeof v === 'number' && Number.isFinite(v))
    .map(([key, v]) => ({
      key,
      label: INTENT_LABELS[key] ?? key,
      value: clamp01(v as number),
    }))
    .toSorted((a, b) => b.value - a.value),
);
const top3 = computed(() => betpSorted.value.slice(0, 3));
const rest = computed(() => betpSorted.value.slice(3));

/** 证据时间线行：键名中文 + BPA 明细（点击展开溯源） */
const evidenceEntries = computed(() =>
  Object.entries(intent.value?.evidence ?? {}).filter(
    ([, items]) => Array.isArray(items) && items.length > 0,
  ),
);
const openKeys = ref(new Set<string>());
function toggleKey(key: string) {
  const next = new Set(openKeys.value);
  if (next.has(key)) {
    next.delete(key);
  } else {
    next.add(key);
  }
  openKeys.value = next;
}

const primaryLabel = computed(() =>
  intent.value?.ambiguous
    ? INTENT_AMBIGUOUS_LABEL
    : (intent.value?.primary_label ??
      INTENT_LABELS[intent.value?.primary_intent ?? ''] ??
      '--'),
);

function fmtNum(v: number | undefined, digits = 2): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? v.toFixed(digits)
    : '--';
}

/** 信念更新口径（可审计）：Dempster 组合说明 + 真实冲突序列/归一化分布/三数 */
const formulaText = computed(() => {
  if (!intent.value) return '';
  const conflicts = (intent.value.conflicts ?? [])
    .map((c) => (Number.isFinite(c) ? c.toFixed(3) : '--'))
    .join('  ');
  const dist = betpSorted.value
    .map((r) => `${r.label} ${r.value.toFixed(4)}`)
    .join('  ');
  const lines = [
    '信念更新口径（Dempster 证据组合）',
    'BetP(意图) = E1~E6 六证据 BPA 逐次 Dempster 组合 + Pignistic 变换',
    `融合冲突序列  K1~K${Math.max(1, (intent.value.conflicts ?? []).length)} = ${conflicts || '--'}`,
    `归一化信念分布（${betpSorted.value.length} 类）  ${dist || '--'}`,
    `置信度 ${fmtNum(intent.value.confidence)}  主次裕度 ${fmtNum(intent.value.margin)}  m(Θ) 不确定度 ${fmtNum(intent.value.uncertainty)}`,
    '待定判据：置信 < 0.30 或 裕度 < 0.07 或 m(Θ) > 0.40 任一命中 → 意图待定',
    '口径核对 ✓（意图研判算子 · assess_intent 响应原值）',
  ];
  return lines.join('\n');
});
</script>

<template>
  <HudShellPanel agent="意图识别算子" id="W2" title="意图识别分析">
    <template v-if="roundTime" #header-extra>
      <span class="round-ts num" title="研判轮完成时刻">研判 {{ roundTime }}</span>
    </template>
    <!-- 结果 -->
    <div class="pane">
      <div v-if="!hasRound" class="state-note">等待研判数据</div>
      <div v-else-if="!intent" class="state-note">
        该目标暂无意图研判明细（新目标待下轮研判）
      </div>
      <template v-else>
        <!-- 行为证据时间线 -->
        <section v-if="evidenceEntries.length > 0" class="sec">
          <h4 class="sec__title">行为证据时间线</h4>
          <div
            v-for="[key, items] in evidenceEntries"
            :key="key"
            class="bh"
            :class="{ open: openKeys.has(key) }"
          >
            <button class="bh__head" type="button" @click="toggleKey(key)">
              <span class="bh__name">{{ key }}</span>
              <span class="bh__src">算子证据 · {{ items.length }} 条 BPA</span>
              <span class="bh__exp">{{ openKeys.has(key) ? '▴ 收起' : '▾ 溯源' }}</span>
            </button>
            <div v-if="openKeys.has(key)" class="bh__raw">
              <div v-for="(e, i) in items" :key="i" class="bh__row">
                m{{ i + 1 }} =
                {{ Array.isArray(e.propositions) ? e.propositions.join(' ∪ ') : '--' }}
                · mass={{ fmtNum(e.mass, 3) }}
              </div>
            </div>
          </div>
        </section>

        <!-- 信念条（降序前三） -->
        <section class="sec">
          <h4 class="sec__title">意图信念分布</h4>
          <div
            v-for="(row, i) in top3"
            :key="row.key"
            class="belief"
            :class="['top', 'mid', 'low'][i]"
          >
            <div class="belief__row">
              <span class="belief__name">{{ row.label }}</span>
              <span class="belief__val num">{{ (row.value * 100).toFixed(1) }}%</span>
            </div>
            <div class="belief__bar">
              <i :style="{ width: `${row.value * 100}%` }"></i>
            </div>
          </div>
          <details v-if="rest.length > 0" class="rest">
            <summary>其余 {{ rest.length }} 类意图分布</summary>
            <div v-for="row in rest" :key="row.key" class="rest__row">
              <span>{{ row.label }}</span>
              <div class="rest__bar"><i :style="{ width: `${row.value * 100}%` }"></i></div>
              <span class="num">{{ (row.value * 100).toFixed(1) }}%</span>
            </div>
          </details>
          <p v-if="betpSorted.length === 0" class="mini-empty">无信念分布数据</p>
        </section>

        <!-- 信念更新口径（可审计） -->
        <details class="sec formula">
          <summary class="formula__btn">▸ 信念更新口径（可审计）</summary>
          <pre class="formula__body">{{ formulaText }}</pre>
        </details>

        <!-- 结论条 -->
        <div class="conc">
          <template v-if="intent.ambiguous">
            <b>意图待定</b> · 需人工复核（置信 {{ fmtNum(intent.confidence) }} / 裕度 {{ fmtNum(intent.margin) }}）
          </template>
          <template v-else>
            主意图判定：<b>{{ primaryLabel }}</b>（置信 {{ fmtNum(intent.confidence) }}）
          </template>
        </div>
      </template>
    </div>
  </HudShellPanel>
</template>

<style scoped>
.pane {
  height: 100%;
}

.state-note {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
}

.state-note--degraded {
  color: var(--purple);
}

.round-ts {
  flex-shrink: 0;
  font-size: 10px;
  color: var(--txt-faint);
}

.sec {
  margin-top: 8px;
}

.sec__title {
  margin-bottom: 5px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 2px;
  color: rgba(0, 229, 255, 0.7);
}

/* 行为证据时间线 */
.bh {
  margin: 3px 0;
  background: var(--bg3);
  border-left: 2px solid var(--orange);
}

.bh__head {
  display: flex;
  gap: 8px;
  align-items: baseline;
  width: 100%;
  padding: 4.5px 8px;
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
  background: none;
  border: none;
}

.bh__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bh__src {
  flex-shrink: 0;
  font-size: 9.5px;
  color: var(--txt-faint);
}

.bh__exp {
  flex-shrink: 0;
  font-size: 9px;
  color: var(--cyan);
}

.bh__raw {
  padding: 4px 8px 6px 18px;
  font-family: var(--mono);
  font-size: 9.5px;
  line-height: 1.7;
  color: #9fd8e8;
  word-break: break-all;
  background: rgba(7, 11, 20, 0.6);
}

.bh__row {
  white-space: pre-wrap;
}

/* 信念条 */
.belief {
  padding: 2px 0;
}

.belief__row {
  display: flex;
  justify-content: space-between;
  margin-bottom: 2px;
}

.belief__name {
  font-size: 11px;
  color: var(--txt-dim);
}

.belief__val {
  font-size: 11px;
  color: var(--txt-dim);
}

.belief__bar {
  height: 7px;
  background: var(--bg4);
}

.belief__bar i {
  display: block;
  height: 100%;
  transition: width 0.9s cubic-bezier(0.2, 0.8, 0.3, 1);
}

.belief.top .belief__name,
.belief.top .belief__val {
  font-weight: 700;
  color: var(--orange);
}

.belief.top .belief__bar i {
  background: linear-gradient(90deg, var(--orange), #ff6b81);
  box-shadow: 0 0 8px rgba(255, 107, 129, 0.5);
}

.belief.mid .belief__bar i {
  background: rgba(0, 229, 255, 0.55);
}

.belief.low .belief__bar i {
  background: rgba(122, 147, 176, 0.45);
}

/* 其余意图分布折叠 */
.rest {
  margin-top: 4px;
  font-size: 10.5px;
}

.rest summary {
  padding: 2px 0;
  color: var(--txt-faint);
  cursor: pointer;
  user-select: none;
}

.rest__row {
  display: flex;
  gap: 6px;
  align-items: center;
  padding: 1px 0;
  color: var(--txt-dim);
}

.rest__bar {
  flex: 1;
  height: 5px;
  background: var(--bg4);
}

.rest__bar i {
  display: block;
  height: 100%;
  background: rgba(122, 147, 176, 0.45);
}

/* 口径公式 */
.formula__btn {
  font-size: 10px;
  color: var(--cyan);
  cursor: pointer;
  user-select: none;
}

.formula__body {
  margin: 4px 0 0;
  padding: 6px 8px;
  font-family: var(--mono);
  font-size: 9.5px;
  line-height: 1.8;
  color: #9fd8e8;
  white-space: pre-wrap;
  word-break: break-all;
  background: rgba(7, 11, 20, 0.6);
  border: 1px solid var(--cyan-faint);
}

/* 结论条 */
.conc {
  margin-top: 8px;
  padding: 6px 8px;
  font-size: 12px;
  color: var(--orange);
  border: 1px dashed rgba(255, 159, 67, 0.45);
}

.conc b {
  color: #ffd08a;
}

.mini-empty {
  padding: 8px 0;
  font-size: 11px;
  color: var(--txt-faint);
}
</style>
