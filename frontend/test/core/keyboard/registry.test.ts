// registry.ts 单测：dispatch 守卫矩阵 / kind 优先级 / 挂起 / 焦点归属 / 异常隔离
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  registerShortcut,
  unregisterShortcut,
  dispatch,
  setActiveRoot,
  pushSuspend,
  popSuspend,
  listShortcuts,
  setOnError,
  disposeKeyboard,
} from '@/core/keyboard/registry'
import type { ScopeKind } from '@/core/keyboard/registry'

beforeEach(() => {
  disposeKeyboard()
})

afterEach(() => {
  disposeKeyboard()
})

function keyEvent(init: KeyboardEventInit & { target?: EventTarget } = {}): KeyboardEvent {
  const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })
  if (init.target) {
    Object.defineProperty(e, 'target', { value: init.target })
  }
  return e
}

function escEvent(target?: EventTarget): KeyboardEvent {
  return keyEvent({ key: 'Escape', target })
}

function register(id: string, combo: string, kind: ScopeKind, handler: () => void, extra: Partial<Parameters<typeof registerShortcut>[0]> = {}) {
  return registerShortcut({ id, combo, kind, handler, ...extra })
}

describe('基础分发', () => {
  it('命中组合键执行 handler 并 preventDefault + stopPropagation', () => {
    const handler = vi.fn()
    register('t1', 'ctrl+k', 'global', handler)
    const e = keyEvent({ key: 'k', ctrlKey: true })
    expect(dispatch(e)).toBe(true)
    expect(handler).toHaveBeenCalledOnce()
    expect(e.defaultPrevented).toBe(true)
  })

  it('未命中不 preventDefault', () => {
    register('t2', 'ctrl+k', 'global', vi.fn())
    const e = keyEvent({ key: 'j', ctrlKey: true })
    expect(dispatch(e)).toBe(false)
    expect(e.defaultPrevented).toBe(false)
  })

  it('defaultPrevented 的事件不再分发（组件已消费）', () => {
    const handler = vi.fn()
    register('t3', 'ctrl+k', 'global', handler)
    const e = keyEvent({ key: 'k', ctrlKey: true })
    e.preventDefault()
    expect(dispatch(e)).toBe(false)
    expect(handler).not.toHaveBeenCalled()
  })

  it('when 谓词 false 时跳过，谓词 true 时命中', () => {
    const handler = vi.fn()
    let active = false
    register('t4', 'ctrl+k', 'view', handler, { when: () => active })
    expect(dispatch(keyEvent({ key: 'k', ctrlKey: true }))).toBe(false)
    active = true
    expect(dispatch(keyEvent({ key: 'k', ctrlKey: true }))).toBe(true)
    expect(handler).toHaveBeenCalledOnce()
  })
})

describe('IME 守卫', () => {
  it('isComposing 期间任何按键不触发', () => {
    const handler = vi.fn()
    register('ime', 'enter', 'modal', handler)
    expect(dispatch(keyEvent({ key: 'Enter', isComposing: true }))).toBe(false)
    expect(dispatch(keyEvent({ key: 'Enter', keyCode: 229 }))).toBe(false)
    expect(handler).not.toHaveBeenCalled()
    // 组合结束后正常触发
    expect(dispatch(keyEvent({ key: 'Enter' }))).toBe(true)
  })
})

describe('kind 优先级（嵌套弹窗 Esc 最内层优先）', () => {
  it('modal > overlay > view > panel > global', () => {
    const calls: string[] = []
    register('g', 'escape', 'global', () => calls.push('global'))
    register('p', 'escape', 'panel', () => calls.push('panel'))
    register('v', 'escape', 'view', () => calls.push('view'))
    register('o', 'escape', 'overlay', () => calls.push('overlay'))
    register('m', 'escape', 'modal', () => calls.push('modal'))

    dispatch(escEvent())
    expect(calls).toEqual(['modal'])

    unregisterShortcut('m')
    dispatch(escEvent())
    expect(calls).toEqual(['modal', 'overlay'])

    unregisterShortcut('o')
    dispatch(escEvent())
    expect(calls).toEqual(['modal', 'overlay', 'view'])
  })

  it('命中一个即停止（低优先级不重复响应）', () => {
    const global = vi.fn()
    register('m2', 'escape', 'modal', () => {})
    register('g2', 'escape', 'global', global)
    dispatch(escEvent())
    expect(global).not.toHaveBeenCalled()
  })
})

