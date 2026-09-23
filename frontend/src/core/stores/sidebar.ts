// 侧边栏折叠菜单配置 store（需求十九：侧边栏动态化）
//
// 架构约束：编辑面板在 modules/knowledge/workspace（ShortcutsPanel），渲染方在
// app/components/Sidebar.vue——架构规则④禁止 modules import @/app，跨树共享状态
// 须下沉 core（参照 ui store 先例），两侧都只依赖 core。
//
// 三态兜底（永不空白）：未登录 / GET 返 null / 网络异常 → `groups` 保持
// DEFAULT_SIDEBAR 深拷贝不动（loadFromServer 仅在服务端返回有效配置时整体覆盖）。
import { defineStore } from 'pinia'
import { getClient } from '@/core/http/client'

// ===== 类型（与 backend app/auth/schemas.py SidebarItem/SidebarGroup 镜像） =====
export interface SidebarItemConfig {
  id: string
  label: string
  prompt: string
}

export interface SidebarGroupConfig {
  id: string
  label: string
  icon: string
  items: SidebarItemConfig[]
}

// ===== 默认预设（自 app/constants/sidebar.ts 平移：3 组 13 项 + emoji map 值） =====
export const DEFAULT_SIDEBAR: SidebarGroupConfig[] = [
  {
    id: 'situation',
    label: '态势分析',
    icon: '📊',
    items: [
      { id: 'threat_overall', label: '威胁态势总览', prompt: '帮我分析所有防区今天的威胁态势，同时给出 PACT 评分和等级' },
      { id: 'threat_high', label: '高危威胁清单', prompt: '列出所有防区近5分钟内高危威胁目标，按威胁等级排序' },
      { id: 'threat_domain', label: '分领域威胁', prompt: '按边、海、空三个领域分析最新威胁分布' },
      { id: 'response_strategy', label: '响应策略建议', prompt: '针对当前威胁，给出推荐的响应设备和策略' },
      { id: 'emergency_plan', label: '应急预案匹配', prompt: '检查是否有匹配的应急预案，给出处置流程' },
      { id: 'zone_compare', label: '区域对比', prompt: '对比该防区核心区、警戒区、监控区的威胁分布' },
      { id: 'weather_impact', label: '气象对监控影响', prompt: '当前天气对设备监控的影响' },
    ],
  },
  {
    id: 'data',
    label: '数据查询',
    icon: '🔍',
    items: [
      { id: 'radar_data', label: '雷达目标查询', prompt: '查询近5分钟内的雷达探测目标' },
      { id: 'device_status', label: '设备状态', prompt: '查询各设备当前在线状态和最近上报' },
      { id: 'alert_history', label: '告警历史', prompt: '查询所有设备最近24小时的告警记录' },
      { id: 'flight_track', label: '飞行轨迹', prompt: '查询这些目标最近的飞行目标轨迹和方位分析' },
    ],
  },
  {
    id: 'prediction',
    label: '趋势预测',
    icon: '📈',
    items: [
      { id: 'predict_daily', label: '日趋势预测', prompt: '基于近30天数据预测明日目标数量趋势' },
      { id: 'predict_hourly', label: '时段热点预测', prompt: '预测今日各时段威胁高发时段' },
    ],
  },
]

// ===== 折叠栏图标库（emoji 直出，跨主题恒定；后端仅限长度，白名单由此保证） =====
// 只收录 Windows Segoe UI Emoji / macOS / Android 三平台字形覆盖稳妥的通用码点
export const SIDEBAR_ICON_OPTIONS: string[] = [
  '📊', '📈', '🔍', '⚙️', '📁', '📚', '🛰️', '🚨', '🗺️', '🧭', '🔭', '💾',
  '🗂️', '📌', '🎯', '🛡️', '⚡', '🌊', '🌧️', '☀️', '🌙', '🚁', '⛵', '🚢',
  '📡', '💡', '🔧', '🧮', '📝', '🔔', '⭐', '❗', '🧠', '🌐', '🗓️', '✅',
  '⚠️',
  // ---- 装备 / 平台 ----
  '🚀', '✈️', '🛩️', '🚤', '⛴️',
  // ---- 指挥 / 通信 / 安全 ----
  '🚩', '🔐', '🔑', '🗝️', '📮', '📶', '🖥️', '📷', '🎥',
  // ---- 环境 / 地理 ----
  '🏔️', '🏝️', '🌅', '🌪️', '❄️', '🌈', '💨', '🌍', '🔆',
  // ---- 数据 / 文档 / 时间 ----
  '📉', '📋', '📖', '🗒️', '📆', '⏰', '⏱️', '🧾', '💹', '🔢',
  // ---- 状态 / 警示 ----
  '🔴', '🟠', '🟡', '🟢', '🔵', '💥', '🔥', '🚫', '⛔️', '♻️',
]

