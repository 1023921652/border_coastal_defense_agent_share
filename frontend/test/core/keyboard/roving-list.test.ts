// use-roving-list 单测：方向键漫游 / 循环 / Home/End / Enter 激活 / count 收缩 clamp
import { describe, it, expect, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { useRovingList } from '@/core/keyboard/use-roving-list'

function key(k: string): KeyboardEvent {
  return new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true })
}

describe('方向键漫游', () => {
  it('初始 -1；首次 ↓ 从 0 起步，连续移动', () => {
    const roving = useRovingList({ count: () => 3 })
    expect(roving.activeIndex.value).toBe(-1)

    expect(roving.handleKeydown(key('ArrowDown'))).toBe(true)
    expect(roving.activeIndex.value).toBe(0)
    roving.handleKeydown(key('ArrowDown'))
    expect(roving.activeIndex.value).toBe(1)
    roving.handleKeydown(key('ArrowUp'))
    expect(roving.activeIndex.value).toBe(0)
  })

  it('未漫游首按 ↑ 从末尾起步', () => {
    const roving = useRovingList({ count: () => 3 })
    roving.handleKeydown(key('ArrowUp'))
    expect(roving.activeIndex.value).toBe(2)
  })

  it('loop（默认）：末尾 ↓ 回 0，开头 ↑ 到末尾', () => {
    const roving = useRovingList({ count: () => 3 })
    roving.setActiveIndex(2)
    roving.handleKeydown(key('ArrowDown'))
    expect(roving.activeIndex.value).toBe(0)
    roving.handleKeydown(key('ArrowUp'))
    expect(roving.activeIndex.value).toBe(2)
  })

  it('loop: false：边界处停留', () => {
    const roving = useRovingList({ count: () => 3, loop: false })
    roving.setActiveIndex(2)
    roving.handleKeydown(key('ArrowDown'))
    expect(roving.activeIndex.value).toBe(2)
    roving.setActiveIndex(0)
    roving.handleKeydown(key('ArrowUp'))
    expect(roving.activeIndex.value).toBe(0)
  })

  it('Home / End', () => {
    const roving = useRovingList({ count: () => 5 })
    roving.handleKeydown(key('End'))
    expect(roving.activeIndex.value).toBe(4)
    roving.handleKeydown(key('Home'))
    expect(roving.activeIndex.value).toBe(0)
  })

  it('setActiveIndex 越界 clamp；空列表恒 -1', () => {
    const roving = useRovingList({ count: () => 2 })
    roving.setActiveIndex(99)
    expect(roving.activeIndex.value).toBe(1)
    roving.setActiveIndex(-5)
    expect(roving.activeIndex.value).toBe(0)

    const empty = useRovingList({ count: () => 0 })
    empty.setActiveIndex(0)
    expect(empty.activeIndex.value).toBe(-1)
  })

  it('reset 归 -1（setActiveIndex 会 clamp 负数，归零须走 reset）', () => {
    const roving = useRovingList({ count: () => 3 })
    roving.setActiveIndex(1)
    roving.reset()
    expect(roving.activeIndex.value).toBe(-1)
    // reset 后 Enter 不再触发激活
    expect(roving.handleKeydown(key('Enter'))).toBe(false)
  })
})

describe('激活与回调', () => {
  it('Enter / Space 触发 onActivate（未漫游时不触发）', () => {
    const onActivate = vi.fn()
    const roving = useRovingList({ count: () => 3, onActivate })

    expect(roving.handleKeydown(key('Enter'))).toBe(false)
    expect(onActivate).not.toHaveBeenCalled()

    roving.setActiveIndex(1)
    expect(roving.handleKeydown(key('Enter'))).toBe(true)
    expect(onActivate).toHaveBeenCalledWith(1)
    expect(roving.handleKeydown(key(' '))).toBe(true)
    expect(onActivate).toHaveBeenCalledTimes(2)
  })

  it('onMove 在索引变化时回调（相同索引不重复）', () => {
    const onMove = vi.fn()
    const roving = useRovingList({ count: () => 3, onMove })
    roving.setActiveIndex(1)
    expect(onMove).toHaveBeenCalledWith(1)
    roving.setActiveIndex(1)
    expect(onMove).toHaveBeenCalledTimes(1)
  })

  it('无关按键返回 false 不消费', () => {
    const roving = useRovingList({ count: () => 3 })
    expect(roving.handleKeydown(key('x'))).toBe(false)
    expect(roving.handleKeydown(key('Tab'))).toBe(false)
  })
})

describe('动态 count（异步增删后索引收回）', () => {
  it('列表收缩时 activeIndex clamp 到合法范围', async () => {
    const items = ref(['a', 'b', 'c', 'd'])
    const roving = useRovingList({ count: () => items.value.length })
    roving.setActiveIndex(3)
    expect(roving.activeIndex.value).toBe(3)

    items.value = ['a', 'b'] // 删除后两项
    await nextTick()
    expect(roving.activeIndex.value).toBe(1)

    items.value = [] // 清空
    await nextTick()
    expect(roving.activeIndex.value).toBe(-1)
  })
})
