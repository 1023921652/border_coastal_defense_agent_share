// 组合键解析与键盘事件守卫工具（core/keyboard 基础层）
//
// 职责边界：本文件只做纯函数运算（解析/匹配/判定），不持有状态、不绑监听；
// 调度与生命周期见 registry.ts。

/** 解析后的组合键。key 为规范化后的 e.key 形式（功能键驼峰 / 单字符原样） */
export interface ParsedCombo {
  key: string
  ctrl: boolean
  shift: boolean
  alt: boolean
  meta: boolean
}

/** 平台判定：macOS 的 mod 键是 Meta，其余平台是 Ctrl */
export function isMacPlatform(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent
  return /Mac|iPhone|iPad|iPod/i.test(ua) || /mac/i.test(navigator.platform ?? '')
}

// 功能键别名表：小写输入 → 标准 e.key 形式
// 同时用于事件侧归一（旧浏览器 'Esc' / 'Spacebar' / 'Up' 等别名映射到标准值）
const KEY_ALIASES: Record<string, string> = {
  esc: 'Escape',
  escape: 'Escape',
  enter: 'Enter',
  return: 'Enter',
  tab: 'Tab',
  space: ' ',
  spacebar: ' ',
  up: 'ArrowUp',
  down: 'ArrowDown',
  left: 'ArrowLeft',
  right: 'ArrowRight',
  arrowup: 'ArrowUp',
  arrowdown: 'ArrowDown',
  arrowleft: 'ArrowLeft',
  arrowright: 'ArrowRight',
  del: 'Delete',
  delete: 'Delete',
  backspace: 'Backspace',
  home: 'Home',
  end: 'End',
  pageup: 'PageUp',
  pagedown: 'PageDown',
  insert: 'Insert',
}

/** 事件/输入双侧通用的 key 归一化：单字符原样，功能键查别名表兜底首字母大写 */
export function normalizeKey(key: string): string {
  if (key.length === 1) return key
  const lower = key.toLowerCase()
  const aliased = KEY_ALIASES[lower]
  if (aliased) return aliased
  if (/^f([1-9]|1[0-2])$/.test(lower)) return lower.toUpperCase()
  // 未收录的多字符 key：保留原样（e.key 已是标准形式）
  return key
}

/**
 * 解析组合键字符串为结构化对象
 *
 * 用法：'ctrl+k' / 'mod+k'（平台自适应）/ '?' / 'escape' / 'shift+f2'
 * 修饰键别名：ctrl/control、shift、alt/option、meta/cmd/command、mod（mac→meta 其余→ctrl）
 *
 * 注意：可打印字符的 Shift 语义已编码在字符内（'?' = Shift+/），注册时直接写 '?'
 * 而不是 'shift+/'（后者在美式键盘上永远匹配不到：按 Shift+/ 时 e.key 是 '?'）。
 *
 * @returns 非法输入（空串 / 空修饰段 / 未知修饰键）返回 null，调用方负责忽略
 */
export function parseCombo(input: string): ParsedCombo | null {
  if (!input) return null
  const parts = input.trim().toLowerCase().split('+')
  // 尾段为 key（最后一段）；空串（'ctrl+' / '+k'）非法
  const rawKey = parts.pop()
  if (!rawKey) return null

  const combo: ParsedCombo = { key: '', ctrl: false, shift: false, alt: false, meta: false }
  for (const part of parts) {
    if (!part) return null
    switch (part) {
      case 'ctrl': case 'control': combo.ctrl = true; break
      case 'shift': combo.shift = true; break
      case 'alt': case 'option': combo.alt = true; break
      case 'meta': case 'cmd': case 'command': combo.meta = true; break
      case 'mod':
        if (isMacPlatform()) combo.meta = true
        else combo.ctrl = true
        break
      default:
        return null
    }
  }
  const key = normalizeKey(rawKey)
  if (!key) return null
  combo.key = key
  return combo
}

/** 事件侧 key 归一化（旧浏览器别名 → 标准形式；单字符原样） */
function normalizeEventKey(key: string): string {
  return normalizeKey(key)
}

/**
 * 组合键匹配（修饰键 exact 语义）
 *
 * - Ctrl+K 不响应 Ctrl+Shift+K（exact 匹配防误触）
 * - 可打印单字符跳过 shift 比较：字符本身已编码 shift 效果
 *   （'?' 需 Shift 按下才产生 e.key='?'；'k' 与 'K' 天然区分大小写组合）
 */
export function eventMatches(e: KeyboardEvent, combo: ParsedCombo): boolean {
  if (e.ctrlKey !== combo.ctrl) return false
  if (e.altKey !== combo.alt) return false
  if (e.metaKey !== combo.meta) return false
  const isPrintable = combo.key.length === 1
  if (!isPrintable && e.shiftKey !== combo.shift) return false
  return normalizeEventKey(e.key) === combo.key
}

/** 文本编辑目标判定：全局快捷键在输入场景下的守卫依据 */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  // isContentEditable 覆盖继承语义；属性兜底防测试环境/旧引擎 getter 缺失
  if (target.isContentEditable) return true
  const ce = target.getAttribute('contenteditable')
  return ce === 'true' || ce === '' || ce === 'plaintext-only'
}

/**
 * IME 输入法组合中判定
 *
 * 中文/日文输入法选词期间事件带 isComposing=true；部分浏览器（Safari 组合末帧）
 * isComposing 已 false 但 keyCode 仍为 229，两个信号取或。
 * 组合期间任何按键（含 Enter 确认候选词）不得触发快捷键。
 */
export function isComposing(e: KeyboardEvent): boolean {
  return e.isComposing || e.keyCode === 229
}

// 可聚焦元素选择器（disabled / type=hidden / tabindex=-1 在选择器层排除）
const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

/**
 * 查询容器内可见可聚焦元素（实时查询，不缓存）
 *
 * 过滤规则：aria-hidden 子树排除；可见性用 getClientRects() 判定
 * （display:none / 宽高为 0 的元素返回空列表）。v-if / 异步渲染后内容
 * 变化不依赖缓存，天然适应动态 DOM。
 */
export function getFocusable(root: HTMLElement | null | undefined): HTMLElement[] {
  if (!root) return []
  let nodes: NodeListOf<HTMLElement>
  try {
    nodes = root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
  } catch {
    return []
  }
  const result: HTMLElement[] = []
  for (const el of Array.from(nodes)) {
    if (el.closest('[aria-hidden="true"]')) continue
    // offsetParent 为 null 的场景包含 display:none 与 fixed 定位（后者合法），
    // 用 getClientRects 统一判定：无布局盒 = 不可见
    if (el.getClientRects().length === 0) continue
    result.push(el)
  }
  return result
}
