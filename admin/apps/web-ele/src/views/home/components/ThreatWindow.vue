<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import { computed } from 'vue';

import {
  IFF_COLORS,
  IFF_LABELS,
  THREAT_LEVELS,
  typeLabelOf,
} from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';
import LockButton from './LockButton.vue';

/**
 * V3 W3 威胁评估（数据源=态势卡源逐目标最新研判结果 useInsightFeed.
 * lastVerdictByTid，跨轮持久——卡源天然无轮切空窗）：焦点目标身份行
 * （敌我色点 + uuid + 类型，与 W2 同款）+ 定级大字（定级中文 + 四档色）
 * + 威胁指数环（conic 62px）+ 历史威胁时间线（situation_cards 历轮卡
 * 抽取，最新在前，定级跃变行高亮；默认折叠收起，summary 展示条数）。
 * 头部显示研判时刻（卡 createTime 截短）+ 锁按钮（「1+N」混排，与 W2 同款）。
 */
defineOptions({ name: 'ThreatWindow' });

const props = defineProps<{
  /** 历史威胁（键=目标 uuid；overview target_history 节） */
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
   *  旧链/consult 轮单目标 evaluate_threat 优先，现行直连链落综合算子
   *  assess_situation——其 response 含逐目标威胁结果） */
  inspect: [loc: TraceLocate];
  toggleLock: [];
}>();
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_TargetHistoryItem = import('#/api').InsightApi.TargetHistoryItem;

const roundTime = computed(() => (props.verdict?.ts ?? '').slice(11, 19) || '');

const levelMeta = computed(
  () =>
    THREAT_LEVELS[props.verdict?.threatLevel ?? ''] ?? {
      color: '#7C93B0',
      label: '--',
    },
);

/** 指数 0-1（异常值 clamp） */
const indexVal = computed(() => {
  const v = props.verdict?.threatIndex;
  return typeof v === 'number' && Number.isFinite(v)
    ? Math.min(1, Math.max(0, v))
    : 0;
});
const indexScore = computed(() => Math.round(indexVal.value * 100));
const ringStyle = computed(() => {
  const pct = indexVal.value * 100;
  return {
    background: `conic-gradient(from -90deg, var(--cyan) ${pct}%, rgba(0, 229, 255, 0.08) ${pct}%)`,
  };
});

/** 焦点目标威胁历史（最新在前；与明细空态正交——历史独立于最新卡结果） */
const history = computed(
  () => props.historyMap?.[props.target?.uuid ?? ''] ?? [],
);

/** 与更早一轮相比定级跃变（列表最新在前——行 i 与行 i+1 比较；null 行不判） */
function isChange(i: number): boolean {
  if (i >= history.value.length - 1) return false;
  const cur = history.value[i]?.threatLevel;
  const prev = history.value[i + 1]?.threatLevel;
  return cur !== prev && cur != null && prev != null;
}

/** 历史行定级色（枚举缺失灰点兜底） */
function levelColorOf(h: InsightApi_TargetHistoryItem): string {
  return THREAT_LEVELS[h.threatLevel ?? '']?.color ?? '#7C93B0';
}

/** 历史行指数：对齐主区百分制口径；缺席 '--' */
function fmtIdx(v: null | number | undefined): string {
  return typeof v === 'number' && Number.isFinite(v)
    ? String(Math.round(Math.min(1, Math.max(0, v)) * 100))
    : '--';
}

/** 雷达轴（threatCriteria 中文键 0-1 得分；过滤非有限值 + clamp 防理论
 *  越界，保留算子 C1→C4 原键序）。轴数 <3 不成多边形——整块隐藏
 *  （旧卡无键 / 降级轮 null / 畸形数据） */
const radarAxes = computed(() => {
  const crit = props.verdict?.threatCriteria;
  if (!crit) return [];
  return Object.entries(crit).flatMap(([k, v]) =>
    typeof v === 'number' && Number.isFinite(v)
      ? [{ label: k, score: Math.min(1, Math.max(0, v)) }]
      : [],
  );
});

/* 雷达几何（纯 SVG 手绘零依赖）：viewBox 240×220 中心 (120,106)，轴顶点
   半径 74，顶点外留 14+ 标签边距（中文准则名 4 字 + 得分数值两行） */
const VB_W = 240;
const VB_H = 220;
const RADAR_CX = 120;
const RADAR_CY = 106;
const RADAR_R = 74;
const RING_STEPS = [0.25, 0.5, 0.75, 1] as const;

function axisAngle(i: number, n: number): number {
  return (Math.PI * 2 * i) / n - Math.PI / 2;
}

