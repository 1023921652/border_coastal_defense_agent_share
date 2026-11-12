<script lang="ts" setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';

import { ZONE_KIND_LABELS } from '../constants/insight';

/**
 * V3 多目标态势海图（原生 canvas 自绘，绘制层次对齐原型）：径向渐变背景 →
 * 网格 → 旋转扫描线 → 警戒海域（想定 zones 圆/带 + 基线折线）→ 尾迹 →
 * 目标标记（焦点亮/背景暗 + 十字脉冲 + ⚠ 告警）；点击最近目标置焦点。
 *
 * 真实数据坐标系沿用 km 直角坐标（x 东 y 北，原点指挥所）；目标身份色取
 * colorMap（与队列/矩阵/W7 同源）；想定为静态数据（启动期一次拉取，缺席
 * 时跳过海域层照常渲染）。原型的计划航线/背景渔船/stageTag/banner/
 * 播放控制依赖模拟剧本数据，按范围裁定不实现。
 *
 * 性能约定：rAF 限 30fps + document.hidden 跳绘制 + ResizeObserver
 * 100ms 防抖 + DPR 缩放；尾迹每目标上限 40 点、目标消失即删。
 */
defineOptions({ name: 'HudSeaMap' });

const props = defineProps<{
  /** 目标身份色（tid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（亮态/十字/脉冲环） */
  focusTid?: null | string;
  /** 想定（zones/border 静态数据源；null=拉取失败跳过海域层） */
  scenario?: InsightApi_C2Scenario | null;
  /** 态势卡目标（⚠ 告警与意图标签 join 用） */
  targets?: SimulationApi_CardTarget[];
  /** 剧本心跳（角落 HUD） */
  tick?: number;
  tracks: SimulationApi_TrackPoint[];
}>();

const emit = defineEmits<{ select: [tid: string] }>();

type SimulationApi_TrackPoint = import('#/api').SimulationApi.TrackPoint;
type SimulationApi_CardTarget = import('#/api').SimulationApi.CardTarget;
type InsightApi_C2Scenario = import('#/api').InsightApi.C2Scenario;

/** 固定基础视口 km（目标/海域超界则 fit 包围盒扩张） */
const BASE_X = 30;
const BASE_Y = 25;
const TRAIL_MAX = 40;
const HIT_RADIUS_PX = 14;

const canvasRef = ref<HTMLCanvasElement>();

/** 尾迹（非响应式：rAF 直读，避免每拍触发响应式开销） */
const trailMap = new Map<string, Array<{ x: number; y: number }>>();
/** 最近一帧 km→px 映射（点击命中换算用） */
let view = { cx: 0, cy: 0, scale: 1, w: 1, h: 1 };
/** 最近一帧目标屏幕坐标（命中检测） */
const screenPos = new Map<string, { sx: number; sy: number }>();

let rafId = 0;
let lastDrawAt = 0;
let resizeTimer: null | ReturnType<typeof setTimeout> = null;
let resizeObserver: null | ResizeObserver = null;

/** tid → 卡片目标（告警/意图标签/name join；线性小表每帧一次构建开销可忽略） */
const targetInfoMap = computed(() => {
  const m = new Map<string, SimulationApi_CardTarget>();
  for (const t of props.targets ?? []) {
    if (t?.tid) m.set(t.tid, t);
  }
  return m;
});

function targetColor(tid: string): string {
  return props.colorMap?.get(tid) ?? '#00E5FF';
}

// --- 尾迹维护：watch tracks 引用变化（每拍新数组） ---
watch(
  () => props.tracks,
  (list) => {
    const alive = new Set<string>();
    for (const t of list ?? []) {
      if (!t || !Number.isFinite(t.x) || !Number.isFinite(t.y)) continue;
      alive.add(t.target_id);
      const arr = trailMap.get(t.target_id) ?? [];
      arr.push({ x: t.x, y: t.y });
      if (arr.length > TRAIL_MAX) arr.splice(0, arr.length - TRAIL_MAX);
      trailMap.set(t.target_id, arr);
    }
    for (const id of trailMap.keys()) {
      if (!alive.has(id)) trailMap.delete(id);
    }
  },
);

