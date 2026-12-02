<script lang="ts" setup>
import type { TraceLocate } from '../composables/useInsightFeed';

import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import {
  IFF_COLORS,
  IFF_LABELS,
  THREAT_LEVELS,
  typeLabelOf,
} from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';
import LockButton from './LockButton.vue';

/**
 * V3 W3 威胁评估（数据源=末次已知威胁算子输出，跨轮持久——轮切空窗保持
 * 上次结果、新输出落库即更新，头部时刻与结果同源绑定 + 历轮态势卡）：
 * 焦点目标身份行（敌我色点 + uuid + 类型，与 W2 同款）+ 定级大字
 * （threatIndex×100 橙发光）+ 威胁指数环（conic 62px）+ 因子雷达（criteria
 * 四边形 canvas，原型参数复刻）+ 历史威胁时间线（situation_cards 历轮卡
 * 抽取，最新在前，定级跃变行高亮；默认折叠收起，summary 展示条数）。
 * 头部显示研判轮次时刻 + 锁按钮（「1+N」混排，与 W2 同款）。
 */
defineOptions({ name: 'ThreatWindow' });

const props = defineProps<{
  /** 历史威胁（键=目标 uuid；overview target_history 节） */
  historyMap?: Record<string, InsightApi_TargetHistoryItem[]>;
  /** 是否已有研判轮（pipeline 节非空） */
  hasRound?: boolean;
  /** 是否已锁定目标（锁按钮高亮态） */
  locked?: boolean;
  /** 锁定目标 uuid（锁定态徽标；未锁 null） */
  lockTid?: null | string;
  /** 威胁评估算子输出（焦点目标；null=该目标本轮无威胁算子输出） */
  result: InsightApi_ThreatSpanOut | null;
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
type InsightApi_ThreatSpanOut = import('#/api').InsightApi.ThreatSpanOut;
type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;
type InsightApi_TargetHistoryItem = import('#/api').InsightApi.TargetHistoryItem;

const threat = computed(() => props.result?.threat ?? null);
const roundTime = computed(() => (props.roundTs ?? '').slice(11, 19) || '');

const levelMeta = computed(
  () =>
    THREAT_LEVELS[threat.value?.threatLevel ?? ''] ?? {
      color: '#7C93B0',
      label: '--',
    },
);

/** 指数 0-1（异常值 clamp） */
const indexVal = computed(() => {
  const v = threat.value?.threatIndex;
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

/** 因子雷达数据（中文键即轴标签，值 clamp 0-1） */
const radarEntries = computed(() =>
  Object.entries(threat.value?.criteria ?? {})
    .filter(([, v]) => typeof v === 'number' && Number.isFinite(v))
    .map(([label, v]) => ({
      label,
      value: Math.min(1, Math.max(0, v as number)),
    })),
);
const hasRadarData = computed(() => radarEntries.value.length >= 3);

const radarRef = ref<HTMLCanvasElement | null>(null);
const radarBoxRef = ref<HTMLDivElement | null>(null);
let radarRO: null | ResizeObserver = null;

/** 原型雷达参数复刻：cy=H/2+6、R=min/2-24、四圈网格（外圈 .35 其余 .12）、
 * 轴 .15、标签 #7C93B0 @R+14、数据面 rgba(255,159,67,.22)/#FF9F43 1.6/发光 8 */
function drawRadar() {
  const cvs = radarRef.value;
  const box = radarBoxRef.value;
  if (!cvs || !box) return;
  const dpr = window.devicePixelRatio || 1;
  const w = box.clientWidth;
  const h = box.clientHeight;
  if (w <= 0 || h <= 0) return;
  cvs.width = Math.round(w * dpr);
  cvs.height = Math.round(h * dpr);
  cvs.style.width = `${w}px`;
  cvs.style.height = `${h}px`;
  const ctx = cvs.getContext('2d');
  if (!ctx) return;

  const entries = radarEntries.value;
  const n = Math.max(3, entries.length);
  const cx = (w * dpr) / 2;
  const cy = (h * dpr) / 2 + 6 * dpr;
  const R = (Math.min(w, h) * dpr) / 2 - 24 * dpr;
  if (R <= 0) return;

  const pt = (i: number, r: number): [number, number] => {
    const ang = (Math.PI * 2 * i) / n - Math.PI / 2;
    return [cx + Math.cos(ang) * r, cy + Math.sin(ang) * r];
  };

  for (let g = 1; g <= 4; g += 1) {
    ctx.beginPath();
    for (let i = 0; i <= n; i += 1) {
      const [x, y] = pt(i % n, (R * g) / 4);
      if (i === 0) {
        ctx.moveTo(x, y);
      } else {
        ctx.lineTo(x, y);
      }
    }
    ctx.strokeStyle = `rgba(0, 229, 255, ${g === 4 ? 0.35 : 0.12})`;
    ctx.lineWidth = 1 * dpr;
    ctx.stroke();
  }

  ctx.strokeStyle = 'rgba(0, 229, 255, 0.15)';
  ctx.lineWidth = 1 * dpr;
  ctx.font = `${9.5 * dpr}px sans-serif`;
  ctx.fillStyle = '#7C93B0';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (let i = 0; i < n; i += 1) {
    const [x, y] = pt(i, R);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(x, y);
    ctx.stroke();
    if (i < entries.length) {
      const [lx, ly] = pt(i, R + 14 * dpr);
      ctx.fillText(entries[i]!.label, lx, ly);
    }
  }

  if (!hasRadarData.value) return;

  ctx.beginPath();
  entries.forEach((e, i) => {
    const [x, y] = pt(i, R * e.value);
    if (i === 0) {
      ctx.moveTo(x, y);
    } else {
      ctx.lineTo(x, y);
    }
  });
  ctx.closePath();
  ctx.fillStyle = 'rgba(255, 159, 67, 0.22)';
  ctx.fill();
  ctx.strokeStyle = '#FF9F43';
  ctx.lineWidth = 1.6 * dpr;
  ctx.shadowColor = '#FF9F43';
  ctx.shadowBlur = 8 * dpr;
  ctx.stroke();
  ctx.shadowBlur = 0;
}

watch(
  radarEntries,
  () => {
    requestAnimationFrame(drawRadar);
  },
  { flush: 'post' },
);

onMounted(() => {
  drawRadar();
  if (radarBoxRef.value && typeof ResizeObserver !== 'undefined') {
    radarRO = new ResizeObserver(() => requestAnimationFrame(drawRadar));
    radarRO.observe(radarBoxRef.value);
  }
});
onBeforeUnmount(() => {
  radarRO?.disconnect();
  radarRO = null;
});

/** 焦点目标威胁历史（最新在前；与明细空态正交——历史独立于本轮算子输出） */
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
</script>

<template>
  <HudShellPanel
    id="W3"
    title="威胁评估"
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

        <div v-if="!threat" class="state-note--inline">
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
                威胁定级 · {{ threat.levelLabel ?? levelMeta.label }}
              </span>
              <span class="grade__score num">
                综合得分 {{ indexScore }} / 100
              </span>
              <span v-if="threat.primaryAsset" class="grade__asset">
                首要受威胁要地 · {{ threat.primaryAsset }}
              </span>
            </div>
            <div class="ring" :style="ringStyle">
              <span class="ring__in">
                <b class="num">{{ indexScore }}%</b>
                <i>威胁指数</i>
              </span>
            </div>
          </section>

          <!-- 因子雷达 -->
          <section class="sec">
            <h4 class="sec__title">威胁因子雷达</h4>
            <div ref="radarBoxRef" class="radar-box">
              <canvas ref="radarRef"></canvas>
              <p v-if="!hasRadarData" class="radar-empty">无因子数据</p>
            </div>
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
                  iface: 'evaluate_threat',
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

/* 定级块 */
.grade {
  display: flex;
  gap: 12px;
  align-items: center;
  /* 与身份行分割线脱开：指数环（62px）顶贴 border-bottom 视觉重合，整块下移 */
  margin-top: 10px;
}

.grade__num {
  font-size: 32px;
  font-weight: 900;
  line-height: 1;
  color: var(--orange);
  text-shadow: 0 0 14px rgba(255, 159, 67, 0.55);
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

.grade__asset {
  overflow: hidden;
  font-size: 11px;
  color: var(--orange);
  text-overflow: ellipsis;
  white-space: nowrap;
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

/* 雷达 */
.radar-box {
  position: relative;
  height: 150px;
}

.radar-box canvas {
  display: block;
}

.radar-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  pointer-events: none;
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
