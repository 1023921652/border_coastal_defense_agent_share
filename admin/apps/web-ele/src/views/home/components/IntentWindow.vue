<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import { computed } from 'vue';

import {
  IFF_COLORS,
  IFF_LABELS,
  INTENT_LABELS,
  typeLabelOf,
} from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';
import LockButton from './LockButton.vue';

/**
 * V3 W2 意图研判（数据源=末次已知意图算子输出，跨轮持久——轮切空窗保持
 * 上次结果、新输出落库即更新，头部时刻与结果同源绑定 + 历轮态势卡）：
 * 焦点目标身份行（敌我色点 + uuid + 类型，窗口服务对象的实体标注）+
 * 信念条（betp 降序前三，top 橙/mid 青/low 灰，其余折叠）+ 历史意图时间线
 * （situation_cards 历轮卡抽取，最新在前，意图转变行高亮——跃变一眼可辨；
 * 默认折叠收起，summary 展示条数）。头部显示研判轮次时刻（算子轮 vs card
 * 实时滞后 ≤8s）+ 锁按钮（「1+N」混排：钉住当前焦点，全局焦点再切不
 * 影响本窗口）。
 */
defineOptions({ name: 'IntentWindow' });

const props = defineProps<{
  /** 是否已有研判轮（pipeline 节非空）——区分「等待研判」与「该目标无明细」 */
  hasRound?: boolean;
  /** 历史意图（键=目标 uuid；overview target_history 节） */
  historyMap?: Record<string, InsightApi_TargetHistoryItem[]>;
  /** 是否已锁定目标（锁按钮高亮态） */
  locked?: boolean;
  /** 锁定目标 uuid（锁定态徽标；未锁 null） */
  lockTid?: null | string;
  /** 意图研判算子输出（焦点目标；null=该目标本轮无意图算子输出） */
  result: InsightApi_IntentSpanOut | null;
  /** 研判轮完成时刻（北京 ISO；算子轮标识） */
  roundTs?: null | string;
  /** 焦点目标（身份行：uuid/类型/敌我；null=窗口无目标） */
  target?: InsightApi_WindowTarget | null;
  /** 航迹窗口无目标——盖「等待数据接入」空态层（与 hasRound 语义正交） */
  waiting?: boolean;
}>();

const emit = defineEmits<{
  /** 历史条目「查看」→ 链路追踪定位（iface+目标+ts 邻近匹配历轮 span） */
  inspect: [loc: TraceLocate];
  toggleLock: [];
}>();
type InsightApi_IntentSpanOut = import('#/api').InsightApi.IntentSpanOut;
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_TargetHistoryItem = import('#/api').InsightApi.TargetHistoryItem;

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

function fmtNum(v: null | number | undefined, digits = 2): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? v.toFixed(digits)
    : '--';
}

/** 焦点目标意图历史（最新在前；与明细空态正交——历史独立于本轮算子输出） */
const history = computed(
  () => props.historyMap?.[props.target?.uuid ?? ''] ?? [],
);

/** 与更早一轮相比意图转变（列表最新在前——行 i 与行 i+1 比较） */
function isChange(i: number): boolean {
  if (i >= history.value.length - 1) return false;
  const cur = history.value[i]?.intentLabel;
  const prev = history.value[i + 1]?.intentLabel;
  return cur !== prev && cur !== undefined && prev !== undefined;
}
</script>

