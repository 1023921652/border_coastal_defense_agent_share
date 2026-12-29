<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import { computed } from 'vue';

import { IFF_COLORS, IFF_LABELS, typeLabelOf } from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';
import LockButton from './LockButton.vue';

/**
 * V3 W2 意图研判（数据源=态势卡源逐目标最新研判结果 useInsightFeed.
 * lastVerdictByTid，跨轮持久——卡源天然无轮切空窗）：焦点目标身份行
 * （敌我色点 + uuid + 类型，窗口服务对象的实体标注）+ BetP 决策分布
 * （backend 降序+中文 label，前三个直显——首行「主」徽记即主意图，
 * 其余折叠）+ 历史意图时间线（situation_cards 历轮卡抽取，最新在前，
 * 意图转变行高亮——跃变一眼可辨；默认折叠收起，summary 展示条数）。
 * 头部显示研判时刻（卡 createTime 截短，与结果同卡同源）+ 锁按钮
 * （「1+N」混排：钉住当前焦点，全局焦点再切不影响本窗口）。
 */
defineOptions({ name: 'IntentWindow' });

const props = defineProps<{
  /** 历史意图（键=目标 uuid；overview target_history 节） */
  historyMap?: Record<string, InsightApi_TargetHistoryItem[]>;
  /** 是否已锁定目标（锁按钮高亮态） */
  locked?: boolean;
  /** 锁定目标 uuid（锁定态徽标；未锁 null） */
  lockTid?: null | string;
  /** 焦点目标（身份行：uuid/类型/敌我；null=窗口无目标） */
  target?: InsightApi_WindowTarget | null;
  /** 逐目标最新研判结果（卡源；null=该目标尚无研判卡——新目标待下轮） */
  verdict: InsightApi_TargetHistoryItem | null;
  /** 航迹窗口无目标——盖「等待数据接入」空态层（与 verdict 缺席语义正交） */
  waiting?: boolean;
}>();

const emit = defineEmits<{
  /** 历史条目「查看」→ 链路追踪定位（候选接口+目标+ts 邻近匹配历轮 span：
   *  旧链/consult 轮单目标 assess_intent 优先，现行直连链落综合算子
   *  assess_situation——其 response 含逐目标意图结果） */
  inspect: [loc: TraceLocate];
  toggleLock: [];
}>();
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_TargetHistoryItem = import('#/api').InsightApi.TargetHistoryItem;

const roundTime = computed(() => (props.verdict?.ts ?? '').slice(11, 19) || '');

function fmtNum(v: null | number | undefined, digits = 2): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? v.toFixed(digits)
    : '--';
}

/** 焦点目标意图历史（最新在前；与明细空态正交——历史独立于最新卡结果） */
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

/** BetP 决策分布（过滤非有限概率防畸形卡；backend 已降序+中文 label） */
const safeBetp = computed(() =>
  (props.verdict?.intentBetp ?? []).filter(
    (e) => typeof e?.p === 'number' && Number.isFinite(e.p),
  ),
);
const topBetp = computed(() => safeBetp.value.slice(0, 3));
const restBetp = computed(() => safeBetp.value.slice(3));

/** 主意图：intentLabel 优先（旧卡恒有），缺失回退 betp 降序首项中文 label */
const mainIntentLabel = computed(
  () => props.verdict?.intentLabel || topBetp.value[0]?.label || '意图待定',
);

/** 置信度 → 0~100 一位小数（clamp 防理论越界；无效值 null 显示 '--'） */
const mainConfPct = computed(() => {
  const v = props.verdict?.intentConfidence;
  if (typeof v !== 'number' || !Number.isFinite(v)) return null;
  return Math.round(Math.min(1, Math.max(0, v)) * 1000) / 10;
});

