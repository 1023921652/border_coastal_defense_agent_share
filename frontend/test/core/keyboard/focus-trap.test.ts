// use-focus-trap 单测：Tab 首尾 wrap / 焦点恢复 / 容器外放行 / 空容器防逃逸
import { describe, it, expect, beforeAll, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { useFocusTrap, type FocusTrap } from '@/core/keyboard/use-focus-trap'

// jsdom 无布局引擎：stub getClientRects 为非空（可见），元素 focus() 正常更新 activeElement
beforeAll(() => {
  HTMLElement.prototype.getClientRects = (() => [{} as DOMRect]) as typeof HTMLElement.prototype.getClientRects
})

function tabEvent(shift = false): KeyboardEvent {
  return new KeyboardEvent('keydown', { key: 'Tab', shiftKey: shift, bubbles: true, cancelable: true })
}

function fireKey(el: Element, e: KeyboardEvent) {
  // trap 监听在 document capture，任意元素 dispatch 即可触达
  el.dispatchEvent(e)
}

function makeOverlay(): HTMLElement {
  const el = document.createElement('div')
  el.innerHTML = [
    '<button id="close">关闭</button>',
    '<input id="name" />',
    '<button id="confirm">确定</button>',
  ].join('')
  document.body.appendChild(el)
  return el
}

function setupTrap(getContainer: () => HTMLElement | null) {
  let trap: FocusTrap | null = null
  const Comp = defineComponent({
    setup() {
      trap = useFocusTrap(getContainer)
      return () => h('div')
    },
  })
  mount(Comp)
  return trap!
}

describe('activate / 初始聚焦', () => {
  it('激活时聚焦容器内首个可聚焦元素', () => {
    const overlay = makeOverlay()
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()

    const trap = setupTrap(() => overlay)
    trap.activate()
    expect(document.activeElement?.id).toBe('close')

    trap.deactivate()
    overlay.remove()
    trigger.remove()
  })

  it('initialFocus 指定元素优先（容器外元素被忽略）', () => {
    const overlay = makeOverlay()
    const nameInput = overlay.querySelector('#name') as HTMLElement
    const outside = document.createElement('button')
    document.body.appendChild(outside)

    const t1 = useFocusTrapStandalone(() => overlay, () => nameInput)
    t1.activate()
    expect(document.activeElement?.id).toBe('name')
    t1.deactivate()

    // 容器外的 initialFocus 目标不被采用 → 回退到首个可聚焦元素
    const t2 = useFocusTrapStandalone(() => overlay, () => outside)
    t2.activate()
    expect(document.activeElement?.id).toBe('close')
    t2.deactivate()

    overlay.remove()
    outside.remove()
  })
})

// 独立创建（无组件实例）——onUnmounted 在无实例时静默跳过（生产中均在 setup 内调用）
function useFocusTrapStandalone(getContainer: () => HTMLElement, initialFocus: () => HTMLElement) {
  let trap: FocusTrap | null = null
  // useFocusTrap 内的 onUnmounted 无实例时仅告警；用 vi.spyOn 静音
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  try {
    trap = useFocusTrap(getContainer, { initialFocus })
  } finally {
    warn.mockRestore()
  }
  return trap
}

describe('Tab 循环（首尾 wrap）', () => {
  it('末元素 Tab → wrap 到首个；首元素 Shift+Tab → wrap 到末尾', () => {
    const overlay = makeOverlay()
    const trap = setupTrap(() => overlay)
    trap.activate()

    const confirmBtn = overlay.querySelector('#confirm') as HTMLElement
    confirmBtn.focus()
    fireKey(confirmBtn, tabEvent())
    expect(document.activeElement?.id).toBe('close')

    const closeBtn = overlay.querySelector('#close') as HTMLElement
    fireKey(closeBtn, tabEvent(true))
    expect(document.activeElement?.id).toBe('confirm')

    trap.deactivate()
    overlay.remove()
  })

  it('中间元素 Tab 不拦截（浏览器默认移动）', () => {
    const overlay = makeOverlay()
    const trap = setupTrap(() => overlay)
    trap.activate()

    const nameInput = overlay.querySelector('#name') as HTMLElement
    nameInput.focus()
    const e = tabEvent()
    fireKey(nameInput, e)
    expect(e.defaultPrevented).toBe(false)

    trap.deactivate()
    overlay.remove()
  })

  it('焦点在容器外时 Tab 不干预（多层 trap 互不踩）', () => {
    const overlay = makeOverlay()
    const trap = setupTrap(() => overlay)
    trap.activate()

    const outside = document.createElement('button')
    document.body.appendChild(outside)
    outside.focus()
    const e = tabEvent()
    fireKey(outside, e)
    expect(e.defaultPrevented).toBe(false)

    trap.deactivate()
    overlay.remove()
    outside.remove()
  })

  it('容器内无可聚焦元素：Tab 被吃掉防逃逸', () => {
    const overlay = document.createElement('div')
    overlay.innerHTML = '<p>纯文本无控件</p>'
    document.body.appendChild(overlay)
    const trap = setupTrap(() => overlay)
    trap.activate()

    const e = tabEvent()
    fireKey(overlay, e)
    expect(e.defaultPrevented).toBe(true)

    trap.deactivate()
    overlay.remove()
  })
})

describe('deactivate / 焦点恢复', () => {
  it('恢复到激活前的触发元素', () => {
    const overlay = makeOverlay()
    const trigger = document.createElement('button')
    trigger.id = 'trigger'
    document.body.appendChild(trigger)
    trigger.focus()

    const trap = setupTrap(() => overlay)
    trap.activate()
    expect(document.activeElement?.id).toBe('close')

    trap.deactivate()
    expect(document.activeElement?.id).toBe('trigger')

    overlay.remove()
    trigger.remove()
  })

  it('触发元素已从 DOM 移除：放弃恢复不抛', () => {
    const overlay = makeOverlay()
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()

    const trap = setupTrap(() => overlay)
    trap.activate()
    trigger.remove()
    expect(() => trap.deactivate()).not.toThrow()

    overlay.remove()
  })

  it('restoreFocus: false 不恢复', () => {
    const overlay = makeOverlay()
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()

    let trap: FocusTrap | null = null
    const Comp = defineComponent({
      setup() {
        trap = useFocusTrap(() => overlay, { restoreFocus: false })
        return () => h('div')
      },
    })
    mount(Comp)
    trap!.activate()
    trap!.deactivate()
    expect(document.activeElement).not.toBe(trigger)

    overlay.remove()
    trigger.remove()
  })
})

describe('动态 DOM（实时查询不缓存）', () => {
  it('异步新增可聚焦元素后 wrap 判定涵盖新元素', async () => {
    const overlay = document.createElement('div')
    overlay.innerHTML = '<button id="a">A</button>'
    document.body.appendChild(overlay)
    const trap = setupTrap(() => overlay)
    trap.activate()
    expect(document.activeElement?.id).toBe('a')

    // 仅一个元素：首=末，Tab 拦截并 wrap 回自身
    const only = tabEvent()
    fireKey(overlay, only)
    expect(only.defaultPrevented).toBe(true)
    expect(document.activeElement?.id).toBe('a')

    // 模拟 v-if 内容异步出现：a 不再是末元素 → Tab 放行（默认行为移向新元素）
    const b = document.createElement('button')
    b.id = 'b'
    overlay.appendChild(b)
    await nextTick()
    const after = tabEvent()
    fireKey(overlay, after)
    expect(after.defaultPrevented).toBe(false)

    // 新元素成为末元素：在 b 上 Tab → wrap 回 a
    b.focus()
    fireKey(b, tabEvent())
    expect(document.activeElement?.id).toBe('a')

    trap.deactivate()
    overlay.remove()
  })
})
