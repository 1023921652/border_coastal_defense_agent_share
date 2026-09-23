// 焦点陷阱组合式函数（自建 overlay 弹层用）
//
// 职责：Tab/Shift+Tab 循环（首尾 wrap）+ 初始聚焦 + 关闭后焦点恢复。
// Esc 关闭由 registry 的 modal/overlay 快捷键承担（职责分离）。
//
// 多层弹窗支持：各弹窗独立 trap 实例；Tab 拦截仅在「焦点已位于本容器内」时
// 生效——焦点不在容器内时放行不干预，避免外层 trap 与内层 trap 互踩
// （内层关闭后焦点恢复回外层元素，外层 trap 自然接管）。
//
// getFocusable 实时查询不缓存：v-if 内容（如确认按钮区）异步出现后循环不丢焦。

import { onUnmounted } from 'vue'
import { getFocusable, isComposing } from './keys'

export interface FocusTrapOptions {
  /** 激活时聚焦的元素；不提供或返回 null 时聚焦容器内首个可聚焦元素 */
  initialFocus?: () => HTMLElement | null
  /** 释放时把焦点恢复到激活前的元素（默认 true） */
  restoreFocus?: boolean
}

export interface FocusTrap {
  activate: () => void
  deactivate: () => void
}

export function useFocusTrap(
  getContainer: () => HTMLElement | null | undefined,
  options: FocusTrapOptions = {},
): FocusTrap {
  const { initialFocus, restoreFocus = true } = options

  let active = false
  let previouslyFocused: HTMLElement | null = null

  function onKeydown(e: KeyboardEvent) {
    if (!active || e.key !== 'Tab' || isComposing(e)) return
    const container = getContainer()
    if (!container) return

    const focusables = getFocusable(container)
    if (focusables.length === 0) {
      // 容器内无可聚焦元素：吃掉 Tab 防焦点逃逸到弹层底下的页面
      e.preventDefault()
      return
    }

    // 焦点不在容器内：不干预（外层 trap 或页面默认行为负责）
    const current = document.activeElement
    if (!(current instanceof HTMLElement) || !container.contains(current)) return

    const first = focusables[0]!
    const last = focusables[focusables.length - 1]!
    const idx = focusables.indexOf(current)

    if (e.shiftKey) {
      // Shift+Tab：在首元素上 → wrap 到末尾
      if (idx <= 0) {
        e.preventDefault()
        last.focus()
      }
    } else {
      // Tab：在末元素上（或焦点漂到容器非聚焦区）→ wrap 到首个
      if (idx === -1 || idx === focusables.length - 1) {
        e.preventDefault()
        first.focus()
      }
    }
  }

  function activate() {
    if (active) return
    const container = getContainer()
    if (!container) return
    active = true
    previouslyFocused =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    document.addEventListener('keydown', onKeydown, true)

    // 初始聚焦：指定元素优先（校验确属容器内，防越界聚焦），否则首个可聚焦元素
    const target = initialFocus?.()
    if (target && container.contains(target)) {
      target.focus()
    } else {
      getFocusable(container)[0]?.focus()
    }
  }

  function deactivate() {
    if (!active) return
    active = false
    document.removeEventListener('keydown', onKeydown, true)
    if (!restoreFocus) return
    // 恢复焦点：激活前元素仍在 DOM 内才恢复（触发按钮可能已随视图切换卸载）；
    // 已卸载则放弃（浏览器默认落到 body，可接受）
    if (previouslyFocused && document.contains(previouslyFocused)) {
      previouslyFocused.focus()
    }
    previouslyFocused = null
  }

  // 组件卸载兜底（弹层 v-if 直接移除时可能绕过 deactivate）
  onUnmounted(deactivate)

  return { activate, deactivate }
}
