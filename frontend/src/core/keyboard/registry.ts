// 键盘快捷键集中调度中心（core/keyboard 核心）
//
// 设计目标（替代散落在各组件的 window.addEventListener('keydown')）：
// 1. 单一 document keydown capture 监听，全部键盘事件经 dispatch 分发
// 2. kind 优先级：modal(400) > overlay(300) > view(200) > panel(100) > global(0)
//    —— 嵌套弹窗的 Esc 自动最内层优先消费，新弹层接入零遗漏
//    （不用 push/pop scope 栈：组件挂载注册 / 卸载注销天然对齐生命周期，
//      KeepAlive 场景用 when() 谓词表达激活条件）
// 3. 焦点归属门控：embed 模式宿主页按键不误触助手快捷键
//    （global/panel/view 类仅在焦点位于 Panel 根容器内时响应）
// 4. EP 弹窗（el-dialog / ElMessageBox 挂 body 顶层，焦点不在 Panel 内）
//    打开期间用 pushSuspend/popSuspend 挂起低优先级快捷键
//
// erasableSyntaxOnly 禁 enum —— 优先级用 const 对象 + 类型联合表达。

import { parseCombo, eventMatches, isEditableTarget, isComposing, type ParsedCombo } from './keys'

export const SCOPE_PRIORITY = {
  global: 0,
  panel: 100,
  view: 200,
  overlay: 300,
  modal: 400,
} as const

export type ScopeKind = keyof typeof SCOPE_PRIORITY

export interface ShortcutOptions {
  /** 全局唯一 id：重复注册覆盖旧项（幂等） */
  id: string
  /** 组合键（parseCombo 语法：'ctrl+k' / 'mod+b' / '?' / 'escape'） */
  combo: string
  /** 作用域层级：决定分发优先级与守卫规则 */
  kind: ScopeKind
  /** 帮助面板展示用描述；不填则不出现在帮助面板 */
  description?: string
  /** 允许在文本输入焦点时触发（默认 false：输入场景跳过该快捷键） */
  allowInInput?: boolean
  /** 激活谓词（KeepAlive 视图切换不触发 unmount，用谓词表达「当前视图」） */
  when?: () => boolean
  /**
   * 返回 false = 让权：不 preventDefault/stopPropagation，事件原样放行给
   * registry 之外的处理器（EP 下拉自身的 Esc、组件内 textarea 本地 keydown 等），
   * 且不再向低优先级继续匹配。
   * 返回 undefined/void = 正常消费（capture 命中即吃掉事件）。
   */
  handler: (e: KeyboardEvent) => void | false
}

interface InternalShortcut extends ShortcutOptions {
  parsed: ParsedCombo
}

// ===== 模块级单例状态 =====
const registry = new Map<string, InternalShortcut>()
const suspendSet = new Set<string>()

let activeRoot: HTMLElement | null = null
let focusWithinRoot = true
let listenerAttached = false
let onError: ((err: unknown, id: string) => void) | null = null

function sortedShortcuts(): InternalShortcut[] {
  return Array.from(registry.values()).sort(
    (a, b) => SCOPE_PRIORITY[b.kind] - SCOPE_PRIORITY[a.kind],
  )
}

/** 是否受「焦点须在 Panel 内」门控约束（modal/overlay 类自带焦点上下文，不受限） */
function gatedByFocusRoot(kind: ScopeKind): boolean {
  return kind === 'global' || kind === 'panel' || kind === 'view'
}

/** 是否受「EP 弹窗挂起」约束（挂起期间 modal/overlay 自身快捷键仍可用） */
function gatedBySuspend(kind: ScopeKind): boolean {
  return kind === 'global' || kind === 'panel' || kind === 'view'
}

/**
 * 快捷键分发（纯函数入口）
 *
 * 真实监听与单测都调它。返回 true 表示有快捷键消费了该事件
 * （此时已 preventDefault + stopPropagation）。
 *
 * 守卫顺序：IME 组合中 → 已被组件消费（defaultPrevented）→ 挂起 →
 * 焦点归属 → 优先级降序遍历匹配（editable 守卫 + when 谓词 + exact 匹配）。
 * handler 返回 false = 让权放行；异常 try/catch 隔离：console.error +
 * onError 回调，链不中断。
 */
export function dispatch(e: KeyboardEvent): boolean {
  if (isComposing(e)) return false
  if (e.defaultPrevented) return false

  const suspended = suspendSet.size > 0
  const focusGated = activeRoot !== null && !focusWithinRoot
  const editable = isEditableTarget(e.target)

  for (const s of sortedShortcuts()) {
    if (suspended && gatedBySuspend(s.kind)) continue
    if (focusGated && gatedByFocusRoot(s.kind)) continue
    if (!s.allowInInput && editable && gatedByFocusRoot(s.kind)) continue
    if (s.when && !s.when()) continue
    if (!eventMatches(e, s.parsed)) continue
    try {
      if (s.handler(e) === false) {
        // 显式让权：事件原样放行（capture 命中但不吃掉），交由 registry 之外
        // 的处理器（EP 下拉 Esc / 组件本地 keydown）收尾
        return false
      }
    } catch (err) {
      // 异常隔离：单个快捷键故障不得影响后续按键或打断页面
      // eslint-disable-next-line no-console
      console.error(`[keyboard] 快捷键 "${s.id}" 处理异常:`, err)
      onError?.(err, s.id)
    }
    // handler 抛异常时仍视为已消费（防异常导致事件穿透双响应）
    e.preventDefault()
    e.stopPropagation()
    return true
  }
  return false
}

