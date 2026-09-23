// core/keyboard 公共面：组合键工具 + 调度中心 + 焦点陷阱 + 列表漫游
export {
  parseCombo,
  eventMatches,
  isEditableTarget,
  isComposing,
  getFocusable,
  normalizeKey,
  isMacPlatform,
  type ParsedCombo,
} from './keys'
export {
  SCOPE_PRIORITY,
  registerShortcut,
  unregisterShortcut,
  dispatch,
  setActiveRoot,
  pushSuspend,
  popSuspend,
  listShortcuts,
  setOnError,
  disposeKeyboard,
  type ScopeKind,
  type ShortcutOptions,
  type ShortcutInfo,
} from './registry'
export { useFocusTrap, type FocusTrap, type FocusTrapOptions } from './use-focus-trap'
export { useRovingList, type RovingList, type RovingListOptions } from './use-roving-list'