// --- 想定 zones 预解析（静态数据一次展开；异常单区跳过不拖垮整层） ---
interface ZoneShape {
  /** 带状闭合多边形（km） */
  band?: Array<[number, number]>;
  label: string;
  /** 圆形（km） */
  circle?: { r: number; x: number; y: number };
}

const zoneShapes = computed<ZoneShape[]>(() => {
  const out: ZoneShape[] = [];
  for (const z of props.scenario?.zones ?? []) {
    try {
      const label =
        ZONE_KIND_LABELS[z.kind ?? ''] ?? z.name ?? '';
      if (
        Array.isArray(z.center) &&
        z.center.length === 2 &&
        typeof z.radius === 'number' &&
        z.radius > 0
      ) {
        out.push({
          circle: { r: z.radius, x: z.center[0]!, y: z.center[1]! },
          label: z.name || label,
        });
      } else if (
        Array.isArray(z.baseline) &&
        z.baseline.length >= 2 &&
        typeof z.band_width === 'number' &&
        z.band_width > 0
      ) {
        out.push({
          band: bandPolygon(z.baseline, z.band_width),
          label: z.name || label,
        });
      }
    } catch {
      /* 单区结构异常跳过 */
    }
  }
  return out;
});

/** 基线折线 ±band_width/2 法向偏移 → 闭合多边形（端点用单侧段法向） */
function bandPolygon(
  baseline: number[][],
  width: number,
): Array<[number, number]> {
  const pts = baseline.filter(
    (p) => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]),
  ) as Array<[number, number]>;
  if (pts.length < 2) return [];
  const half = width / 2;
  const normals: Array<[number, number]> = pts.map((_, i) => {
    const a = pts[Math.max(0, i - 1)]!;
    const b = pts[Math.min(pts.length - 1, i + 1)]!;
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    return [-dy / len, dx / len];
  });
  const upper = pts.map(
    (p, i) => [p[0]! + normals[i]![0]! * half, p[1]! + normals[i]![1]! * half] as [number, number],
  );
  const lower = pts
    .map(
      (p, i) => [p[0]! - normals[i]![0]! * half, p[1]! - normals[i]![1]! * half] as [number, number],
    )
    .toReversed();
  return [...upper, ...lower];
}

/** 基线折线（非法点过滤） */
const borderLine = computed(
  () =>
    (props.scenario?.border ?? []).filter(
      (p) => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]),
    ) as Array<[number, number]>,
);

/** 视口：基础窗口与（目标 + 海域）包围盒取并集 + 10% padding */
function computeView() {
  let minX = -BASE_X;
  let maxX = BASE_X;
  let minY = -BASE_Y;
  let maxY = BASE_Y;
  const absorb = (x: number, y: number) => {
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
    minY = Math.min(minY, y);
    maxY = Math.max(maxY, y);
  };
  for (const t of props.tracks ?? []) {
    if (!Number.isFinite(t?.x) || !Number.isFinite(t?.y)) continue;
    absorb(t.x, t.y);
  }
  for (const z of zoneShapes.value) {
    if (z.circle) {
      absorb(z.circle.x - z.circle.r, z.circle.y - z.circle.r);
      absorb(z.circle.x + z.circle.r, z.circle.y + z.circle.r);
    }
    for (const [x, y] of z.band ?? []) absorb(x, y);
  }
  for (const [x, y] of borderLine.value) absorb(x, y);

  const padX = (maxX - minX) * 0.1 || 1;
  const padY = (maxY - minY) * 0.1 || 1;
  minX -= padX;
  maxX += padX;
  minY -= padY;
  maxY += padY;
  const { w, h } = view;
  view = {
    cx: (minX + maxX) / 2,
    cy: (minY + maxY) / 2,
    scale: Math.min(w / (maxX - minX), h / (maxY - minY)),
    w,
    h,
  };
}

function kmToPx(x: number, y: number) {
  return {
    sx: view.w / 2 + (x - view.cx) * view.scale,
    sy: view.h / 2 - (y - view.cy) * view.scale,
  };
}

