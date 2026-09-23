// Fab 组件测试（需求十七：吸边态拖拽「先回跳边缘再跟手」修复）
//
// 覆盖：
// - 核心回归：docked hover 滑出态（rect 含 translateX）拖动起点 = 视觉位置，
//   不再从基态几何起算导致解 dock 瞬间向边缘回跳 ~50px
// - docked 基态（无 hover，触摸场景）拖动不回归
// - 点击（位移 <5px）不进入拖动：保持 docked 且打开 panel
// - 拖动结束吸附：center 距边 ≤ 阈值 → docked-left 半隐藏几何
//
// jsdom 无布局：rect 用 spy 指定；pointer 事件用 MouseEvent 派发（listener
// 按 type 字符串匹配不校验事件类；setPointerCapture 在 jsdom 缺失，组件
// try/catch 已防御）
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  panelOpen: false,
  fabLeft: null as number | null,
  fabTop: null as number | null,
  fabDocked: null as 'left' | 'right' | null,
  setPanelOpen: vi.fn(),
  setFabPosition: vi.fn(),
}))

vi.mock('@/core/stores/settings', () => ({
  useSettingsStore: () => ({
    get panelOpen() {
      return mocks.panelOpen
    },
    get fabLeft() {
      return mocks.fabLeft
    },
    get fabTop() {
      return mocks.fabTop
    },
    get fabDocked() {
      return mocks.fabDocked
    },
    setPanelOpen: mocks.setPanelOpen,
    setFabPosition: mocks.setFabPosition,
  }),
}))

import Fab from '@/app/components/Fab.vue'

const FAB_SIZE = 58
const DOCK_REVEAL = 8

function rectSpy(el: HTMLElement, left: number, top: number): void {
  vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({
    left,
    top,
    right: left + FAB_SIZE,
    bottom: top + FAB_SIZE,
    width: FAB_SIZE,
    height: FAB_SIZE,
    x: left,
    y: top,
    toJSON: () => ({}),
  } as DOMRect)
}

function fire(el: HTMLElement, type: string, x: number, y: number): void {
  el.dispatchEvent(new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true }))
}

function fabButton(wrapper: ReturnType<typeof mount>): HTMLElement {
  const el = wrapper.find('button.ba-v3-fab').element as HTMLElement
  expect(el).toBeTruthy()
  return el
}

beforeEach(() => {
  mocks.panelOpen = false
  mocks.fabLeft = null
  mocks.fabTop = null
  mocks.fabDocked = null
  mocks.setPanelOpen.mockClear()
  mocks.setFabPosition.mockClear()
})

describe('docked 拖拽起点 = 视觉位置（回跳修复）', () => {
  it('hover 滑出态向视口内拖：从滑出几何起算（旧逻辑为基态 +50px 回跳）', async () => {
    const vw = window.innerWidth
    mocks.fabDocked = 'right'
    mocks.fabLeft = vw - DOCK_REVEAL
    mocks.fabTop = 600
    const wrapper = mount(Fab)
    const el = fabButton(wrapper)
    // hover 滑出视觉位置：基态 vw-8 经 translateX(-50) → vw-58
    rectSpy(el, vw - FAB_SIZE, 600)

    fire(el, 'pointerdown', vw - 44, 620)
    fire(el, 'pointermove', vw - 74, 620) // dx = -30
    await nextTick()

    expect(el.style.left).toBe(`${vw - FAB_SIZE - 30}px`)
    wrapper.unmount()
  })

  it('基态拖动（无 hover，触摸场景）同样从视觉位置起算', async () => {
    const vw = window.innerWidth
    mocks.fabDocked = 'right'
    mocks.fabLeft = vw - DOCK_REVEAL
    mocks.fabTop = 600
    const wrapper = mount(Fab)
    const el = fabButton(wrapper)
    rectSpy(el, vw - DOCK_REVEAL, 600) // 无 hover：rect 即基态

    fire(el, 'pointerdown', vw - 4, 620)
    fire(el, 'pointermove', vw - 44, 620) // dx = -40
    await nextTick()

    expect(el.style.left).toBe(`${vw - DOCK_REVEAL - 40}px`)
    wrapper.unmount()
  })
})

describe('点击 / 吸附行为回归', () => {
  it('位移 <5px 是点击：不进拖动、保持 docked、打开 panel', async () => {
    const vw = window.innerWidth
    mocks.fabDocked = 'right'
    mocks.fabLeft = vw - DOCK_REVEAL
    mocks.fabTop = 600
    const wrapper = mount(Fab)
    const el = fabButton(wrapper)
    rectSpy(el, vw - FAB_SIZE, 600)

    fire(el, 'pointerdown', vw - 44, 620)
    fire(el, 'pointerup', vw - 42, 621) // 位移 ~2px
    await nextTick()

    expect(el.className).toContain('ba-v3-fab-dock-right')
    expect(el.className).not.toContain('ba-v3-fab-dragging')
    expect(mocks.setPanelOpen).toHaveBeenCalledWith(true)
    wrapper.unmount()
  })

  it('拖到左缘吸附：docked-left 半隐藏几何', async () => {
    const wrapper = mount(Fab)
    const el = fabButton(wrapper)
    rectSpy(el, 500, 600)

    fire(el, 'pointerdown', 530, 630)
    fire(el, 'pointermove', 10, 630) // dx = -520 → left clamp 到 -50 区间
    fire(el, 'pointerup', 10, 630)
    await nextTick()

    expect(el.className).toContain('ba-v3-fab-dock-left')
    expect(el.style.left).toBe(`${-(FAB_SIZE - DOCK_REVEAL)}px`)
    wrapper.unmount()
  })
})
