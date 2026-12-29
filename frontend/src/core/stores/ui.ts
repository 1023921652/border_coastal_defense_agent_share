// UI 视图状态 store
// 管理 main 区域的视图切换（chat / search / workspace / messages / settings）
// 不持久化：刷新后回到默认 chat 视图（避免脏状态残留）。
// 例外 sidebarCollapsed：新用户默认折叠 + toggle 即落盘——持久化载体在
// core settings store（v3_settings，照 primaryColor「联动方调 action」范式），
// 设备级与 sidebarWidth 同语义
import { defineStore } from 'pinia'
import { ref } from 'vue'

import { useSettingsStore } from '@/core/stores/settings'

export type ActiveView = 'chat' | 'search' | 'workspace' | 'messages' | 'settings'

export const useUiStore = defineStore('ui', () => {
  const activeView = ref<ActiveView>('chat')

  /** toggle 语义：已激活则回 chat；否则切换到目标视图 */
  function toggleView(v: ActiveView) {
    activeView.value = activeView.value === v ? 'chat' : v
  }

  /** 显式设置视图（不 toggle）—— 给 sidebar 任务点击 / embed send 等场景切回 chat */
  function setView(v: ActiveView) {
    activeView.value = v
  }

  // ===== 设置面板 tab 待激活（快捷键 ? 入口迁移到设置 tab）=====
  // 跨树协作：执行方（app/Panel.vue 的 panel.help）与消费方
  // （modules/settings/SettingsPanel）分属不同树，经 core store 中转（架构规则④，
  // 与 panelMaximized 下沉同理）。tab key 用 string：core 不 import modules 的
  // SettingsTab 类型（规则⑤），合法性白名单校验由消费方负责。
  const pendingSettingsTab = ref<string | null>(null)

  /** 打开设置视图并请求激活指定 tab（如 '?' 键 → 'shortcuts'） */
  function openSettingsWithTab(tab: string) {
    setView('settings')
    pendingSettingsTab.value = tab
  }

  /** 消费待激活 tab：读后即清（防下次普通打开设置时重复激活）；null = 无待激活 */
  function consumePendingSettingsTab(): string | null {
    const tab = pendingSettingsTab.value
    pendingSettingsTab.value = null
    return tab
  }

  // ===== 面板几何状态（需求二十三自 Panel.vue 下沉）=====
  // 下沉原因：执行方（modules/chat/store 的 ui_action 消费）与持有方
  // （app/components/Panel.vue）分属不同树，跨树共享须进 core（架构规则④，
  // sidebar store 先例）。几何逻辑（savedGeometry / panelStyle）仍留组件内，
  // 由 watch(this panelMaximized) 驱动。
  const panelMaximized = ref(false)

  /** 最大化/还原切换：只翻状态，几何副作用由 Panel.vue 的 watch 执行 */
  function toggleMaximize() {
    panelMaximized.value = !panelMaximized.value
  }

  // 初值来自持久化载体（新用户/无存储 = 折叠）；变更写回落盘
  const settings = useSettingsStore()
  const sidebarCollapsed = ref(settings.sidebarCollapsed)

  function toggleSidebar() {
    setSidebarCollapsed(!sidebarCollapsed.value)
  }

  function setSidebarCollapsed(v: boolean) {
    sidebarCollapsed.value = v
    settings.setSidebarCollapsed(v)
  }

  return {
    activeView, toggleView, setView,
    pendingSettingsTab, openSettingsWithTab, consumePendingSettingsTab,
    panelMaximized, toggleMaximize,
    sidebarCollapsed, toggleSidebar, setSidebarCollapsed,
  }
})
