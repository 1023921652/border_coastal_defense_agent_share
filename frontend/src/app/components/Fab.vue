<template>
  <button
    v-if="!settings.panelOpen"
    ref="fabRef"
    class="ba-v3-fab"
    :class="{
      'ba-v3-fab-dragging': isDragging,
      'ba-v3-fab-dock-left': dockedSide === 'left',
      'ba-v3-fab-dock-right': dockedSide === 'right',
    }"
    :style="fabStyle"
    title="边海防智能助手"
    aria-label="边海防智能助手"
    :aria-expanded="dockedSide !== null"
    @pointerdown="onPointerDown"
  >
    <!-- 盾牌 SVG：FAB 始终保持圆形，docked 时随 FAB 整体推出视口 -->
    <svg class="ba-v3-fab-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z" />
    </svg>
  </button>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useSettingsStore } from '@/core/stores/settings'

const settings = useSettingsStore()

const fabRef = ref<HTMLButtonElement | null>(null)
const isDragging = ref(false)
// 吸附态：'left' / 'right' / null（自由态）
const dockedSide = ref<'left' | 'right' | null>(null)

// 自由态位置：null = 未固化（首次拖动时从 DOM rect 读取）
const pos = ref<{ left: number; top: number } | null>(null)

// ===== 常量 =====
const FAB_SIZE = 58          // 圆形 FAB 边长（始终不变）
const DEFAULT_OFFSET = 28    // 默认贴边偏移（右下角）
const DOCK_THRESHOLD = 30    // 拖动结束时距左右视口边缘 ≤30px 触发吸附
const DRAG_THRESHOLD = 5     // ≤5px 视为点击，>5px 视为拖动
const DOCK_REVEAL = 8        // docked 时露出的圆角宽度（半隐藏：FAB 推出视口 50px，留 8px 弧）

const fabStyle = computed(() => {
  // pos 为空：默认右下角静态布局（用 right/bottom）
  if (!pos.value) {
    return { right: `${DEFAULT_OFFSET}px`, bottom: `${DEFAULT_OFFSET}px` }
  }
  // pos 已固化：用 left/top（docked 时 left=0 或 vw-DOCK_W，CSS transform 滑出）
  return { left: `${pos.value.left}px`, top: `${pos.value.top}px` }
})

// ===== 持久化（防抖 200ms） =====
let saveTimer: ReturnType<typeof setTimeout> | null = null
function persistPosition() {
  if (saveTimer) clearTimeout(saveTimer)
  saveTimer = setTimeout(() => {
    try {
      settings.setFabPosition(pos.value?.left ?? null, pos.value?.top ?? null, dockedSide.value)
    } catch (e) {
      // localStorage quota / 跨域写入失败：仅 WARN，不阻塞交互
      console.warn('[Fab] persist position failed:', e)
    }
  }, 200)
}

// ===== 拖动状态机 =====
interface DragState {
  pointerId: number
  startX: number
  startY: number
  origLeft: number
  origTop: number
  moved: boolean
  wasDocked: 'left' | 'right' | null // 拖动开始时是否 docked：用于懒取消（点击场景不动）
}
let dragState: DragState | null = null

function onPointerDown(e: PointerEvent) {
  // 仅左键鼠标 / 触摸 / 笔允许拖动
  if (e.button !== 0 && e.pointerType === 'mouse') return

  const wasDocked = dockedSide.value // 记录但不立即修改

  // 默认位置首次拖动：从 DOM 位置固化坐标
  if (!pos.value) {
    const rect = fabRef.value?.getBoundingClientRect()
    if (rect) pos.value = { left: rect.left, top: rect.top }
  }

  // 拖动起点 = 用户眼前的视觉位置：docked hover 滑出态的 rect.left 含
  // translateX（及 0.25s 过渡中间态），以此起算保证解 dock 瞬间无回跳。
  // rect 缺失（ref 未挂载防御）兜底基态几何；触摸无 hover 时 rect.left 即基态。
  // 自由态仍用 pos（避免 hover scale 的亚像素抖动混入整数坐标）
  const vw = window.innerWidth
  const rect = fabRef.value?.getBoundingClientRect()
  const origLeft =
    wasDocked && rect
      ? Math.round(rect.left)
      : wasDocked === 'left'
        ? -(FAB_SIZE - DOCK_REVEAL)
        : wasDocked === 'right'
          ? vw - DOCK_REVEAL
          : (pos.value?.left ?? 0)
  const origTop = pos.value?.top ?? 0

  dragState = {
    pointerId: e.pointerId,
    startX: e.clientX,
    startY: e.clientY,
    origLeft,
    origTop,
    moved: false,
    wasDocked,
  }

  // setPointerCapture：锁定指针，鼠标移出窗口仍可收到 pointermove/up
  try {
    fabRef.value?.setPointerCapture(e.pointerId)
  } catch (err) {
    console.warn('[Fab] setPointerCapture failed:', err)
  }
  fabRef.value?.addEventListener('pointermove', onPointerMove)
  fabRef.value?.addEventListener('pointerup', onPointerUp)
  fabRef.value?.addEventListener('pointercancel', onPointerUp)
}

