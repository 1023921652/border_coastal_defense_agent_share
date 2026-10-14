// 卡片浮动窗口管理：拖动 / 堆叠 / 激活置顶（P0 / P1 / COA 三卡共用）
//
// 语义「默认流 + 拖动即出流」：未拖动的卡留在 stack flex 流内（保持居中纵排
// 默认布局）；首次拖动超阈值时快照视口坐标转 fixed 定位，此后自由摆放不回
// 流——流内剩余卡重排让位，已摆放的卡不因其它卡增删而跳动。拖到一起即自
// 然堆叠（无需吸附）；pointerdown 激活即置顶（拖动把手为卡头标题栏，卡内
// 按钮/表格与拖动零冲突）。
import { onUnmounted, reactive, type CSSProperties } from 'vue'

export type CardKind = 'coa' | 'alarm' | 'p1' | 'inspect'

interface CardWinState {
  /** 已拖动 → 脱离默认流，fixed 定位 */
  dragged: boolean
  /** fixed left/top（视口 px） */
  x: number
  y: number
  /** 当前层叠序（流内卡须 position:relative 才生效） */
  z: number
  /** 首次拖动快照的卡尺寸（视口 clamp 依据） */
  w: number
  h: number
}

/** 卡至少留多少边缘在视口内（拖不丢，随时可抓回） */
const KEEP_VISIBLE_PX = 80
/** 页面级层叠纪律：glow 89 之下、三卡 90 起、归一化上限 96（≤100） */
const Z_BASE = 90
const Z_MAX = 96
/** 拖动启动阈值（px）：区分头部点击与拖动 */
const DRAG_THRESHOLD_PX = 3

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(v, lo), Math.max(lo, hi))
}

interface DragState {
  kind: CardKind
  pointerId: number
  /** pointer 相对卡左上角的偏移 */
  offX: number
  offY: number
  /** pointerdown 起点（阈值判定） */
  startX: number
  startY: number
  started: boolean
}

export function useCardWindows() {
  const cardWins = reactive<Record<CardKind, CardWinState>>({
    // 初始 z 保持既有视觉：COA 最上、P0 次之、P1/回看最下（弹出时主动置顶）
    coa: { dragged: false, x: 0, y: 0, z: 92, w: 0, h: 0 },
    alarm: { dragged: false, x: 0, y: 0, z: 91, w: 0, h: 0 },
    p1: { dragged: false, x: 0, y: 0, z: 90, w: 0, h: 0 },
    inspect: { dragged: false, x: 0, y: 0, z: 90, w: 0, h: 0 },
  })

  let zTop = 92
  let drag: DragState | null = null

  /** 激活置顶；zTop 超上限时按当前相对序归一化回 90 起（防无限增长） */
  function bringToFront(kind: CardKind): void {
    const win = cardWins[kind]
    if (win.z === zTop) return
    win.z = ++zTop
    if (zTop <= Z_MAX) return
    const sorted = (Object.keys(cardWins) as CardKind[]).sort(
      (a, b) => cardWins[a].z - cardWins[b].z,
    )
    sorted.forEach((k, i) => {
      cardWins[k].z = Z_BASE + i
    })
    zTop = Z_BASE + sorted.length - 1
  }

  /** 卡定位样式：dragged → fixed 坐标 + z；流内 → 仅 z */
  function cardStyle(kind: CardKind): CSSProperties {
    const w = cardWins[kind]
    return w.dragged
      ? { left: `${w.x}px`, top: `${w.y}px`, zIndex: w.z }
      : { zIndex: w.z }
  }

  function clampToViewport(kind: CardKind): void {
    const w = cardWins[kind]
    const cw = w.w || 400 // 快照缺失时保守估计，保证 clamp 有界
    const ch = w.h || 300
    w.x = clamp(w.x, KEEP_VISIBLE_PX - cw, window.innerWidth - KEEP_VISIBLE_PX)
    w.y = clamp(w.y, Math.min(0, window.innerHeight - ch), window.innerHeight - KEEP_VISIBLE_PX)
  }

  /** 卡任意处按下（冒泡自头部时也触发）：置顶 */
  function onCardDown(ev: PointerEvent, kind: CardKind): void {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return
    bringToFront(kind)
  }

  /** 卡头按下：进入拖动预备（置顶由冒泡到卡的 onCardDown 完成；交互控件豁免） */
  function onHeadDown(ev: PointerEvent, kind: CardKind): void {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return
    if ((ev.target as HTMLElement).closest('button, a, input, textarea, select')) return
    const head = ev.currentTarget as HTMLElement
    const card = head.parentElement
    if (!card) return
    const rect = card.getBoundingClientRect()
    drag = {
      kind,
      pointerId: ev.pointerId,
      offX: ev.clientX - rect.left,
      offY: ev.clientY - rect.top,
      startX: ev.clientX,
      startY: ev.clientY,
      started: false,
    }
    // capture 后 move/up 全部重定向到卡头，移出元素仍跟踪；up 即自动释放
    head.setPointerCapture(ev.pointerId)
  }

  /** 卡头移动：超阈值启动（首次快照出流转 fixed），此后逐帧更新 + 视口钳制 */
  function onHeadMove(ev: PointerEvent): void {
    if (!drag || ev.pointerId !== drag.pointerId) return
    const win = cardWins[drag.kind]
    if (!drag.started) {
      if (Math.hypot(ev.clientX - drag.startX, ev.clientY - drag.startY) < DRAG_THRESHOLD_PX) {
        return
      }
      drag.started = true
      if (!win.dragged) {
        const head = ev.currentTarget as HTMLElement
        const card = head.parentElement
        if (card) {
          const rect = card.getBoundingClientRect()
          win.x = rect.left
          win.y = rect.top
          win.w = rect.width
          win.h = rect.height
        }
        win.dragged = true
      }
    }
    win.x = ev.clientX - drag.offX
    win.y = ev.clientY - drag.offY
    clampToViewport(drag.kind)
  }

  function onHeadUp(ev: PointerEvent): void {
    if (drag && ev.pointerId === drag.pointerId) drag = null
  }

  /** 视口变化：已浮动卡重新钳制（视口缩小后不悬屏外） */
  function onResize(): void {
    for (const kind of Object.keys(cardWins) as CardKind[]) {
      if (cardWins[kind].dragged) clampToViewport(kind)
    }
  }

  window.addEventListener('resize', onResize)
  onUnmounted(() => window.removeEventListener('resize', onResize))

  return { cardWins, cardStyle, bringToFront, onCardDown, onHeadDown, onHeadMove, onHeadUp }
}
