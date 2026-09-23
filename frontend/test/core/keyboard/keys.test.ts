// keys.ts 单测：组合键解析 / exact 匹配 / 守卫判定 / getFocusable 过滤
import { describe, it, expect, beforeAll } from 'vitest'
import {
  parseCombo,
  eventMatches,
  isEditableTarget,
  isComposing,
  getFocusable,
  isMacPlatform,
} from '@/core/keyboard/keys'

// jsdom 无布局引擎，getClientRects 恒空 → stub 为非空（模拟可见元素）
beforeAll(() => {
  HTMLElement.prototype.getClientRects = (() => [{} as DOMRect]) as typeof HTMLElement.prototype.getClientRects
})

function keyEvent(init: KeyboardEventInit & { keyCode?: number } = {}): KeyboardEvent {
  const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })
  if (init.keyCode !== undefined) {
    Object.defineProperty(e, 'keyCode', { value: init.keyCode })
  }
  return e
}

describe('parseCombo 归一化', () => {
  it('基础组合键', () => {
    expect(parseCombo('ctrl+k')).toEqual({ key: 'k', ctrl: true, shift: false, alt: false, meta: false })
    expect(parseCombo('Ctrl+K')).toEqual({ key: 'k', ctrl: true, shift: false, alt: false, meta: false })
    expect(parseCombo('shift+f2')).toEqual({ key: 'F2', ctrl: false, shift: true, alt: false, meta: false })
  })

  it('功能键别名归一为标准 e.key 形式', () => {
    expect(parseCombo('escape')?.key).toBe('Escape')
    expect(parseCombo('esc')?.key).toBe('Escape')
    expect(parseCombo('enter')?.key).toBe('Enter')
    expect(parseCombo('up')?.key).toBe('ArrowUp')
    expect(parseCombo('ArrowDown')?.key).toBe('ArrowDown')
    expect(parseCombo('space')?.key).toBe(' ')
    expect(parseCombo('spacebar')?.key).toBe(' ')
    expect(parseCombo('del')?.key).toBe('Delete')
    expect(parseCombo('backspace')?.key).toBe('Backspace')
    expect(parseCombo('f5')?.key).toBe('F5')
    expect(parseCombo('f12')?.key).toBe('F12')
  })

  it('单字符组合（shift 效果编码在字符内）', () => {
    expect(parseCombo('?')).toEqual({ key: '?', ctrl: false, shift: false, alt: false, meta: false })
    expect(parseCombo('k')?.key).toBe('k')
  })

  it('mod 别名按平台展开（jsdom 非 mac → ctrl）', () => {
    expect(isMacPlatform()).toBe(false)
    expect(parseCombo('mod+b')).toEqual({ key: 'b', ctrl: true, shift: false, alt: false, meta: false })
  })

  it('修饰键别名：control / option / cmd', () => {
    expect(parseCombo('control+a')?.ctrl).toBe(true)
    expect(parseCombo('option+a')?.alt).toBe(true)
    expect(parseCombo('cmd+a')?.meta).toBe(true)
    expect(parseCombo('command+a')?.meta).toBe(true)
  })

  it('非法输入返回 null', () => {
    expect(parseCombo('')).toBeNull()
    expect(parseCombo('   ')).toBeNull()
    expect(parseCombo('ctrl+')).toBeNull()
    expect(parseCombo('foo+k')).toBeNull()
  })
})