/** 概率 → 0~100 整数（clamp 防理论越界） */
function pctOf(p: number): number {
  return Math.round(Math.min(1, Math.max(0, p)) * 100);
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
      <span v-if="roundTime" class="round-ts num" title="研判时刻（态势卡）">
        研判 {{ roundTime }}
      </span>
      <LockButton
        :disabled="waiting"
        :lock-tid="lockTid"
        :locked="locked"
        @toggle="emit('toggleLock')"
      />
    </template>
    <!-- 结果（无最新卡结果但历史在——历史区照常渲染；两者皆空才算等待态） -->
    <div class="pane">
      <div v-if="!verdict && history.length === 0" class="state-note">
        等待研判数据
      </div>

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

        <div v-if="!verdict" class="state-note--inline">
          {{
            target?.iff === 'friendly'
              ? '友方目标不参与研判'
              : '该目标暂无意图研判明细（新目标待下轮研判）'
          }}
        </div>

        <template v-else>
          <!-- 主意图总览行：大字意图 + 置信度百分数（BetP 上方；旧卡 intentLabel 恒有亦显示） -->
          <div class="intent-main">
            <span class="intent-main__label">{{ mainIntentLabel }}</span>
            <span class="intent-main__conf num">
              {{ mainConfPct === null ? '--' : `${mainConfPct.toFixed(1)}%` }}
            </span>
          </div>

          <!-- BetP 决策分布（backend 降序+中文 label；前三个直显，其余折叠） -->
          <section v-if="safeBetp.length > 0" class="sec">
            <h4 class="sec__title">BetP 决策分布</h4>
            <div v-for="(e, i) in topBetp" :key="e.intent" class="betp-row">
              <span class="betp-row__label" :title="e.label">
                {{ e.label }}
                <i v-if="i === 0" class="betp-main">主</i>
              </span>
              <div class="betp-bar">
                <i :style="{ width: `${pctOf(e.p)}%` }"></i>
              </div>
              <span class="betp-row__pct num">{{ pctOf(e.p) }}%</span>
            </div>
            <details v-if="restBetp.length > 0" class="betp-more">
              <summary>其余 {{ restBetp.length }} 项分布</summary>
              <div v-for="e in restBetp" :key="e.intent" class="betp-row">
                <span class="betp-row__label" :title="e.label">
                  {{ e.label }}
                </span>
                <div class="betp-bar">
                  <i :style="{ width: `${pctOf(e.p)}%` }"></i>
                </div>
                <span class="betp-row__pct num">{{ pctOf(e.p) }}%</span>
              </div>
            </details>
          </section>
          <!-- 旧卡/降级轮无 betp 键——主区占位不空窗 -->
          <div v-else class="state-note--inline">暂无 BetP 分布数据</div>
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
                  ifaces: ['assess_intent', 'assess_situation'],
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

/* 主意图总览行：大字意图 + 置信度百分数两端对齐 */
.intent-main {
  display: flex;
  gap: 8px;
  align-items: baseline;
  justify-content: space-between;
  padding-top: 8px;
  margin-bottom: 4px;
}

.intent-main__label {
  overflow: hidden;
  font-size: 17px;
  font-weight: 900;
  color: var(--orange);
  text-overflow: ellipsis;
  text-shadow: 0 0 12px rgba(255, 159, 67, 0.45);
  white-space: nowrap;
}

.intent-main__conf {
  flex-shrink: 0;
  font-size: 12px;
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

/* BetP 决策分布行：label / 概率横条 / 百分比 三列 */
.betp-row {
  display: grid;
  grid-template-columns: minmax(0, 78px) minmax(0, 1fr) 34px;
  gap: 6px;
  align-items: center;
  margin: 3px 0;
}

.betp-row__label {
  overflow: hidden;
  font-size: 10.5px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 首行「主」徽记：betp 降序首项即主意图 */
.betp-main {
  padding: 0 3px;
  margin-left: 2px;
  font-size: 9px;
  font-style: normal;
  font-weight: 700;
  color: var(--orange);
  border: 1px solid rgba(255, 159, 67, 0.55);
  border-radius: 2px;
}

.betp-bar {
  height: 5px;
  background: var(--bg4);
}

.betp-bar i {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, rgba(0, 229, 255, 0.55), var(--cyan));
  transition: width 0.9s cubic-bezier(0.2, 0.8, 0.3, 1);
}

.betp-row__pct {
  font-size: 10px;
  color: var(--txt-faint);
  text-align: right;
}

/* 其余分布折叠盒（默认收起；summary 带条数——照 hist-box 范式） */
.betp-more {
  margin-top: 2px;
  font-size: 10px;
}

.betp-more summary {
  padding: 2px 0;
  letter-spacing: 1px;
  color: rgba(0, 229, 255, 0.7);
  cursor: pointer;
  user-select: none;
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
