// core ui store 测试（需求二十三：panelMaximized / sidebarCollapsed 下沉）
//
// 覆盖：
// - 视图切换既有行为回归（setView / toggleView）
// - toggleMaximize 翻转 panelMaximized（多次连续翻转）
// - toggleSidebar 翻转 / setSidebarCollapsed 显式设置（新用户默认折叠）
// - sidebarCollapsed 持久化（v3_settings：预置展开态/落盘回读/脏数据回退）
// - pendingSettingsTab（'?' 键 → 设置 shortcuts tab 跨树中转）
import { describe, it, expect, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useUiStore } from '@/core/stores/ui'

beforeEach(() => {
  localStorage.removeItem('v3_settings') // ui 初值吃 v3_settings，防跨用例污染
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

describe('sidebarCollapsed（自 Panel.vue 下沉；新用户默认折叠）', () => {
  it('新用户初始 true；toggleSidebar 翻转 / setSidebarCollapsed 显式设置', () => {
    const ui = useUiStore()
    expect(ui.sidebarCollapsed).toBe(true)
    ui.toggleSidebar()
    expect(ui.sidebarCollapsed).toBe(false)
    ui.setSidebarCollapsed(true)
    expect(ui.sidebarCollapsed).toBe(true)
    ui.setSidebarCollapsed(false)
    expect(ui.sidebarCollapsed).toBe(false)
  })
})

describe('sidebarCollapsed 持久化（v3_settings）', () => {
  it('预置展开态 → 老用户保持既有选择（初始展开）', () => {
    localStorage.setItem('v3_settings', JSON.stringify({ sidebarCollapsed: false }))
    setActivePinia(createPinia()) // 新 pinia 触发 settings 重新读盘
    const ui = useUiStore()
    expect(ui.sidebarCollapsed).toBe(false)
  })

  it('预置折叠态 → 初始折叠', () => {
    localStorage.setItem('v3_settings', JSON.stringify({ sidebarCollapsed: true }))
    setActivePinia(createPinia())
    expect(useUiStore().sidebarCollapsed).toBe(true)
  })

  it('toggleSidebar 后落盘 v3_settings，新 store 实例回读保持', () => {
    const ui = useUiStore()
    ui.toggleSidebar() // 折叠 → 展开
    const saved = JSON.parse(localStorage.getItem('v3_settings') || '{}')
    expect(saved.sidebarCollapsed).toBe(false)
    setActivePinia(createPinia())
    expect(useUiStore().sidebarCollapsed).toBe(false)
  })

  it('setSidebarCollapsed 同样落盘', () => {
    const ui = useUiStore()
    ui.setSidebarCollapsed(true)
    expect(JSON.parse(localStorage.getItem('v3_settings') || '{}').sidebarCollapsed).toBe(true)
  })

  it('脏数据（非 boolean）→ 回退默认折叠', () => {
    localStorage.setItem('v3_settings', JSON.stringify({ sidebarCollapsed: 'yes' }))
    setActivePinia(createPinia())
    expect(useUiStore().sidebarCollapsed).toBe(true)
  })

  it('v3_settings 缺字段（老版本数据）→ 回退默认折叠', () => {
    localStorage.setItem('v3_settings', JSON.stringify({ apiUrl: 'http://x' }))
    setActivePinia(createPinia())
    expect(useUiStore().sidebarCollapsed).toBe(true)
  })
})
