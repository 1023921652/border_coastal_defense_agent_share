<script lang="ts" setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';

import { ZONE_KIND_LABELS } from '../constants/insight';

/**
 * V3 多目标态势海图（原生 canvas 自绘，绘制层次对齐原型）：径向渐变背景 →
 * 网格 → 旋转扫描线 → 警戒海域（想定 zones 多边形 + 基线折线）→ 尾迹 →
 * 目标标记（焦点亮/背景暗 + 十字脉冲 + ⚠ 告警）；点击最近目标置焦点。
 *
 * 视角双模式：默认自动 fit（目标∪防区∪基线居中，满宽跨度上限 80km 防
 * 缩太小）；拖动/滚轮/缩放按钮任一操作进入用户接管模式（userView），
 * 居中按钮置回 null 恢复自动跟随。拖动超 3px 阈值才算拖动（不误触点击）。
 *
 * 数据契约 V1.0：tracks/zones/border 均为经纬度（度）——入口统一投影为
 * 局部 km 平面（x 东 y 北，原点 121.62E/31.20N 指挥所，与 backend
 * script/knowledge 投影常数同源），绘制层全部消费 km。目标身份色取
 * colorMap（与队列/矩阵/W7 同源）；想定为静态数据（启动期一次拉取，缺席
 * 时跳过海域层照常渲染）。原型的计划航线/背景渔船/stageTag/banner/
 * 播放控制依赖模拟剧本数据，按范围裁定不实现。
 *
 * 性能约定：rAF 限 30fps + document.hidden 跳绘制 + ResizeObserver
 * 100ms 防抖 + DPR 缩放；尾迹每目标上限 40 点、目标消失即删。
 */
defineOptions({ name: 'HudSeaMap' });

const props = defineProps<{
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（亮态/十字/脉冲环） */
  focusTid?: null | string;
  /** 意图研判算子输出（焦点标签第二行意图名；缺席不画） */
  intentByTid?: Map<string, InsightApi_IntentSpanOut>;
  /** 想定（zones/border 静态数据源；null=拉取失败跳过海域层） */
  scenario?: InsightApi_C2Scenario | null;
  /** 剧本心跳（角落 HUD） */
  tick?: number;
  tracks: SimulationApi_TrackPoint[];
}>();

const emit = defineEmits<{ select: [uuid: string] }>();

type SimulationApi_TrackPoint = import('#/api').SimulationApi.TrackPoint;
type InsightApi_IntentSpanOut = import('#/api').InsightApi.IntentSpanOut;
type InsightApi_C2Scenario = import('#/api').InsightApi.C2Scenario;

/** 固定基础视口 km（目标/海域超界则 fit 包围盒扩张） */
const BASE_X = 30;
const BASE_Y = 25;
const TRAIL_MAX = 40;
const HIT_RADIUS_PX = 14;
/** 自动 fit 视口跨度上限 km（超出按该跨度居中——防大范围想定把目标缩成不可辨的点） */
const FIT_MAX_SPAN_KM = 80;
/** 用户缩放视口满宽跨度下/上限 km */
const SPAN_MIN_KM = 0.5;
const SPAN_MAX_KM = 400;
/** 位移超过该值（px）视为拖动，否则算点击 */
const DRAG_THRESHOLD_PX = 3;

// --- 经纬度 → 局部 km 投影（与 backend app/c2/knowledge.py 常数同源） ---
const ORIGIN_LON = 121.62;
const ORIGIN_LAT = 31.2;
const M_PER_DEG = 111_320;
const COS_LAT = Math.cos((31.2 * Math.PI) / 180);

function lonToX(lon: number): number {
  return ((lon - ORIGIN_LON) * M_PER_DEG * COS_LAT) / 1000;
}

function latToY(lat: number): number {
  return ((lat - ORIGIN_LAT) * M_PER_DEG) / 1000;
}

const canvasRef = ref<HTMLCanvasElement>();

/** 尾迹（非响应式：rAF 直读，避免每拍触发响应式开销） */
const trailMap = new Map<string, Array<{ x: number; y: number }>>();
/** 最近一帧 km→px 映射（点击命中换算用） */
let view = { cx: 0, cy: 0, scale: 1, w: 1, h: 1 };
/**
 * 用户接管视角（非 null 时 draw 采用，rAF 直读非响应式）：拖动/滚轮/缩放
 * 按钮任一操作进入；居中按钮置回 null 恢复自动 fit。
 */