function polar(angle: number, radius: number): { x: number; y: number } {
  return {
    x: RADAR_CX + radius * Math.cos(angle),
    y: RADAR_CY + radius * Math.sin(angle),
  };
}

function polyPointsOf(radiusOf: (i: number) => number): string {
  const n = radarAxes.value.length;
  return Array.from({ length: n }, (_, i) => {
    const p = polar(axisAngle(i, n), radiusOf(i));
    return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
  }).join(' ');
}

/** 网格环（四档刻度同心 n 边形） */
const radarRings = computed(() =>
  RING_STEPS.map((s) => polyPointsOf(() => RADAR_R * s)),
);
/** 轴线（中心→顶点） */
const radarSpokes = computed(() => {
  const n = radarAxes.value.length;
  return Array.from({ length: n }, (_, i) => {
    const p = polar(axisAngle(i, n), RADAR_R);
    return { x1: RADAR_CX, y1: RADAR_CY, x2: p.x, y2: p.y };
  });
});
/** 得分多边形顶点串（多边形色=主定级四档色，与定级环同源） */
const radarPolygon = computed(() =>
  polyPointsOf((i) => (radarAxes.value[i]?.score ?? 0) * RADAR_R),
);
const radarDots = computed(() => {
  const n = radarAxes.value.length;
  return radarAxes.value.map((a, i) =>
    polar(axisAngle(i, n), a.score * RADAR_R),
  );
});
/** 轴标签（顶点外延 14；名字+得分两行居中，anchor 统一 middle） */
const radarLabels = computed(() => {
  const n = radarAxes.value.length;
  return radarAxes.value.map((a, i) => {
    const p = polar(axisAngle(i, n), RADAR_R + 14);
    return { label: a.label, score: a.score, x: +p.x.toFixed(1), y: +p.y.toFixed(1) };
  });
});
/** 上轴刻度标注（0.5/1.0；其余档位视觉自明不标防拥挤） */
const radarTicks = [0.5, 1].map((v) => ({
  v,
  x: RADAR_CX + 3,
  y: RADAR_CY - RADAR_R * v + 3,
}));
</script>