// --- 绘制层次 ---
function drawGrid(ctx: CanvasRenderingContext2D) {
  ctx.strokeStyle = 'rgba(0, 229, 255, 0.06)';
  ctx.lineWidth = 1;
  const kmPerPx = 1 / view.scale;
  const stepKm = kmPerPx > 8 ? 10 : 5;
  const x0 = view.cx - view.w / 2 / view.scale;
  const x1 = view.cx + view.w / 2 / view.scale;
  const y0 = view.cy - view.h / 2 / view.scale;
  const y1 = view.cy + view.h / 2 / view.scale;
  ctx.beginPath();
  for (let gx = Math.ceil(x0 / stepKm) * stepKm; gx <= x1; gx += stepKm) {
    const { sx } = kmToPx(gx, 0);
    ctx.moveTo(sx, 0);
    ctx.lineTo(sx, view.h);
  }
  for (let gy = Math.ceil(y0 / stepKm) * stepKm; gy <= y1; gy += stepKm) {
    const { sy } = kmToPx(0, gy);
    ctx.moveTo(0, sy);
    ctx.lineTo(view.w, sy);
  }
  ctx.stroke();

  // 原点指挥所十字标
  const { sx, sy } = kmToPx(0, 0);
  ctx.strokeStyle = 'rgba(0, 229, 255, 0.4)';
  ctx.beginPath();
  ctx.moveTo(sx - 7, sy);
  ctx.lineTo(sx + 7, sy);
  ctx.moveTo(sx, sy - 7);
  ctx.lineTo(sx, sy + 7);
  ctx.stroke();
}

function drawSweep(ctx: CanvasRenderingContext2D, now: number) {
  const angle = (now / 1400) % (Math.PI * 2);
  const cx = view.w * 0.45;
  const cy = view.h * 0.45;
  const radius = view.w * 0.42;
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(angle);
  try {
    const grad = ctx.createConicGradient
      ? ctx.createConicGradient(0, 0, 0)
      : null;
    if (grad) {
      grad.addColorStop(0, 'rgba(0, 229, 255, 0.25)');
      grad.addColorStop(0.12, 'rgba(0, 229, 255, 0)');
      grad.addColorStop(1, 'rgba(0, 229, 255, 0)');
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.arc(0, 0, radius, 0, Math.PI * 2);
      ctx.fill();
    }
  } catch {
    /* conic 不支持时跳过扇形渐变 */
  }
  ctx.strokeStyle = 'rgba(0, 229, 255, 0.3)';
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(radius, 0);
  ctx.stroke();
  ctx.restore();
}