describe('editable 守卫', () => {
  it('焦点在输入框时 global/panel/view 类跳过', () => {
    const input = document.createElement('input')
    for (const kind of ['global', 'panel', 'view'] as ScopeKind[]) {
      const handler = vi.fn()
      register(`e-${kind}`, 'ctrl+k', kind, handler)
      dispatch(keyEvent({ key: 'k', ctrlKey: true, target: input }))
      expect(handler, `kind=${kind}`).not.toHaveBeenCalled()
    }
  })

  it('modal/overlay 类不受 editable 守卫（弹窗内输入框按 Esc 仍关闭）', () => {
    const input = document.createElement('input')
    const modal = vi.fn()
    register('m-esc', 'escape', 'modal', modal)
    expect(dispatch(escEvent(input))).toBe(true)
    expect(modal).toHaveBeenCalledOnce()
  })

  it('allowInInput 豁免', () => {
    const input = document.createElement('input')
    const handler = vi.fn()
    register('aio', 'ctrl+k', 'global', handler, { allowInInput: true })
    expect(dispatch(keyEvent({ key: 'k', ctrlKey: true, target: input }))).toBe(true)
    expect(handler).toHaveBeenCalledOnce()
  })
})

describe('EP 弹窗挂起（suspend）', () => {
  it('挂起期间 global/panel/view 不响应，modal/overlay 正常', () => {
    const low = vi.fn()
    const high = vi.fn()
    register('s-low', 'ctrl+b', 'panel', low)
    register('s-high', 'escape', 'modal', high)

    pushSuspend('ep-dialog')
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(low).not.toHaveBeenCalled()
    expect(dispatch(escEvent())).toBe(true)
    expect(high).toHaveBeenCalledOnce()

    popSuspend('ep-dialog')
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(low).toHaveBeenCalledOnce()
  })

  it('同 id 重复 push 幂等，pop 不存在的 id 静默', () => {
    pushSuspend('x')
    pushSuspend('x')
    popSuspend('x')
    popSuspend('x')
    popSuspend('never-existed')
  })
})

describe('焦点归属门控（embed 宿主隔离）', () => {
  it('setActiveRoot 后焦点在根外：global/panel/view 不响应，modal 响应', () => {
    const root = document.createElement('div')
    document.body.appendChild(root)
    setActiveRoot(root)

    const low = vi.fn()
    const high = vi.fn()
    register('f-low', 'ctrl+b', 'panel', low)
    register('f-high', 'escape', 'modal', high)

    // activeElement 为 body（根外）
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(low).not.toHaveBeenCalled()
    expect(dispatch(escEvent())).toBe(true)

    // 焦点进入根容器 → 解除门控
    const btn = document.createElement('button')
    root.appendChild(btn)
    btn.focus()
    expect(document.activeElement).toBe(btn)
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(low).toHaveBeenCalledOnce()

    setActiveRoot(null)
    root.remove()
  })

  it('setActiveRoot(null)（SPA 模式）不做门控', () => {
    setActiveRoot(null)
    const handler = vi.fn()
    register('f-spa', 'ctrl+b', 'global', handler)
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(handler).toHaveBeenCalledOnce()
  })

  it('focusin/focusout 事件维护归属状态', () => {
    const root = document.createElement('div')
    const outside = document.createElement('button')
    document.body.append(root, outside)
    setActiveRoot(root)

    const handler = vi.fn()
    register('f-event', 'ctrl+b', 'global', handler)

    // 模拟焦点移到根外（focusin 冒泡到 document）
    outside.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(handler).not.toHaveBeenCalled()

    // 焦点移回根内
    const inside = document.createElement('button')
    root.appendChild(inside)
    inside.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    dispatch(keyEvent({ key: 'b', ctrlKey: true }))
    expect(handler).toHaveBeenCalledOnce()

    setActiveRoot(null)
    root.remove()
    outside.remove()
  })
})