let userView: null | { cx: number; cy: number; scale: number } = null;
/** 拖动中（cursor 样式切换） */
const panning = ref(false);
/** 本次按下是否发生了拖动（拦截拖动结束误触的 click） */
let dragMoved = false;
/** 拖动起点快照（px 屏幕坐标 + 起算视角中心） */
let dragStart: null | {
  cx: number;
  cy: number;
  px: number;
  py: number;
} = null;
/** 最近一帧目标屏幕坐标（命中检测） */
const screenPos = new Map<string, { sx: number; sy: number }>();

let rafId = 0;
let lastDrawAt = 0;
let resizeTimer: null | ReturnType<typeof setTimeout> = null;
let resizeObserver: null | ResizeObserver = null;

/** uuid → 意图研判算子输出（焦点标签第二行；渠道划分后告警归综合态势不画） */

function targetColor(uuid: string): string {
  return props.colorMap?.get(uuid) ?? '#00E5FF';
}

// --- 尾迹维护：watch tracks 引用变化（后端每拍给窗口式「每目标最近 N 点」，
// 替换式重建尾迹——追加式会跨拍重复叠点；目标消失（窗口 TTL 过期）整条删除 ---
watch(
  () => props.tracks,
  (list) => {
    const byUuid = new Map<string, Array<{ x: number; y: number }>>();
    for (const t of list ?? []) {
      if (
        !t ||
        !Number.isFinite(t.longitude) ||
        !Number.isFinite(t.latitude)
      ) {
        continue;
      }
      const arr = byUuid.get(t.uuid) ?? [];
      arr.push({ x: lonToX(t.longitude), y: latToY(t.latitude) });
      byUuid.set(t.uuid, arr);
    }
    for (const [uuid, arr] of byUuid) {
      trailMap.set(
        uuid,
        arr.length > TRAIL_MAX ? arr.slice(-TRAIL_MAX) : arr,
      );
    }
    for (const id of trailMap.keys()) {
      if (!byUuid.has(id)) trailMap.delete(id);
    }
  },
);

// --- 想定 zones 预解析（多边形顶点环经纬度 → km；异常单区跳过不拖垮整层） ---
interface ZoneShape {
  /** 多边形顶点环（局部 km） */
  points: Array<[number, number]>;
  /** 标签锚点（首个顶点） */
  anchor: [number, number];
  label: string;
}

const zoneShapes = computed<ZoneShape[]>(() => {
  const out: ZoneShape[] = [];
  for (const z of props.scenario?.zones ?? []) {
    try {
      const pts = (z.zonesCoordinates ?? []).filter(
        (p) =>
          Array.isArray(p) &&
          Number.isFinite(p[0]) &&
          Number.isFinite(p[1]),
      ) as Array<[number, number]>;
      if (pts.length < 3) continue;
      const km = pts.map(([lon, lat]) => [lonToX(lon), latToY(lat)] as [number, number]);
      out.push({
        anchor: km[0]!,
        label: z.name || (ZONE_KIND_LABELS[z.kind ?? ''] ?? ''),
        points: km,
      });
    } catch {
      /* 单区结构异常跳过 */
    }
  }
  return out;
});

/** 基线折线（经纬度投影 km；非法点过滤） */
const borderLine = computed(() =>
  (props.scenario?.border ?? [])
    .filter(
      (p): p is [number, number] =>
        Array.isArray(p) &&
        Number.isFinite(p[0]) &&
        Number.isFinite(p[1]),
    )
    .map(([lon, lat]) => [lonToX(lon), latToY(lat)] as [number, number]),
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
    if (
      !t ||
      !Number.isFinite(t.longitude) ||
      !Number.isFinite(t.latitude)
    ) {
      continue;
    }
    absorb(lonToX(t.longitude), latToY(t.latitude));
  }
  for (const z of zoneShapes.value) {
    for (const [x, y] of z.points) absorb(x, y);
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
    // fit 结果加下限：满宽跨度不超过 FIT_MAX_SPAN_KM（不缩太小看不清）
    scale: Math.max(
      Math.min(w / (maxX - minX), h / (maxY - minY)),
      w / FIT_MAX_SPAN_KM,
    ),
    w,
    h,
  };
}

/** 用户缩放边界：按满宽跨度 km 语义换算 scale 上下限（w 未就绪按 1 兜底防除零） */
function clampScale(s: number): number {
  const w = view.w || 1;
  return Math.min(Math.max(s, w / SPAN_MAX_KM), w / SPAN_MIN_KM);
}