function onKeydown(e: Event) {
  dispatch(e as KeyboardEvent)
}

function ensureListener() {
  if (listenerAttached || typeof document === 'undefined') return
  // capture 阶段：先于组件内 @keydown（冒泡阶段）拿到事件；
  // 命中即 stopPropagation，组件监听零干扰
  document.addEventListener('keydown', onKeydown, true)
  listenerAttached = true
}

function maybeDetachListener() {
  if (!listenerAttached || registry.size > 0) return
  document.removeEventListener('keydown', onKeydown, true)
  listenerAttached = false
}

/**
 * 注册快捷键，返回注销函数（幂等，可重复调用）
 *
 * combo 非法时 DEV 下 warn 并返回 no-op 注销函数（注册失败不抛出，
 * 快捷键缺失降级为不可用而非页面报错）。
 */
export function registerShortcut(options: ShortcutOptions): () => void {
  const parsed = parseCombo(options.combo)
  if (!parsed) {
    // eslint-disable-next-line no-console
    console.warn(`[keyboard] 快捷键 "${options.id}" 组合键非法，已忽略: ${options.combo}`)
    return () => {}
  }
  registry.set(options.id, { ...options, parsed })
  ensureListener()
  let disposed = false
  return () => {
    if (disposed) return
    disposed = true
    registry.delete(options.id)
    maybeDetachListener()
  }
}

/** 显式注销（与返回的注销函数等价，供按 id 清理） */
export function unregisterShortcut(id: string): void {
  registry.delete(id)
  maybeDetachListener()
}

// ===== 焦点归属（embed 宿主隔离）=====

function onFocusIn(e: FocusEvent) {
  if (!activeRoot) return
  const t = e.target
  focusWithinRoot = t instanceof Node && activeRoot.contains(t)
}

function onFocusOut(e: FocusEvent) {
  if (!activeRoot) return
  // focusout 时 relatedTarget 已知则立即判定；否则等 focusin 修正
  // （焦点移到 Panel 外：relatedTarget 为 null 或不在容器内）
  const related = e.relatedTarget
  if (related instanceof Node) {
    focusWithinRoot = activeRoot.contains(related)
  }
  // relatedTarget 为 null（窗口失焦/移出视口）时保持现值：
  // 窗口失焦期间无按键，回来后 focusin 会重算
}

/**
 * 设置焦点归属根容器（Panel 挂载时调用，传根元素；卸载/销毁传 null）
 *
 * - 未设置（SPA 独立页 / null）：focusWithinRoot 恒 true，不做门控
 * - 设置后：global/panel/view 类快捷键仅在焦点位于根容器内时响应，
 *   embed 模式宿主页输入框打字不误触助手快捷键
 */
export function setActiveRoot(el: HTMLElement | null): void {
  if (activeRoot) {
    document.removeEventListener('focusin', onFocusIn)
    document.removeEventListener('focusout', onFocusOut)
  }
  activeRoot = el
  if (el) {
    const current = document.activeElement
    focusWithinRoot = current instanceof Node && el.contains(current)
    document.addEventListener('focusin', onFocusIn)
    document.addEventListener('focusout', onFocusOut)
  } else {
    focusWithinRoot = true
  }
}

// ===== EP 弹窗挂起 =====

/**
 * 挂起低优先级快捷键（EP el-dialog / ElMessageBox 打开时调用）
 *
 * 挂起期间 global/panel/view 类不响应（防 Ctrl+B 误触），
 * modal/overlay 类不受影响（自建弹层 Esc 仍可用）。
 * 幂等：同 id 重复 push 无副作用，须与 popSuspend 成对。
 */
export function pushSuspend(id: string): void {
  suspendSet.add(id)
}

/** 解除挂起（finally 中调用；不存在的 id 静默忽略） */
export function popSuspend(id: string): void {
  suspendSet.delete(id)
}

// ===== 帮助面板数据 =====

export interface ShortcutInfo {
  id: string
  combo: string
  kind: ScopeKind
  description: string
}

/** 当前激活中的快捷键清单（when 谓词通过才算激活），帮助面板数据源 */
export function listShortcuts(): ShortcutInfo[] {
  return sortedShortcuts()
    .filter((s): s is InternalShortcut & { description: string } =>
      Boolean(s.description) && (!s.when || s.when()))
    .map((s) => ({ id: s.id, combo: s.combo, kind: s.kind, description: s.description }))
}

/** 注册错误回调（handler 异常时除 console.error 外的通知通道） */
export function setOnError(cb: ((err: unknown, id: string) => void) | null): void {
  onError = cb
}

// ===== 生命周期收尾 =====

/**
 * 全量卸载（embed destroy 用）：移除监听、清空注册与挂起、重置焦点根。
 * 幂等，可重复调用。
 */
export function disposeKeyboard(): void {
  registry.clear()
  suspendSet.clear()
  maybeDetachListener()
  setActiveRoot(null)
}