describe('异常隔离', () => {
  it('handler 抛异常：preventDefault 仍执行，后续按键正常分发', () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    register('boom', 'ctrl+k', 'global', () => { throw new Error('handler 炸了') })
    const e = keyEvent({ key: 'k', ctrlKey: true })
    expect(dispatch(e)).toBe(true)
    expect(e.defaultPrevented).toBe(true)
    expect(errSpy).toHaveBeenCalledOnce()

    const ok = vi.fn()
    register('ok2', 'ctrl+j', 'global', ok)
    expect(dispatch(keyEvent({ key: 'j', ctrlKey: true }))).toBe(true)
    expect(ok).toHaveBeenCalledOnce()
    errSpy.mockRestore()
  })

  it('onError 回调收到异常与 id', () => {
    const seen: Array<[unknown, string]> = []
    setOnError((err, id) => seen.push([err, id]))
    register('boom2', 'ctrl+k', 'global', () => { throw new Error('x') })
    vi.spyOn(console, 'error').mockImplementation(() => {})
    dispatch(keyEvent({ key: 'k', ctrlKey: true }))
    expect(seen).toHaveLength(1)
    expect(seen[0]![1]).toBe('boom2')
    setOnError(null)
  })
})

describe('handler 让权（返回 false 放行事件）', () => {
  it('返回 false：不 preventDefault / 不 stopPropagation，dispatch 返 false', () => {
    register('yield', 'escape', 'modal', () => false)
    const e = keyEvent({ key: 'Escape' })
    expect(dispatch(e)).toBe(false)
    expect(e.defaultPrevented).toBe(false)
  })

  it('让权后不再向低优先级继续匹配（放行目标是非 registry 处理器）', () => {
    const low = vi.fn()
    register('yield2', 'escape', 'modal', () => false)
    register('low-esc', 'escape', 'panel', low)
    expect(dispatch(keyEvent({ key: 'Escape' }))).toBe(false)
    expect(low).not.toHaveBeenCalled()
  })

  it('返回 undefined / void = 正常消费（默认路径不受影响）', () => {
    register('normal', 'escape', 'modal', () => { /* void */ })
    const e = keyEvent({ key: 'Escape' })
    expect(dispatch(e)).toBe(true)
    expect(e.defaultPrevented).toBe(true)
  })
})

describe('注册 / 注销幂等', () => {
  it('同 id 二次注册覆盖旧 handler', () => {
    const first = vi.fn()
    const second = vi.fn()
    register('dup', 'ctrl+k', 'global', first)
    register('dup', 'ctrl+k', 'global', second)
    dispatch(keyEvent({ key: 'k', ctrlKey: true }))
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledOnce()
  })

  it('注销函数二次调用无害', () => {
    const handler = vi.fn()
    const dispose = register('life', 'ctrl+k', 'global', handler)
    dispose()
    dispose()
    dispatch(keyEvent({ key: 'k', ctrlKey: true }))
    expect(handler).not.toHaveBeenCalled()
  })

  it('非法 combo 返回 no-op 注销函数且不抛', () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const dispose = register('bad', 'not-a-mod+k', 'global', vi.fn())
    expect(warnSpy).toHaveBeenCalledOnce()
    expect(() => dispose()).not.toThrow()
    warnSpy.mockRestore()
  })
})

describe('listShortcuts（帮助面板数据源）', () => {
  it('只列有 description 且 when 通过的快捷键', () => {
    register('with-desc', 'ctrl+b', 'panel', () => {}, { description: '切换侧边栏' })
    register('no-desc', 'ctrl+k', 'panel', () => {})
    register('inactive', 'ctrl+f', 'view', () => {}, { description: '搜索', when: () => false })

    const list = listShortcuts()
    expect(list).toHaveLength(1)
    expect(list[0]).toMatchObject({ id: 'with-desc', combo: 'ctrl+b', kind: 'panel', description: '切换侧边栏' })
  })
})

describe('disposeKeyboard', () => {
  it('清空全部注册并重置焦点根（幂等）', () => {
    const handler = vi.fn()
    register('d1', 'ctrl+k', 'global', handler)
    disposeKeyboard()
    disposeKeyboard()
    dispatch(keyEvent({ key: 'k', ctrlKey: true }))
    expect(handler).not.toHaveBeenCalled()
    expect(listShortcuts()).toEqual([])
  })
})
