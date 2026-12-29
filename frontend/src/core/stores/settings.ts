// 运行时可变设置 store：API 地址 / 租户 / 面板状态 / FAB / sidebar 宽度 / 品牌色缓存
// （主题状态机在 modules/settings/theme/store.ts，本 store 不再持有）
//
// 与 core/config 的分工：本 store 管「运行期可变」状态（持久化 localStorage['v3_settings']，
// embed 宿主可注入），编译期只读配置在 core/config.ts（.env）——本 store 的初始值吃 config 单例。
import { defineStore } from 'pinia'
import { configureClient } from '@/core/http/client'
import { config } from '@/core/config'

type FabDockedSide = 'left' | 'right' | null

interface SettingsState {
  apiUrl: string
  tenant: string
  token: string
  /** embed 宿主注入的品牌色缓存（仅持久化记录；theme 体系真值在 modules/settings/theme） */
  primaryColor: string
  panelOpen: boolean
  debugMode: boolean
  chatHistoryEnabled: boolean       // 聊天历史持久化开关，初始值吃 config
  chatHistoryRetentionDays: number  // 保留天数，初始值吃 config
  // FAB 拖动位置与吸附态持久化（null=默认右下角 static 位置）
  fabLeft: number | null
  fabTop: number | null
  fabDocked: FabDockedSide
  // sidebar 宽度拖动持久化（null=未自定义，用 tokens 默认 190px）
  sidebarWidth: number | null
  // sidebar 折叠态持久化：新用户（无存储值/脏数据）默认折叠 true；
  // 用户 toggle 后落盘，此后保持最后选择（设备级，与 sidebarWidth 同语义）
  sidebarCollapsed: boolean
}

const STORAGE_KEY = 'v3_settings'

// 与 theme 模块 blue_white 预设（新用户默认主题）的 accent.brand 一致（core 不允许 import modules，故此处字面量）
const DEFAULT_PRIMARY_COLOR = '#1d4ed8'

function loadFromStorage(): Partial<SettingsState> {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw ? JSON.parse(raw) : {}
  } catch {
    return {}
  }
}

function save(s: SettingsState) {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        apiUrl: s.apiUrl,
        tenant: s.tenant,
        primaryColor: s.primaryColor,
        debugMode: s.debugMode,
        chatHistoryEnabled: s.chatHistoryEnabled,
        chatHistoryRetentionDays: s.chatHistoryRetentionDays,
        fabLeft: s.fabLeft,
        fabTop: s.fabTop,
        fabDocked: s.fabDocked,
        sidebarWidth: s.sidebarWidth,
        sidebarCollapsed: s.sidebarCollapsed,
      }),
    )
  } catch {
    // quota exceeded / private mode：忽略
  }
}

export const useSettingsStore = defineStore('settings', {
  state: (): SettingsState => {
    const persisted = loadFromStorage()
    // FAB 位置持久化校验：必须是合法数值或 null
    const safeFabLeft =
      typeof persisted.fabLeft === 'number' && Number.isFinite(persisted.fabLeft)
        ? persisted.fabLeft
        : null
    const safeFabTop =
      typeof persisted.fabTop === 'number' && Number.isFinite(persisted.fabTop)
        ? persisted.fabTop
        : null
    const safeFabDocked: FabDockedSide =
      persisted.fabDocked === 'left' || persisted.fabDocked === 'right'
        ? persisted.fabDocked
        : null
    // sidebarWidth 持久化校验：宽松上下界 [100, 800]，运行期 clamp 函数再按 panelW 收紧
    const persistedSidebarWidth = persisted.sidebarWidth
    const safeSidebarWidth: number | null =
      typeof persistedSidebarWidth === 'number' &&
      Number.isFinite(persistedSidebarWidth) &&
      persistedSidebarWidth >= 100 && persistedSidebarWidth <= 800
        ? persistedSidebarWidth
        : null
    return {
      apiUrl: persisted.apiUrl ?? config.apiUrl,
      tenant: persisted.tenant || 'default',
      token: persisted.token || '',
      primaryColor: persisted.primaryColor || DEFAULT_PRIMARY_COLOR,
      panelOpen: false,
      debugMode: persisted.debugMode ?? config.debugMode,
      chatHistoryEnabled: persisted.chatHistoryEnabled ?? config.chatHistoryEnabled,
      chatHistoryRetentionDays: persisted.chatHistoryRetentionDays ?? config.chatHistoryRetentionDays,
      fabLeft: safeFabLeft,
      fabTop: safeFabTop,
      fabDocked: safeFabDocked,
      sidebarWidth: safeSidebarWidth,
      // 严格 boolean 校验（?? 会让脏字符串透传）：缺失（新用户）与非法值一律回退折叠
      sidebarCollapsed:
        typeof persisted.sidebarCollapsed === 'boolean' ? persisted.sidebarCollapsed : true,
    }
  },
  getters: {
    isConfigured: (s) => !!s.apiUrl && !!s.tenant,
  },
  actions: {
    applyToClient() {
      configureClient({
        baseURL: this.apiUrl,
      })
    },
    setApiUrl(url: string) {
      this.apiUrl = url
      this.applyToClient()
      save(this.$state)
    },
    setTenant(t: string) {
      this.tenant = t
      this.applyToClient()
      save(this.$state)
    },
    setToken(t: string) {
      this.token = t
      this.applyToClient()
      save(this.$state)
    },
    // 品牌色持久化（仅 state+save）；theme 体系联动（派生变量重算等）在
    // modules/settings/theme/store.ts::setPrimaryColor，由它调本 action
    setPrimaryColor(c: string) {
      this.primaryColor = c
      save(this.$state)
    },
    setChatHistoryEnabled(enabled: boolean) {
      this.chatHistoryEnabled = enabled
      save(this.$state)
    },
    setChatHistoryRetentionDays(days: number) {
      this.chatHistoryRetentionDays = Math.max(0, Math.floor(days))
      save(this.$state)
    },
    togglePanel() {
      this.panelOpen = !this.panelOpen
    },
    setPanelOpen(open: boolean) {
      this.panelOpen = open
    },
    // FAB 位置 / 吸附态持久化（拖动结束 + 吸附切换时调用）
    setFabPosition(left: number | null, top: number | null, side: FabDockedSide) {
      this.fabLeft = left
      this.fabTop = top
      this.fabDocked = side
      save(this.$state)
    },
    // sidebar 宽度持久化（拖动结束 / clamp 时调用）；传 null 清除自定义
    setSidebarWidth(w: number | null) {
      if (w !== null && (!Number.isFinite(w) || w < 100 || w > 800)) return
      this.sidebarWidth = w
      save(this.$state)
    },
    // sidebar 折叠态持久化（ui store 的 toggleSidebar / setSidebarCollapsed 调用）
    setSidebarCollapsed(v: boolean) {
      this.sidebarCollapsed = v
      save(this.$state)
    },
  },
})