// 动态 id：时间基 36 进制 + 4 位随机，碰撞概率可忽略；后端不强制全局唯一
function genId(prefix: string): string {
  return `${prefix}_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`
}

interface SidebarState {
  groups: SidebarGroupConfig[]
  saving: boolean
}

export const useSidebarStore = defineStore('sidebar', {
  state: (): SidebarState => ({
    groups: JSON.parse(JSON.stringify(DEFAULT_SIDEBAR)) as SidebarGroupConfig[],
    saving: false,
  }),

  actions: {
    // 登录后拉取用户配置；null / 异常均保持现状（未配置=预设，异常=上次有效值）
    async loadFromServer(): Promise<void> {
      try {
        const resp = await getClient().get<{ sidebar: { groups: SidebarGroupConfig[] } | null }>(
          '/v1/auth/me/sidebar',
        )
        if (resp.data.sidebar && Array.isArray(resp.data.sidebar.groups)) {
          this.groups = resp.data.sidebar.groups
        }
      } catch (e) {
        // 网络/认证异常：静默降级用预设（401 已由拦截器接管切登录页）
        console.warn('[sidebar] load config failed, fallback to default:', e)
      }
    },

    // PUT 全量覆写；服务端响应回写本地（保存即生效），失败向上抛由面板 notify
    async saveToServer(): Promise<void> {
      this.saving = true
      try {
        const resp = await getClient().put<{ sidebar: { groups: SidebarGroupConfig[] } | null }>(
          '/v1/auth/me/sidebar',
          { groups: this.groups },
        )
        if (resp.data.sidebar && Array.isArray(resp.data.sidebar.groups)) {
          this.groups = resp.data.sidebar.groups
        }
      } finally {
        this.saving = false
      }
    },

    // ===== 本地编辑 mutations（编辑面板直改，保存时整体 PUT） =====
    addGroup(): void {
      this.groups.push({ id: genId('g'), label: '新分组', icon: '📊', items: [] })
    },

    updateGroup(id: string, patch: Partial<Pick<SidebarGroupConfig, 'label' | 'icon'>>): void {
      const g = this.groups.find((x) => x.id === id)
      if (g) Object.assign(g, patch)
    },

    removeGroup(id: string): void {
      const idx = this.groups.findIndex((x) => x.id === id)
      if (idx !== -1) this.groups.splice(idx, 1)
    },

    addItem(groupId: string): void {
      this.groups.find((x) => x.id === groupId)?.items.push({
        id: genId('i'),
        label: '新选项',
        prompt: '',
      })
    },

    updateItem(
      groupId: string,
      itemIdx: number,
      patch: Partial<Pick<SidebarItemConfig, 'label' | 'prompt'>>,
    ): void {
      const item = this.groups.find((x) => x.id === groupId)?.items[itemIdx]
      if (item) Object.assign(item, patch)
    },

    removeItem(groupId: string, itemIdx: number): void {
      const g = this.groups.find((x) => x.id === groupId)
      if (g && itemIdx >= 0 && itemIdx < g.items.length) g.items.splice(itemIdx, 1)
    },

    resetToDefault(): void {
      this.groups = JSON.parse(JSON.stringify(DEFAULT_SIDEBAR)) as SidebarGroupConfig[]
    },
  },
})
