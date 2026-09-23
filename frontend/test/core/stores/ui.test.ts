// core ui store 测试（需求二十三：panelMaximized / sidebarCollapsed 下沉）
//
// 覆盖：
// - 视图切换既有行为回归（setView / toggleView）
// - toggleMaximize 翻转 panelMaximized（多次连续翻转）
// - toggleSidebar 翻转 / setSidebarCollapsed 显式设置
// - pendingSettingsTab（'?' 键 → 设置 shortcuts tab 跨树中转）
import { describe, it, expect, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useUiStore } from '@/core/stores/ui'

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('视图切换（既有行为回归）', () => {
  it('初始 activeView = chat', () => {
    expect(useUiStore().activeView).toBe('chat')
  })

  it('setView 显式切换；toggleView 已激活则回 chat', () => {
    const ui = useUiStore()
    ui.setView('workspace')
    expect(ui.activeView).toBe('workspace')
    ui.toggleView('workspace') // 已激活 → 回 chat
    expect(ui.activeView).toBe('chat')
    ui.toggleView('messages') // 未激活 → 切过去
    expect(ui.activeView).toBe('messages')
  })
})

describe('pendingSettingsTab（快捷键 ? 入口 → 设置 tab 中转）', () => {
  it('初始 null；openSettingsWithTab 同时切视图并置待激活 tab', () => {
    const ui = useUiStore()
    expect(ui.pendingSettingsTab).toBeNull()
    ui.openSettingsWithTab('shortcuts')
    expect(ui.activeView).toBe('settings')
    expect(ui.pendingSettingsTab).toBe('shortcuts')
  })

  it('consumePendingSettingsTab 读后即清（防重复激活）', () => {
    const ui = useUiStore()
    ui.openSettingsWithTab('shortcuts')
    expect(ui.consumePendingSettingsTab()).toBe('shortcuts')
    expect(ui.pendingSettingsTab).toBeNull()
    expect(ui.consumePendingSettingsTab()).toBeNull() // 二次消费 = 无待激活
  })

  it('已在设置视图时 openSettingsWithTab 仍生效（不 toggle 回 chat）', () => {
    const ui = useUiStore()
    ui.setView('settings')
    ui.openSettingsWithTab('shortcuts')
    expect(ui.activeView).toBe('settings')
    expect(ui.pendingSettingsTab).toBe('shortcuts')
  })
})

describe('panelMaximized（自 Panel.vue 下沉）', () => {
  it('初始 false；toggleMaximize 翻转', () => {
    const ui = useUiStore()
    expect(ui.panelMaximized).toBe(false)
    ui.toggleMaximize()
    expect(ui.panelMaximized).toBe(true)
    ui.toggleMaximize()
    expect(ui.panelMaximized).toBe(false)
  })
})

describe('sidebarCollapsed（自 Panel.vue 下沉）', () => {
  it('初始 false；toggleSidebar 翻转 / setSidebarCollapsed 显式设置', () => {
    const ui = useUiStore()
    expect(ui.sidebarCollapsed).toBe(false)
    ui.toggleSidebar()
    expect(ui.sidebarCollapsed).toBe(true)
    ui.setSidebarCollapsed(false)
    expect(ui.sidebarCollapsed).toBe(false)
    ui.setSidebarCollapsed(true)
    expect(ui.sidebarCollapsed).toBe(true)
  })
})