/** 警戒海域：圆（dashed circle + 半透明填充 + 标签）/ 带（法向偏移多边形）+ 基线折线 */
function drawZones(ctx: CanvasRenderingContext2D) {
  ctx.save();
  for (const z of zoneShapes.value) {
    if (z.circle) {
      const { sx, sy } = kmToPx(z.circle.x, z.circle.y);
      const rPx = z.circle.r * view.scale;
      ctx.beginPath();
      ctx.fillStyle = 'rgba(255, 159, 67, 0.06)';
      ctx.strokeStyle = 'rgba(255, 159, 67, 0.55)';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([8, 6]);
      ctx.arc(sx, sy, rPx, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(255, 159, 67, 0.9)';
      ctx.font = '10.5px sans-serif';
      ctx.fillText(z.label, sx + 8, sy - rPx - 4);
    } else if (z.band && z.band.length > 2) {
      ctx.beginPath();
      z.band.forEach(([x, y], i) => {
        const { sx, sy } = kmToPx(x, y);
        if (i === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      });
      ctx.closePath();
      ctx.fillStyle = 'rgba(255, 159, 67, 0.06)';
      ctx.strokeStyle = 'rgba(255, 159, 67, 0.55)';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([8, 6]);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);
      const mid = z.band[Math.floor(z.band.length / 4)]!;
      const { sx, sy } = kmToPx(mid[0], mid[1]);
      ctx.fillStyle = 'rgba(255, 159, 67, 0.9)';
      ctx.font = '10.5px sans-serif';
      ctx.fillText(z.label, sx + 6, sy - 6);
    }
  }

  const border = borderLine.value;
  if (border.length >= 2) {
    ctx.beginPath();
    border.forEach(([x, y], i) => {
      const { sx, sy } = kmToPx(x, y);
      if (i === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.strokeStyle = 'rgba(255, 159, 67, 0.45)';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.stroke();
    ctx.setLineDash([]);
    const label = props.scenario?.border_label;
    if (label) {
      const first = border[0]!;
      const { sx, sy } = kmToPx(first[0], first[1]);
      ctx.fillStyle = 'rgba(255, 159, 67, 0.75)';
      ctx.font = '10px sans-serif';
      ctx.fillText(label, sx + 6, sy - 6);
    }
  }
  ctx.restore();
}

/** 尾迹：焦点目标色加粗 / 背景目标暗灰细线（逐段透明度衰减） */
function drawTrails(ctx: CanvasRenderingContext2D) {
  const dpr = window.devicePixelRatio || 1;
  for (const [tid, arr] of trailMap) {
    if (arr.length < 2) continue;
    const isFocus = tid === props.focusTid;
    const color = isFocus
      ? targetColor(tid)
      : 'rgba(122, 147, 176, 0.22)';
    ctx.strokeStyle = color;
    ctx.lineWidth = isFocus ? 1.4 * dpr : 1;
    for (let i = 1; i < arr.length; i++) {
      const p0 = kmToPx(arr[i - 1]!.x, arr[i - 1]!.y);
      const p1 = kmToPx(arr[i]!.x, arr[i]!.y);
      ctx.globalAlpha = isFocus ? (i / arr.length) * 0.5 : 1;
      ctx.beginPath();
      ctx.moveTo(p0.sx, p0.sy);
      ctx.lineTo(p1.sx, p1.sy);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }
}

/** 目标标记：焦点亮（大圆 + 十字 + 脉冲圈 + 双行标签）/ 背景暗（小圆 + 灰标签 + ⚠ 告警） */
function drawMarkers(ctx: CanvasRenderingContext2D, now: number) {
  const dpr = window.devicePixelRatio || 1;
  screenPos.clear();
  for (const t of props.tracks ?? []) {
    if (!Number.isFinite(t?.x) || !Number.isFinite(t?.y)) continue;
    const { sx, sy } = kmToPx(t.x, t.y);
    screenPos.set(t.target_id, { sx, sy });
    const isFocus = t.target_id === props.focusTid;
    const color = targetColor(t.target_id);
    const info = targetInfoMap.value.get(t.target_id);

    // 尾迹方向 heading 矢量（0°=北=屏上方向，仅焦点）
    if (isFocus && Number.isFinite(t.heading)) {
      const rad = ((t.heading ?? 0) * Math.PI) / 180;
      ctx.strokeStyle = color;
      ctx.globalAlpha = 0.7;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(sx, sy);
      ctx.lineTo(sx + Math.sin(rad) * 16, sy - Math.cos(rad) * 16);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }

    // 目标圆点（焦点 5px 实色 / 背景 3.4px 半透明）+ 敌我描边
    ctx.globalAlpha = isFocus ? 1 : 0.75;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(sx, sy, (isFocus ? 5 : 3.4) * dpr, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    if (t.iff && t.iff !== 'unknown') {
      ctx.strokeStyle =
        t.iff === 'hostile' ? '#FF4757' : '#2ECC71';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(sx, sy, (isFocus ? 7.5 : 5.5) * dpr, 0, Math.PI * 2);
      ctx.stroke();
    }

    if (isFocus) {
      // 焦点十字 ±8px
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(sx - 8 * dpr, sy);
      ctx.lineTo(sx + 8 * dpr, sy);
      ctx.moveTo(sx, sy - 8 * dpr);
      ctx.lineTo(sx, sy + 8 * dpr);
      ctx.stroke();

      // 焦点脉冲圈
      const pulse = (now / 900) % 1;
      ctx.globalAlpha = 1 - pulse;
      ctx.strokeStyle = color;
      ctx.beginPath();
      ctx.arc(sx, sy, (6 + pulse * 16) * dpr, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = 1;

      // 焦点标签：第一行 tid（目标色加粗）、第二行意图（青）
      ctx.fillStyle = color;
      ctx.font = 'bold 11px monospace';
      ctx.fillText(t.target_id, sx + 10 * dpr, sy - 6 * dpr);
      if (info?.intent_label) {
        ctx.fillStyle = 'rgba(0, 229, 255, 0.85)';
        ctx.font = '10px sans-serif';
        ctx.fillText(info.intent_label, sx + 10 * dpr, sy + 8 * dpr);
      }
    } else {
      // 背景标签：tid 灰 + 告警 ⚠ 红
      ctx.fillStyle = 'rgba(216, 230, 245, 0.6)';
      ctx.font = '9.5px monospace';
      ctx.fillText(t.target_id, sx + 8 * dpr, sy - 5 * dpr);
      const alert = info?.alerts?.[0];
      if (alert) {
        ctx.fillStyle = '#FF4757';
        ctx.font = '9px sans-serif';
        ctx.fillText(`⚠ ${alert}`, sx + 8 * dpr, sy + 9 * dpr);
      }
    }
  }
}

function drawHudCorner(ctx: CanvasRenderingContext2D) {
  ctx.fillStyle = 'rgba(0, 229, 255, 0.75)';
  ctx.font = '11px monospace';
  ctx.fillText(`目标 ${screenPos.size}`, 8, 16);
  ctx.fillStyle = 'rgba(122, 147, 176, 0.8)';
  const tickText = `TICK ${props.tick ?? 0}`;
  ctx.fillText(tickText, view.w - ctx.measureText(tickText).width - 8, view.h - 8);
}

function drawEmpty(ctx: CanvasRenderingContext2D) {
  ctx.fillStyle = 'rgba(122, 147, 176, 0.6)';
  ctx.font = '12px monospace';
  ctx.textAlign = 'center';
  ctx.fillText('暂无航迹数据', view.w / 2, view.h / 2);
  ctx.textAlign = 'start';
}

function draw(now: number) {
  const canvas = canvasRef.value;
  const ctx = canvas?.getContext('2d');
  if (!canvas || !ctx) return;
  view.w = canvas.clientWidth;
  view.h = canvas.clientHeight;
  computeView();
  ctx.clearRect(0, 0, view.w, view.h);

  // 径向渐变背景
  const bg = ctx.createRadialGradient(
    view.w / 2,
    view.h / 2,
    0,
    view.w / 2,
    view.h / 2,
    view.w * 0.7,
  );
  bg.addColorStop(0, '#0C1830');
  bg.addColorStop(1, '#070B14');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, view.w, view.h);

  drawGrid(ctx);
  drawSweep(ctx, now);
  drawZones(ctx);
  drawTrails(ctx);
  drawMarkers(ctx, now);
  drawHudCorner(ctx);
  if (screenPos.size === 0) drawEmpty(ctx);
}

function loop(now: number) {
  rafId = requestAnimationFrame(loop);
  if (now - lastDrawAt < 33) return; // 限 30fps
  if (document.hidden) return;
  lastDrawAt = now;
  draw(now);
}

/** DPR 尺寸同步（css 尺寸 → 物理像素 + setTransform） */
function syncCanvasSize() {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (!w || !h) return;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext('2d');
  ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function onClick(e: MouseEvent) {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const px = e.clientX - rect.left;
  const py = e.clientY - rect.top;
  let best: null | { d: number; tid: string } = null;
  for (const [tid, { sx, sy }] of screenPos) {
    const d = Math.hypot(sx - px, sy - py);
    if (d <= HIT_RADIUS_PX && (!best || d < best.d)) best = { d, tid };
  }
  if (best) emit('select', best.tid);
}

onMounted(() => {
  const canvas = canvasRef.value;
  if (!canvas) return;
  syncCanvasSize();
  resizeObserver = new ResizeObserver(() => {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(syncCanvasSize, 100);
  });
  resizeObserver.observe(canvas);
  canvas.addEventListener('click', onClick);
  rafId = requestAnimationFrame(loop);
});

onUnmounted(() => {
  cancelAnimationFrame(rafId);
  if (resizeTimer) clearTimeout(resizeTimer);
  resizeObserver?.disconnect();
  resizeObserver = null;
  canvasRef.value?.removeEventListener('click', onClick);
  trailMap.clear();
});
</script>

<template>
  <div class="map-wrap">
    <canvas ref="canvasRef" class="sea-map"></canvas>
    <span class="map-hint">点击海图目标切换焦点</span>
  </div>
</template>

<style scoped>
.map-wrap {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
}

.sea-map {
  display: block;
  width: 100%;
  height: 100%;
  cursor: crosshair;
}

.map-hint {
  position: absolute;
  top: 6px;
  left: 8px;
  font-size: 9.5px;
  letter-spacing: 1px;
  color: var(--txt-faint);
  pointer-events: none;
}
</style>
