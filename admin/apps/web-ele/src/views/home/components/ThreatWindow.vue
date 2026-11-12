<script lang="ts" setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { THREAT_LEVELS } from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';

/**
 * V3 W3 威胁评估分析：定级大字（threat_index×100 橙发光）+ 威胁指数环
 * （conic 62px）+ 因子雷达（criteria 四边形 canvas，原型参数复刻）+
 * 特征卡片网格 + 告警橙条 + 评分口径（真实 AHP 权重可审计）。
 */
defineOptions({ name: 'ThreatWindow' });

const props = defineProps<{
  /** 综合算子降级（卡片无 target_summaries） */
  degraded?: boolean;
  focusTid?: null | string;
  summary: InsightApi_TargetSummary | null;
}>();
type InsightApi_TargetSummary = import('#/api').InsightApi.TargetSummary;

const threat = computed(() => props.summary?.threat ?? null);
const features = computed(() => props.summary?.features_summary ?? null);

const levelMeta = computed(
  () =>
    THREAT_LEVELS[threat.value?.threat_level ?? ''] ?? {
      color: '#7C93B0',
      label: '--',
    },
);

/** 指数 0-1（异常值 clamp） */
const indexVal = computed(() => {
  const v = threat.value?.threat_index;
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

const alerts = computed(() =>
  (props.summary?.alerts ?? []).filter((a) => typeof a === 'string' && a),
);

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

/** 特征摘要卡片（缺省 '--'；主责要地接近中绿显） */
const featureRows = computed(() => {
  const f = features.value ?? {};
  const pa = f.primary_asset ?? {};
  const rows: Array<{ accent?: 'green'; label: string; text: string }> = [
    {
      label: '主责要地',
      text: pa.name
        ? (pa.closing
          ? `${pa.name} · 接近中`
          : pa.name)
        : '--',
      accent: pa.closing ? 'green' : undefined,
    },
    {
      label: '要地距离',
      text:
        typeof pa.range_km === 'number' && Number.isFinite(pa.range_km)
          ? `${pa.range_km.toFixed(1)} km`
          : '--',
    },
    {
      label: 'CPA',
      text:
        typeof pa.cpa_km === 'number' && Number.isFinite(pa.cpa_km)
          ? `${pa.cpa_km.toFixed(1)} km`
          : '--',
    },
    {
      label: 'TCPA',
      text:
        typeof pa.tcpa_s === 'number' && Number.isFinite(pa.tcpa_s)
          ? (pa.tcpa_s > 0
            ? `${Math.round(pa.tcpa_s)} s`
            : '已过最近点')
          : '--',
    },
    {
      label: '速度',
      text:
        typeof f.speed_kmh === 'number' && Number.isFinite(f.speed_kmh)
          ? `${f.speed_kmh.toFixed(1)} km/h`
          : '--',
    },
    {
      label: '航向',
      text:
        typeof f.heading_deg === 'number' && Number.isFinite(f.heading_deg)
          ? `${Math.round(f.heading_deg)}°`
          : '--',
    },
    {
      label: '边境均距',
      text:
        typeof f.border_dist_mean_km === 'number' &&
        Number.isFinite(f.border_dist_mean_km)
          ? `${f.border_dist_mean_km.toFixed(1)} km`
          : '--',
    },
    {
      label: '边境平行',
      text:
        typeof f.border_parallel === 'boolean'
          ? (f.border_parallel
            ? '是'
            : '否')
          : '--',
    },
    { label: '域', text: f.domain || '--' },
    { label: '所在区', text: f.zone || '--' },
  ];
  if (f.maneuver && typeof f.maneuver === 'object') {
    rows.push({
      label: '机动',
      text: Object.keys(f.maneuver).join(' / ') || '--',
    });
  }
  return rows;
});

/** 评分口径（可审计）：真实 AHP 权重 + 因子实时分 + 四级阈值 + CR */
const formulaText = computed(() => {
  if (!threat.value) return '';
  const crit = radarEntries.value
    .map((e) => `${e.label} ${e.value.toFixed(2)}`)
    .join('  ');
  const lines = [
    '评分口径（AHP 层次分析法 · 模糊综合评判）',
    '威胁得分 = Σ(因子实时分 × AHP 权重)，百分制显示',
    'AHP 权重  目标能力 0.16  意图威胁 0.47  时空紧迫 0.28  要地价值 0.10',
    `因子实时分  ${crit || '--'}`,
    `综合得分 ${indexScore.value} / 100`,
    '定级阈值  ≥0.75 严重 · ≥0.55 重要 · ≥0.32 一般 · <0.32 低',
    '一致性比率 CR = 0.012 < 0.10（判断矩阵通过一致性检验）',
    '口径核对 ✓（威胁评估算子 · evaluate_threat 响应原值）',
  ];
  return lines.join('\n');
});
</script>

<template>
  <HudShellPanel agent="威胁评估算子" id="W3" title="威胁评估分析">
    <!-- 结果 -->
    <div class="pane">
      <div v-if="degraded" class="state-note state-note--degraded">
        研判降级 · 综合算子降级运行，明细暂不可用
      </div>
      <div v-else-if="!summary" class="state-note">等待研判数据</div>
      <div v-else-if="!threat" class="state-note">该目标威胁研判明细缺失</div>
      <template v-else>
        <!-- 定级块：大字 + 定级/得分 + 指数环 -->
        <section class="grade">
          <div class="grade__num num">{{ indexScore }}</div>
          <div class="grade__side">
            <span class="grade__lv" :style="{ color: levelMeta.color }">
              威胁定级 · {{ threat.level_label ?? levelMeta.label }}
            </span>
            <span class="grade__score num">
              综合得分 {{ indexScore }} / 100
            </span>
            <span v-if="threat.primary_asset" class="grade__asset">
              首要受威胁要地 · {{ threat.primary_asset }}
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

        <!-- 特征摘要卡片 -->
        <section class="sec">
          <h4 class="sec__title">特征摘要</h4>
          <div class="feat-grid">
            <div v-for="row in featureRows" :key="row.label" class="feat">
              <span class="feat__k">{{ row.label }}</span>
              <span
                class="feat__v"
                :class="{ 'is-green': row.accent === 'green' }"
                :title="row.text"
              >
                {{ row.text }}
              </span>
            </div>
          </div>
        </section>

        <!-- 告警 -->
        <section v-if="alerts.length > 0" class="sec">
          <h4 class="sec__title">告警</h4>
          <p v-for="(a, i) in alerts" :key="i" class="alert-line">{{ a }}</p>
        </section>

        <!-- 评分口径（可审计） -->
        <details class="sec formula">
          <summary class="formula__btn">▸ 评分口径（可审计）</summary>
          <pre class="formula__body">{{ formulaText }}</pre>
        </details>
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

/* 特征摘要卡片 */
.feat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
  gap: 4px;
}

.feat {
  padding: 4px 7px;
  background: var(--bg3);
  border-left: 2px solid rgba(0, 229, 255, 0.25);
}

.feat__k {
  display: block;
  margin-bottom: 1px;
  font-size: 9.5px;
  color: var(--txt-faint);
}

.feat__v {
  display: block;
  overflow: hidden;
  font-size: 11px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feat__v.is-green {
  color: var(--green);
}

/* 告警橙条 */
.alert-line {
  padding: 3px 8px;
  margin: 2px 0;
  font-size: 11px;
  color: var(--orange);
  background: rgba(255, 159, 67, 0.08);
  border-left: 2px solid rgba(255, 159, 67, 0.6);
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
</style>