describe('eventMatches exact 匹配', () => {
  const ctrlK = parseCombo('ctrl+k')!

  it('精确匹配 Ctrl+K', () => {
    expect(eventMatches(keyEvent({ key: 'k', ctrlKey: true }), ctrlK)).toBe(true)
  })

  it('Ctrl+Shift+K 不匹配（exact 修饰键 + 字符编码）', () => {
    expect(eventMatches(keyEvent({ key: 'K', ctrlKey: true, shiftKey: true }), ctrlK)).toBe(false)
  })

  it('缺修饰键不匹配', () => {
    expect(eventMatches(keyEvent({ key: 'k' }), ctrlK)).toBe(false)
  })

  it('多余修饰键不匹配（alt）', () => {
    expect(eventMatches(keyEvent({ key: 'k', ctrlKey: true, altKey: true }), ctrlK)).toBe(false)
  })

  it('可打印字符跳过 shift 比较（? = Shift+/）', () => {
    const q = parseCombo('?')!
    expect(eventMatches(keyEvent({ key: '?', shiftKey: true }), q)).toBe(true)
    // Ctrl+? 不匹配无修饰的 '?'
    expect(eventMatches(keyEvent({ key: '?', ctrlKey: true }), q)).toBe(false)
  })

  it('功能键修饰键 exact（Shift+Escape 不匹配 escape）', () => {
    const esc = parseCombo('escape')!
    expect(eventMatches(keyEvent({ key: 'Escape' }), esc)).toBe(true)
    expect(eventMatches(keyEvent({ key: 'Escape', shiftKey: true }), esc)).toBe(false)
  })

  it('旧浏览器别名归一（Esc / Up / Spacebar）', () => {
    expect(eventMatches(keyEvent({ key: 'Esc' }), parseCombo('escape')!)).toBe(true)
    expect(eventMatches(keyEvent({ key: 'Up' }), parseCombo('up')!)).toBe(true)
    expect(eventMatches(keyEvent({ key: 'Spacebar' }), parseCombo('space')!)).toBe(true)
  })
})

describe('isEditableTarget', () => {
  it('表单元素与 contenteditable 判定为可编辑', () => {
    document.body.innerHTML = '<input id="i"><textarea id="t"></textarea><select id="s"></select><div id="c" contenteditable="true"></div><div id="d"></div>'
    expect(isEditableTarget(document.getElementById('i'))).toBe(true)
    expect(isEditableTarget(document.getElementById('t'))).toBe(true)
    expect(isEditableTarget(document.getElementById('s'))).toBe(true)
    expect(isEditableTarget(document.getElementById('c'))).toBe(true)
    expect(isEditableTarget(document.getElementById('d'))).toBe(false)
    expect(isEditableTarget(null)).toBe(false)
  })
})

describe('isComposing（IME 守卫）', () => {
  it('isComposing 信号', () => {
    expect(isComposing(keyEvent({ key: 'Enter', isComposing: true }))).toBe(true)
    expect(isComposing(keyEvent({ key: 'Enter' }))).toBe(false)
  })

  it('keyCode 229 信号（Safari 组合末帧）', () => {
    expect(isComposing(keyEvent({ key: 'Enter', keyCode: 229 }))).toBe(true)
  })
})

describe('getFocusable 过滤', () => {
  it('排除 disabled / tabindex=-1 / aria-hidden 子树，保留可聚焦项', () => {
    const root = document.createElement('div')
    root.innerHTML = [
      '<button id="ok">确定</button>',
      '<button id="disabled" disabled>禁用</button>',
      '<input id="inp" />',
      '<input id="hidden" type="hidden" />',
      '<a id="link" href="#x">链接</a>',
      '<a id="anchor">无 href 锚点</a>',
      '<div id="ti" tabindex="0">容器</div>',
      '<div id="ti-minus" tabindex="-1">负 tabindex</div>',
      '<div aria-hidden="true"><button id="in-hidden">隐藏区内</button></div>',
    ].join('')
    document.body.appendChild(root)

    const ids = getFocusable(root).map((el) => el.id)
    expect(ids).toEqual(['ok', 'inp', 'link', 'ti'])

    root.remove()
  })

  it('空容器 / null 安全', () => {
    expect(getFocusable(null)).toEqual([])
    const empty = document.createElement('div')
    expect(getFocusable(empty)).toEqual([])
  })

  it('getClientRects 为空（不可见）的元素被过滤', () => {
    const root = document.createElement('div')
    root.innerHTML = '<button id="v">可见</button><button id="nv">不可见</button>'
    document.body.appendChild(root)
    const nv = root.querySelector('#nv') as HTMLElement
    const original = HTMLElement.prototype.getClientRects
    nv.getClientRects = () => [] as DOMRectList

    const ids = getFocusable(root).map((el) => el.id)
    expect(ids).toEqual(['v'])
    HTMLElement.prototype.getClientRects = original
    root.remove()
  })
})