<template>
  <HudShellPanel
    id="W2"
    title="意图研判"
    :empty="waiting"
    empty-text="等待数据接入"
  >
    <template #header-extra>
      <span v-if="roundTime" class="round-ts num" title="研判轮完成时刻">
        研判 {{ roundTime }}
      </span>
      <LockButton
        :disabled="waiting"
        :lock-tid="lockTid"
        :locked="locked"
        @toggle="emit('toggleLock')"
      />
    </template>
    <!-- 结果（有末次结果时即使无当轮 pipeline 也显示——防后端数据被清
         而页面未刷新误报等待态） -->
    <div class="pane">
      <div v-if="!hasRound && !result" class="state-note">等待研判数据</div>

      <template v-else>
        <!-- 焦点目标身份行 -->
        <div v-if="target" class="ident" :title="target.uuid">
          <i
            class="ident__dot"
            :style="{
              background: IFF_COLORS[target.iff ?? ''] ?? IFF_COLORS.unknown,
            }"
          ></i>
          <span class="ident__uuid num">{{ target.uuid }}</span>
          <span class="ident__type">{{ typeLabelOf(target) }}</span>
          <span class="ident__iff">
            {{ IFF_LABELS[target.iff ?? ''] ?? '未知' }}
          </span>
        </div>

        <div v-if="!intent" class="state-note--inline">
          {{
            target?.iff === 'friendly'
              ? '友方目标不参与研判'
              : '该目标暂无意图研判明细（新目标待下轮研判）'
          }}
        </div>

        <template v-else>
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
        </template>

        <!-- 历史意图（历轮态势卡抽取，最新在前；默认折叠，意图转变行高亮） -->
        <details v-if="history.length > 0" class="hist-box">
          <summary>历史意图（{{ history.length }} 条）</summary>
          <div
            v-for="(h, i) in history"
            :key="i"
            class="hist"
            :class="{ 'is-change': isChange(i) }"
            :title="isChange(i) ? '意图转变' : h.intentLabel ?? ''"
          >
            <span class="hist__ts num">{{ (h.ts ?? '').slice(11, 19) || '--:--:--' }}</span>
            <span class="hist__label">{{ h.intentLabel ?? '--' }}</span>
            <span class="hist__conf num">置信 {{ fmtNum(h.intentConfidence) }}</span>
            <button
              class="lk-view"
              title="链路追踪查看 JSON"
              type="button"
              @click.stop="
                emit('inspect', {
                  iface: 'assess_intent',
                  targetId: target?.uuid,
                  ts: h.ts ?? undefined,
                })
              "
            >
              <svg
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-width="2.2"
                viewBox="0 0 24 24"
              >
                <circle cx="10.5" cy="10.5" r="6.5" />
                <path d="M15.5 15.5 21 21" />
              </svg>
              <i>查看</i>
            </button>
          </div>
        </details>
        <p v-else class="mini-empty">暂无历史研判记录</p>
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

/* 明细空态内联变体：身份行与历史区仍需渲染（非整高居中） */
.state-note--inline {
  padding: 10px 0;
  font-size: 11px;
  letter-spacing: 2px;
  color: var(--txt-faint);
  text-align: center;
}

.round-ts {
  flex-shrink: 0;
  font-size: 10px;
  color: var(--txt-faint);
}

/* 焦点目标身份行：敌我色点 + mono uuid + 类型 + 敌我 */
.ident {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: baseline;
  padding: 2px 0 6px;
  border-bottom: 1px solid rgba(0, 229, 255, 0.1);
}

.ident__dot {
  flex-shrink: 0;
  width: 8px;
  height: 8px;
  align-self: center;
  border-radius: 50%;
  box-shadow: 0 0 6px currentColor;
}

.ident__uuid {
  font-size: 13px;
  font-weight: 700;
  color: var(--cyan);
}

.ident__type {
  font-size: 11px;
  color: var(--txt-dim);
}

.ident__iff {
  margin-left: auto;
  font-size: 11px;
  color: var(--txt-dim);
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

/* 历史意图折叠盒（默认收起；summary 即区块标题，条数随行） */
.hist-box {
  margin-top: 8px;
  font-size: 10.5px;
}

.hist-box summary {
  padding: 2px 0;
  letter-spacing: 1px;
  color: rgba(0, 229, 255, 0.7);
  cursor: pointer;
  user-select: none;
}

/* 历史意图时间线：时刻 / label / 置信 三列；转变行橙色高亮 */
.hist {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr) auto auto;
  gap: 8px;
  align-items: baseline;
  padding: 2.5px 6px;
  margin: 1.5px 0;
  font-size: 11px;
  background: var(--bg3);
  border-left: 2px solid var(--txt-faint);
}

.hist__ts {
  color: var(--txt-faint);
}

.hist__label {
  overflow: hidden;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hist__conf {
  color: var(--txt-faint);
}

.hist.is-change {
  border-left-color: var(--orange);
  background: linear-gradient(90deg, rgba(255, 159, 67, 0.1), var(--bg3));
}

.hist.is-change .hist__label {
  font-weight: 700;
  color: var(--orange);
}

.mini-empty {
  padding: 8px 0;
  font-size: 11px;
  color: var(--txt-faint);
}
</style>