<template>
  <HudShellPanel
    id="W3"
    title="威胁评估"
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
        <!-- 焦点目标身份行（与 W2 同款：敌我色点 + mono uuid + 类型 + 敌我） -->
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
              : '该目标暂无威胁研判明细（新目标待下轮研判）'
          }}
        </div>

        <template v-else>
          <!-- 定级块：大字 + 定级/得分 + 指数环 -->
          <section class="grade">
            <div class="grade__side">
              <span class="grade__lv" :style="{ color: levelMeta.color }">
                威胁定级 · {{ verdict.threatLevelLabel ?? levelMeta.label }}
              </span>
              <span class="grade__score num">
                综合得分 {{ indexScore }} / 100
              </span>
            </div>
            <div class="ring" :style="ringStyle">
              <span class="ring__in">
                <b class="num">{{ indexScore }}%</b>
                <i>威胁指数</i>
              </span>
            </div>
          </section>

          <!-- 威胁准则雷达（AHP 四准则得分 0-1；轴数<3 整块隐藏——多边形
               形态下限，旧卡/降级轮无此数据） -->
          <section v-if="radarAxes.length >= 3" class="radar">
            <h4 class="radar__title">威胁准则雷达（C1-C4）</h4>
            <svg
              class="radar__svg"
              :viewBox="`0 0 ${VB_W} ${VB_H}`"
              role="img"
              aria-label="威胁准则雷达图"
            >
              <polygon
                v-for="(pts, i) in radarRings"
                :key="`ring-${i}`"
                class="radar__ring"
                :class="{ 'radar__ring--max': i === radarRings.length - 1 }"
                :points="pts"
              />
              <line
                v-for="(s, i) in radarSpokes"
                :key="`spoke-${i}`"
                class="radar__spoke"
                v-bind="s"
              />
              <text
                v-for="t in radarTicks"
                :key="`tick-${t.v}`"
                class="radar__tick num"
                :x="t.x"
                :y="t.y"
              >
                {{ t.v.toFixed(1) }}
              </text>
              <polygon
                class="radar__poly"
                :points="radarPolygon"
                :style="{ fill: levelMeta.color, stroke: levelMeta.color }"
              />
              <circle
                v-for="(d, i) in radarDots"
                :key="`dot-${i}`"
                :cx="d.x"
                :cy="d.y"
                r="2.6"
                :fill="levelMeta.color"
              />
              <template v-for="(l, i) in radarLabels" :key="`label-${i}`">
                <text class="radar__name" :x="l.x" :y="l.y - 3">
                  {{ l.label }}
                </text>
                <text class="radar__val num" :x="l.x" :y="l.y + 9">
                  {{ l.score.toFixed(2) }}
                </text>
              </template>
            </svg>
          </section>
        </template>

        <!-- 历史威胁（历轮态势卡抽取，最新在前；默认折叠，定级跃变行高亮） -->
        <details v-if="history.length > 0" class="hist-box">
          <summary>历史威胁（{{ history.length }} 条）</summary>
          <div
            v-for="(h, i) in history"
            :key="i"
            class="hist"
            :class="{ 'is-change': isChange(i) }"
            :title="isChange(i) ? '威胁定级跃变' : ''"
          >
            <span class="hist__ts num">{{ (h.ts ?? '').slice(11, 19) || '--:--:--' }}</span>
            <i class="hist__dot" :style="{ background: levelColorOf(h) }"></i>
            <span class="hist__label">
              {{ h.threatLevelLabel ?? THREAT_LEVELS[h.threatLevel ?? '']?.label ?? '--' }}
            </span>
            <span class="hist__idx num">{{ fmtIdx(h.threatIndex) }}</span>
            <button
              class="lk-view"
              title="链路追踪查看 JSON"
              type="button"
              @click.stop="
                emit('inspect', {
                  ifaces: ['evaluate_threat', 'assess_situation'],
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
        <p v-else class="mini-empty">暂无历史威胁记录</p>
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

/* 焦点目标身份行：敌我色点 + mono uuid + 类型 + 敌我（与 W2 同款） */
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

/* 定级块 */
.grade {
  display: flex;
  gap: 12px;
  align-items: center;
  /* 与身份行分割线脱开：指数环（62px）顶贴 border-bottom 视觉重合，整块下移 */
  margin-top: 10px;
}

.grade__side {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.grade__lv {
  font-size: 13px;
  font-weight: 700;
}

.grade__score {
  font-size: 11px;
  color: var(--txt-dim);
}

.ring {
  position: relative;
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 62px;
  height: 62px;
  border-radius: 50%;
}

.ring__in {
  position: absolute;
  inset: 7px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: var(--bg2);
  border-radius: 50%;
}

.ring__in b {
  font-size: 13px;
  color: var(--cyan);
}

.ring__in i {
  font-size: 8px;
  font-style: normal;
  letter-spacing: 1px;
  color: var(--txt-faint);
}

/* 威胁准则雷达：纯内联 SVG 手绘（网格环/轴线/得分多边形，零依赖；
   fill/stroke 走 inline style 绑定（CSS 属性会覆盖 presentation
   attribute），类只管几何视觉常量 */
.radar {
  margin-top: 8px;
}

.radar__title {
  margin-bottom: 4px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 2px;
  color: rgba(0, 229, 255, 0.7);
}

.radar__svg {
  display: block;
  width: 100%;
  max-width: 300px;
  margin: 0 auto;
}

.radar__ring {
  fill: none;
  stroke: rgba(122, 147, 176, 0.26);
}

.radar__ring--max {
  stroke: rgba(122, 147, 176, 0.42);
}

.radar__spoke {
  stroke: rgba(122, 147, 176, 0.26);
}

.radar__poly {
  fill-opacity: 0.18;
  stroke-width: 1.5;
}

.radar__tick {
  font-size: 8px;
  fill: var(--txt-faint);
}

.radar__name {
  font-size: 10px;
  fill: var(--txt-dim);
  text-anchor: middle;
}

.radar__val {
  font-size: 9px;
  font-weight: 700;
  fill: var(--txt-dim);
  text-anchor: middle;
}

/* 历史威胁折叠盒（默认收起；summary 即区块标题，条数随行） */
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

/* 历史威胁时间线：时刻 / 定级色点 / label / 指数 四列；跃变行红色高亮 */
.hist {
  display: grid;
  grid-template-columns: 64px 10px minmax(0, 1fr) auto auto;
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

.hist__dot {
  width: 8px;
  height: 8px;
  align-self: center;
  border-radius: 50%;
  box-shadow: 0 0 6px currentColor;
}

.hist__label {
  overflow: hidden;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hist__idx {
  color: var(--txt-faint);
}

.hist.is-change {
  border-left-color: var(--red);
  background: linear-gradient(90deg, rgba(255, 71, 87, 0.12), var(--bg3));
}

.hist.is-change .hist__label {
  font-weight: 700;
  color: var(--red);
}

.mini-empty {
  padding: 8px 0;
  font-size: 11px;
  color: var(--txt-faint);
}
</style>
