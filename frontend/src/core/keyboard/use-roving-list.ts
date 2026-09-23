// 列表键盘漫游组合式函数（方向键在列表项间移动焦点索引）
//
// 配合 aria-activedescendant 模式使用（容器 role=listbox/tree，子项 id
// 绑定 aria-activedescendant，对齐 HistorySearchPanel 既有范式）：
// 焦点保持在容器上，activeIndex 只驱动视觉高亮与 aria 指向。
//
// handleKeydown 返回是否消费：消费时组件侧 preventDefault
// （不在内部 preventDefault，保持纯函数可测性；与 registry 的
// defaultPrevented 短路天然互不干扰）。

import { ref, watch, type Ref } from 'vue'

export interface RovingListOptions {
  /** 列表长度（动态：异步加载 / 实时增删后由调用方保证反映最新值） */
  count: () => number
  /** Enter/Space 激活当前项（打开/展开） */
  onActivate?: (index: number) => void
  /** 索引移动回调（滚动跟随 scrollIntoView({block:'nearest'}) 等） */
  onMove?: (index: number) => void
  /** 到达首尾后循环（默认 true） */
  loop?: boolean
}

export interface RovingList {
  /** 当前激活索引；-1 = 未漫游（初始态，等待第一次方向键）。普通对象嵌套 ref
      在 template 不自动解包，模板中须写 activeIndex.value */
  activeIndex: Ref<number>
  setActiveIndex: (i: number) => void
  /** 重置回未漫游态（-1）。setActiveIndex 会 clamp 负数到 0，归零须走本方法 */
  reset: () => void
  handleKeydown: (e: KeyboardEvent) => boolean
}

export function useRovingList(options: RovingListOptions): RovingList {
  const { count, onActivate, onMove, loop = true } = options
  const activeIndex = ref(-1)

  function clamp(i: number): number {
    const n = count()
    if (n <= 0) return -1
    return Math.max(0, Math.min(n - 1, i))
  }

  function setActiveIndex(i: number) {
    const next = clamp(i)
    if (next === activeIndex.value) return
    activeIndex.value = next
    if (next >= 0) onMove?.(next)
  }

  function reset() {
    activeIndex.value = -1
  }

  function move(delta: number) {
    const n = count()
    if (n <= 0) return
    const cur = activeIndex.value
    // 未漫游时首次按下：从 0（↓）或末尾（↑）起步
    if (cur < 0) {
      setActiveIndex(delta > 0 ? 0 : n - 1)
      return
    }
    let next = cur + delta
    if (loop) {
      next = ((next % n) + n) % n
    }
    setActiveIndex(next)
  }

  function handleKeydown(e: KeyboardEvent): boolean {
    switch (e.key) {
      case 'ArrowDown':
        move(1)
        return true
      case 'ArrowUp':
        move(-1)
        return true
      case 'Home':
        setActiveIndex(0)
        return true
      case 'End':
        setActiveIndex(count() - 1)
        return true
      case 'Enter':
      case ' ':
        if (activeIndex.value >= 0) {
          onActivate?.(activeIndex.value)
          return true
        }
        return false
      default:
        return false
    }
  }

  // 列表收缩时收回越界索引（异步删除 / 过滤后 count 变小）
  watch(
    () => count(),
    () => {
      if (activeIndex.value >= 0) {
        activeIndex.value = clamp(activeIndex.value)
      }
    },
  )

  return { activeIndex, setActiveIndex, reset, handleKeydown }
}