/** 锚点保持缩放：屏幕 (px,py) 指向的 km 点缩放前后不动；非法输入直接返回 */
function zoomAt(px: number, py: number, factor: number) {
  const scale = clampScale((userView?.scale ?? view.scale) * factor);
  if (!Number.isFinite(scale) || scale <= 0) return;
  const ax = view.cx + (px - view.w / 2) / view.scale;
  const ay = view.cy - (py - view.h / 2) / view.scale;
  if (!Number.isFinite(ax) || !Number.isFinite(ay)) return;
  userView = {
    cx: ax - (px - view.w / 2) / scale,
    cy: ay + (py - view.h / 2) / scale,
    scale,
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
  // 网格步长自适应：满宽跨度内约 16 格以内（缩放跨度 0.5~400km 均有合适刻度）
  const spanKm = view.w / view.scale;
  const stepKm =
    [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50].find((s) => spanKm / s <= 16) ?? 50;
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

/** 警戒海域：zones 多边形（dashed 边 + 半透明填充 + 标签锚首顶点）+ 基线折线 */
function drawZones(ctx: CanvasRenderingContext2D) {
  ctx.save();
  for (const z of zoneShapes.value) {
    ctx.beginPath();
    z.points.forEach(([x, y], i) => {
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
    const { sx, sy } = kmToPx(z.anchor[0], z.anchor[1]);
    ctx.fillStyle = 'rgba(255, 159, 67, 0.9)';
    ctx.font = '10.5px sans-serif';
    ctx.fillText(z.label, sx + 6, sy - 6);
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
    const label = props.scenario?.borderLabel;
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
    if (
      !t ||
      !Number.isFinite(t.longitude) ||
      !Number.isFinite(t.latitude)
    ) {
      continue;
    }
    const { sx, sy } = kmToPx(lonToX(t.longitude), latToY(t.latitude));
    screenPos.set(t.uuid, { sx, sy });
    const isFocus = t.uuid === props.focusTid;
    const color = targetColor(t.uuid);

    // 航向矢量（V1.0 契约 heading 已删——尾迹末两点推算，0°=北=屏上方向；仅焦点）
    if (isFocus) {
      const trail = trailMap.get(t.uuid);
      const last = trail?.at(-1);
      const prev = trail?.at(-2);
      if (last && prev && (last.x !== prev.x || last.y !== prev.y)) {
        const rad = Math.atan2(last.x - prev.x, last.y - prev.y);
        ctx.strokeStyle = color;
        ctx.globalAlpha = 0.7;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.lineTo(sx + Math.sin(rad) * 16, sy - Math.cos(rad) * 16);
        ctx.stroke();
        ctx.globalAlpha = 1;
      }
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

      // 焦点标签：第一行 uuid（目标色加粗）、第二行意图（青，意图算子输出）
      ctx.fillStyle = color;
      ctx.font = 'bold 11px monospace';
      ctx.fillText(t.uuid, sx + 10 * dpr, sy - 6 * dpr);
      const intentLabel = props.intentByTid?.get(t.uuid)?.intent
        ?.primaryLabel;
      if (intentLabel) {
        ctx.fillStyle = 'rgba(0, 229, 255, 0.85)';
        ctx.font = '10px sans-serif';
        ctx.fillText(intentLabel, sx + 10 * dpr, sy + 8 * dpr);
      }
    } else {
      // 背景标签：uuid 灰（告警归综合态势顶栏 ticker，海图不画）
      ctx.fillStyle = 'rgba(216, 230, 245, 0.6)';
      ctx.font = '9.5px monospace';
      ctx.fillText(t.uuid, sx + 8 * dpr, sy - 5 * dpr);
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
  if (userView) {
    // 用户模式：直接采用接管视角（w/h 仍每帧重读，容器 resize 自然适配）
    view = { ...userView, w: view.w, h: view.h };
  } else {
    computeView();
  }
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

/** 事件坐标 → canvas 内局部坐标（rect 缺席返回 null） */
function canvasPos(
  e: PointerEvent | WheelEvent,
): null | { px: number; py: number } {
  const canvas = canvasRef.value;
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  return { px: e.clientX - rect.left, py: e.clientY - rect.top };
}

// --- 拖动平移（Pointer Events 统一鼠标/触摸单指；capture 防移出丢跟） ---
function onPointerDown(e: PointerEvent) {
  if (e.button !== 0) return; // 仅主键
  const pos = canvasPos(e);
  if (!pos) return;
  // 以当前视角快照起算（自动模式下即从当前 fit 视角无缝接管）
  dragStart = {
    cx: userView?.cx ?? view.cx,
    cy: userView?.cy ?? view.cy,
    px: pos.px,
    py: pos.py,
  };
  dragMoved = false;
  try {
    canvasRef.value?.setPointerCapture(e.pointerId);
  } catch {
    /* capture 失败不致命：pointerup 仍会触发 */
  }
}

function onPointerMove(e: PointerEvent) {
  if (!dragStart) return;
  const pos = canvasPos(e);
  if (!pos) return;
  const scale = userView?.scale ?? view.scale;
  if (!Number.isFinite(scale) || scale <= 0) return;
  const dx = pos.px - dragStart.px;
  const dy = pos.py - dragStart.py;
  if (!dragMoved && Math.hypot(dx, dy) <= DRAG_THRESHOLD_PX) return;
  dragMoved = true;
  panning.value = true;
  // 屏幕位移 → km（x 东 y 北，屏幕 y 轴反向）
  userView = {
    cx: dragStart.cx - dx / scale,
    cy: dragStart.cy + dy / scale,
    scale,
  };
}

function onPointerEnd() {
  dragStart = null;
  panning.value = false;
}

/** 滚轮缩放（指数步进平滑；deltaMode 非像素模式换算 ×33 防老浏览器跳变） */
function onWheel(e: WheelEvent) {
  e.preventDefault(); // 阻止页面滚动
  const pos = canvasPos(e);
  if (!pos) return;
  const delta = e.deltaMode === 0 ? e.deltaY : e.deltaY * 33;
  zoomAt(pos.px, pos.py, Math.exp(-delta * 0.0015));
}

function zoomIn() {
  zoomAt(view.w / 2, view.h / 2, 1.3);
}

function zoomOut() {
  zoomAt(view.w / 2, view.h / 2, 1 / 1.3);
}

/** 居中：退出用户模式，恢复自动 fit 跟随 */
function recenter() {
  userView = null;
}

function onClick(e: MouseEvent) {
  if (dragMoved) {
    dragMoved = false;
    return; // 拖动结束的那次 click 不触发目标选中
  }
  const canvas = canvasRef.value;
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const px = e.clientX - rect.left;
  const py = e.clientY - rect.top;
  let best: null | { d: number; uuid: string } = null;
  for (const [uuid, { sx, sy }] of screenPos) {
    const d = Math.hypot(sx - px, sy - py);
    if (d <= HIT_RADIUS_PX && (!best || d < best.d)) best = { d, uuid };
  }
  if (best) emit('select', best.uuid);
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
  canvas.addEventListener('pointerdown', onPointerDown);
  canvas.addEventListener('pointermove', onPointerMove);
  canvas.addEventListener('pointerup', onPointerEnd);
  canvas.addEventListener('pointercancel', onPointerEnd);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  rafId = requestAnimationFrame(loop);
});

onUnmounted(() => {
  cancelAnimationFrame(rafId);
  if (resizeTimer) clearTimeout(resizeTimer);
  resizeObserver?.disconnect();
  resizeObserver = null;
  const canvas = canvasRef.value;
  if (canvas) {
    canvas.removeEventListener('click', onClick);
    canvas.removeEventListener('pointerdown', onPointerDown);
    canvas.removeEventListener('pointermove', onPointerMove);
    canvas.removeEventListener('pointerup', onPointerEnd);
    canvas.removeEventListener('pointercancel', onPointerEnd);
    canvas.removeEventListener('wheel', onWheel);
  }
  userView = null;
  dragStart = null;
  panning.value = false;
  trailMap.clear();
});
</script>

<template>
  <div class="map-wrap">
    <canvas
      ref="canvasRef"
      class="sea-map"
      :class="{ panning }"
    ></canvas>
    <div class="map-ctrl">
      <button class="mc-btn" title="放大" @click="zoomIn">＋</button>
      <button class="mc-btn" title="缩小" @click="zoomOut">－</button>
      <button
        class="mc-btn"
        title="居中（恢复自动视角）"
        @click="recenter"
      >
        ⌖
      </button>
    </div>
    <span class="map-hint">拖动平移 · 滚轮缩放 · 点击目标切换焦点</span>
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

.sea-map.panning {
  cursor: grabbing;
}

/* 视角控制按钮组（右上角竖排；canvas 兄弟层不穿透） */
.map-ctrl {
  position: absolute;
  top: 8px;
  right: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mc-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  font-family: monospace;
  font-size: 15px;
  line-height: 1;
  color: rgba(216, 230, 245, 0.78);
  background: rgba(13, 27, 48, 0.72);
  border: 1px solid rgba(0, 229, 255, 0.35);
  border-radius: 6px;
  cursor: pointer;
  transition:
    color 0.15s,
    border-color 0.15s,
    background 0.15s;
}

.mc-btn:hover {
  color: #00e5ff;
  background: rgba(0, 229, 255, 0.12);
  border-color: rgba(0, 229, 255, 0.8);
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