function onPointerMove(e: PointerEvent) {
  if (!dragState) return
  const dx = e.clientX - dragState.startX
  const dy = e.clientY - dragState.startY
  // 5px 阈值内不进入拖动（防误触）
  if (!dragState.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
  if (!dragState.moved) {
    dragState.moved = true
    isDragging.value = true
    // 真正进入拖动才取消 dock；点击场景（< 5px）保持 docked，FAB 不跳
    if (dragState.wasDocked) {
      dockedSide.value = null
    }
  }
  const vw = window.innerWidth
  const vh = window.innerHeight
  // 允许 FAB 拖到 docked 半隐藏位置（部分超出视口），释放时再决定吸附或自由态归位
  const minLeft = -(FAB_SIZE - DOCK_REVEAL) // -50
  const maxLeft = vw - DOCK_REVEAL           // vw-8
  pos.value = {
    left: Math.max(minLeft, Math.min(maxLeft, dragState.origLeft + dx)),
    top: Math.max(0, Math.min(vh - FAB_SIZE, dragState.origTop + dy)),
  }
}

function onPointerUp(_e: PointerEvent) {
  if (!dragState) return
  const wasDragging = dragState.moved
  const pointerId = dragState.pointerId
  dragState = null
  isDragging.value = false

  fabRef.value?.removeEventListener('pointermove', onPointerMove)
  fabRef.value?.removeEventListener('pointerup', onPointerUp)
  fabRef.value?.removeEventListener('pointercancel', onPointerUp)
  try {
    fabRef.value?.releasePointerCapture(pointerId)
  } catch {
    // 旧浏览器 / 已释放：忽略
  }

  if (!wasDragging) {
    // 点击：直接打开 panel；docked 状态保持原值（panel 关闭后 FAB 仍 docked）
    settings.setPanelOpen(true)
    persistPosition()
    return
  }

  // 拖动结束：检查左右吸附
  if (pos.value) {
    const vw = window.innerWidth
    const center = pos.value.left + FAB_SIZE / 2
    if (center <= DOCK_THRESHOLD) {
      dockedSide.value = 'left'
      pos.value.left = -(FAB_SIZE - DOCK_REVEAL)
    } else if (center >= vw - DOCK_THRESHOLD) {
      dockedSide.value = 'right'
      pos.value.left = vw - DOCK_REVEAL
    } else {
      dockedSide.value = null
      // 自由态归位：拖动中可能停在 [-50, 0) 或 (vw-58, vw-8] 的半隐藏位置
      // 自由态不允许半隐藏，强制 clamp 到严格视口内
      pos.value.left = Math.max(0, Math.min(vw - FAB_SIZE, pos.value.left))
    }
  }
  persistPosition()
}

// ===== resize 同步 =====
function onWindowResize() {
  if (!pos.value) return
  const vw = window.innerWidth
  const vh = window.innerHeight
  if (dockedSide.value === 'left') {
    pos.value.left = -(FAB_SIZE - DOCK_REVEAL)
    pos.value.top = Math.max(0, Math.min(vh - FAB_SIZE, pos.value.top))
  } else if (dockedSide.value === 'right') {
    pos.value.left = vw - DOCK_REVEAL
    pos.value.top = Math.max(0, Math.min(vh - FAB_SIZE, pos.value.top))
  } else {
    pos.value.left = Math.max(0, Math.min(vw - FAB_SIZE, pos.value.left))
    pos.value.top = Math.max(0, Math.min(vh - FAB_SIZE, pos.value.top))
  }
}

// ===== 启动期还原持久化位置 =====
function loadPersistedPosition() {
  try {
    const left = settings.fabLeft
    const top = settings.fabTop
    const side = settings.fabDocked
    if (side === 'left' || side === 'right') {
      dockedSide.value = side
    }
    if (
      typeof left === 'number' &&
      typeof top === 'number' &&
      !Number.isNaN(left) &&
      !Number.isNaN(top)
    ) {
      const vw = window.innerWidth
      const vh = window.innerHeight
      // docked 时持久化的 left 与视口尺寸强相关（半隐藏几何），不能直接 clamp；
      // 重新按当前视口计算贴边位置（与 onWindowResize 同款逻辑）
      if (side === 'left') {
        pos.value = {
          left: -(FAB_SIZE - DOCK_REVEAL),
          top: Math.max(0, Math.min(vh - FAB_SIZE, top)),
        }
      } else if (side === 'right') {
        pos.value = {
          left: vw - DOCK_REVEAL,
          top: Math.max(0, Math.min(vh - FAB_SIZE, top)),
        }
      } else {
        pos.value = {
          left: Math.max(0, Math.min(vw - FAB_SIZE, left)),
          top: Math.max(0, Math.min(vh - FAB_SIZE, top)),
        }
      }
    }
  } catch (e) {
    console.warn('[Fab] load persisted position failed:', e)
  }
}

onMounted(() => {
  loadPersistedPosition()
  window.addEventListener('resize', onWindowResize)
})

onBeforeUnmount(() => {
  // 防 listener 泄漏 / 拖动中 unmount 残留状态
  fabRef.value?.removeEventListener('pointermove', onPointerMove)
  fabRef.value?.removeEventListener('pointerup', onPointerUp)
  fabRef.value?.removeEventListener('pointercancel', onPointerUp)
  window.removeEventListener('resize', onWindowResize)
  if (saveTimer) clearTimeout(saveTimer)
})
</script>

<style scoped lang="scss">
// 圆形态基样式：自由态 + docked hover 滑出态共用
.ba-v3-fab {
  position: fixed;
  width: 58px;
  height: 58px;
  border-radius: var(--ba-radius-pill);
  // 品牌装饰件：从 accent.brand 派生（hover 档 color-mix 加深），不消费
  // --ba-button-*——按钮组（实心/朴素）配置调整不影响 FAB（冻结决策）
  background: linear-gradient(
    135deg,
    var(--ba-accent-brand) 0%,
    color-mix(in srgb, var(--ba-accent-brand) 85%, #000) 100%
  );
  // 跨主题恒定：三预设 accent.brand 均为饱和深色，白色与 accent 派生色统一
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: grab;
  box-shadow: var(--ba-shadow-md), 0 0 0 0 var(--ba-brand-glow);
  z-index: 99999;
  border: none;
  // transform 与尺寸/圆角分别 transition：拖动期 .ba-v3-fab-dragging 会整体禁用
  transition:
    transform 0.25s ease-out,
    width 0.25s ease-out,
    height 0.25s ease-out,
    border-radius 0.25s ease-out,
    box-shadow 0.3s;
  animation: ba-v3-fab-pulse 3s ease-in-out infinite;
  // 触摸：阻止页面滚动 / 长按选中
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
}

.ba-v3-fab-icon {
  width: 26px;
  height: 26px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  pointer-events: none; // 让 SVG 不拦截 pointer，hover 命中由 button 整体判定
  // 跨主题恒定：FAB 底为 accent.brand 派生渐变（三预设均饱和深色），盾牌统一白色
  color: #ffffff;
}

.ba-v3-fab:hover {
  transform: scale(1.05);
  box-shadow: 0 8px 32px var(--ba-brand-glow);
}

.ba-v3-fab:focus-visible {
  outline: 2px solid #fff;
  outline-offset: 4px;
}

// 拖动中：禁所有 transition + pulse，避免跟随鼠标滞后
.ba-v3-fab-dragging {
  transition: none !important;
  // 压掉 hover scale（.ba-v3-fab:hover 特异度更高，须 !important）：拖动期
  // left/top 与视觉位置严格 1:1，解 dock 同帧也不产生 scale 瞬移
  transform: none !important;
  cursor: grabbing;
  animation: none;
}

// ===== docked 半圆隐藏（左/右吸附基态） =====
// FAB 形态保持 58×58 圆形不变；pos.left 由 JS 推到 -50（左）/vw-8（右），圆形大部分出视口
// hover 时用 transform 把 FAB 平移滑入视口；终态必须覆盖原 hover 区，否则 mouseleave 循环
.ba-v3-fab-dock-left,
.ba-v3-fab-dock-right {
  animation: none;
  cursor: pointer;
}

// hover 滑出：docked-left [-50, 8] → translateX(50) → [0, 58]（紧贴左边缘完整显示）
// 终态 [0, 58] 覆盖原 hover 区 [0, 8] → 鼠标位置始终命中 → hover 稳定
.ba-v3-fab-dock-left:hover {
  transform: translateX(50px);
}

// docked-right [vw-8, vw+50] → translateX(-50) → [vw-58, vw]
// 终态 [vw-58, vw] 覆盖原 hover 区 [vw-8, vw]
.ba-v3-fab-dock-right:hover {
  transform: translateX(-50px);
}

// 滑回延迟 200ms（鼠标轨迹短暂经过露出弧时防抖动，离开后 200ms 才开始滑回）
.ba-v3-fab-dock-left:not(:hover),
.ba-v3-fab-dock-right:not(:hover) {
  transition-delay: 0.2s;
}

@keyframes ba-v3-fab-pulse {
  0%,
  100% {
    box-shadow: 0 4px 20px var(--ba-brand-glow),
      0 0 0 0 color-mix(in srgb, var(--ba-accent-brand) 20%, transparent);
  }
  50% {
    // 扩散端点全透明：动画插值终点，字面量 transparent
    box-shadow: 0 4px 20px var(--ba-brand-glow), 0 0 0 10px transparent;
  }
}

// a11y：减少动效偏好
@media (prefers-reduced-motion: reduce) {
  .ba-v3-fab {
    animation: none;
    transition: none;
  }
  .ba-v3-fab:hover {
    transform: none;
  }
  // docked hover 仍保留位置滑出（视觉必要），仅去掉过渡动画
  .ba-v3-fab-dock-left:hover {
    transform: translateX(50px);
  }
  .ba-v3-fab-dock-right:hover {
    transform: translateX(-50px);
  }
}
</style>
