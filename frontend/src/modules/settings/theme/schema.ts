// 主题核心：类型定义 + 预设 + 应用器 + 校验（v3 区域→组件两级）
//
// 设计：
// - 15 大类 92 项（v2 的 11 组 + card/status/scrollbar 三组 + spa 演示页组 + 区域解耦字段 + dialog.title/text）
//   组件级变量零跨组件共享：改 header.bg 不会影响 input.bg（v1 旧版通过共享 surface.bg_light 联动）
// - accent 组保留跨组件品牌色：brand/accent/danger 是设计语义跨组件统一（按钮 / 链接 / logo）
// - card 组是卡片族通用底色（workspace 三卡 / 通知条目 / 弹层内卡），消除深底玻璃拟态硬编码
// - status 组是语义状态色（success/warning/info，danger 复用 accent.danger），消除散落硬编码
// - scrollbar 组是全局滚动条（thumb 通道 + hover 加深）
// - spa 组是 SPA 独立演示页（App.vue 登录后引导页），独立于聊天面板可单独调整
// - radius / font / shadow 是数值字段，全局四档共享（视觉节奏，不分组件）
// - 派生变量（dim/glow）由 applyTheme 集中算
// - THEME_SCHEMA_VERSION=3：v2→v3 新增 11 字段。迁移策略=重置为 DEFAULT_THEME（用户已确认，
//   新旧字段视觉语义无法机器推导——v2 无 card 组时 workspace 卡片是硬编码白色，不存在「迁移值」）

import { hexToRgba, normalizeColor, rgbaGetAlpha } from './color'
// hljs 双主题样式：?url 只取构建产物地址，不静态引入（避免两套主题同时全局生效）
import githubLightUrl from 'highlight.js/styles/github.css?url'
import githubDarkUrl from 'highlight.js/styles/github-dark.css?url'

// ============ 类型：11 组 43 字段 ============
export interface PageColors {
  bg: string
}

export interface HeaderColors {
  bg: string
  text: string
  title: string
  border: string  // rgba
  icon: string
  icon_hover: string
  logo: string            // 顶部彩虹线主色
  logo_accent: string     // 顶部彩虹线副色
  icon_hover_bg: string   // rgba，功能按钮 hover 底色
}

export interface SidebarColors {
  bg: string
  text: string
  muted: string
  border: string  // rgba
  fold_bg: string
  fold_border: string  // rgba
  fold_hover: string
  hover_bg: string  // rgba，分组头 hover 底色
  active: string    // 菜单项 hover/激活文字色
  active_bg: string // rgba，菜单项 hover/激活底色
}

export interface MessagesColors {
  user_bg: string
  user_text: string
  user_hover: string
  asst_bg: string
  asst_text: string
  asst_hover: string
  link: string
  danger: string        // 发送失败边框 / 重试按钮 / 错误文字 / 工具徽章错误态
  warn: string          // 搜索命中闪烁
  action: string        // 气泡操作按钮（复制/编辑）图标色
  action_bg: string     // rgba，操作/取消按钮 hover 底色
  badge_success: string // 工具徽章完成绿
}

export interface InputColors {
  bg: string
  text: string
  placeholder: string
  border: string  // rgba
  focus: string
  icon: string          // 图标按钮静止色（发送禁用底复用）
  icon_hover_bg: string // rgba，图标按钮悬浮底色
  icon_hover: string    // 图标悬浮色（附件/语音/删图 hover、录音态统一）
  send_bg: string       // 发送按钮（含气泡编辑确认）主色
  send_hover: string    // 发送按钮悬浮色
  send_text: string     // 发送按钮文字色
}

export interface ButtonColors {
  primary: string
  hover: string
  text: string
}

/** 朴素/次要按钮（关闭、取消、tab、图标钮、面包屑等）：软底 + 描边，与实心 ButtonColors 独立配置 */
export interface ButtonPlainColors {
  bg: string          // 静止底色（可 rgba 半透明）
  bg_hover: string    // 悬浮底色
  border: string      // 描边
  text: string        // 文字/图标色
  text_hover: string  // 悬浮文字色
}

/** 浅实心按钮（新建知识库、应用主题、企业选中卡等次级主操作）：主色 tint 半透明底 + 主色系描边（原 dim/glow 派生的显式化） */
export interface ButtonLightColors {
  bg: string
  bg_hover: string
  border: string
  text: string
  text_hover: string
}

/** 浅朴素按钮（tab、面包屑段、图标钮、关闭钮静止态等）：透明底无边，hover 才显底 */
export interface ButtonPlainLightColors {
  bg: string
  bg_hover: string
  border: string
  text: string
  text_hover: string
}

export interface DialogColors {
  bg: string
  title: string  // 标题文字（hex）
  text: string  // 正文/表单文字（hex）
  border: string  // rgba
  overlay: string  // rgba
  shadow: string  // rgba
}

export interface AccentColors {
  brand: string
  accent: string
  danger: string
  strong_border: string  // rgba
}

export interface CardColors {
  bg: string
  text: string
  muted: string
  border: string     // rgba
  hover_bg: string   // rgba
  tag_bg: string     // rgba
}

export interface StatusColors {
  success: string
  warning: string
  info: string
}

export interface ScrollbarColors {
  thumb: string        // rgba
  thumb_hover: string  // rgba
}

export interface RadiusTokens {
  lg: number
  md: number
  sm: number
  pill: number
}

export interface FontTokens {
  base: number
  sm: number
  lg: number
  xl: number
}

export interface ShadowTokens {
  sm: number  // alpha 0-1
  md: number
  lg: number
}

/** SPA 独立演示页（App.vue 登录后全屏引导页），独立于聊天面板各区域 */
export interface SpaColors {
  bg: string            // 整页底色
  header_bg: string     // 顶部横幅背景
  header_title: string  // 横幅标题（边海防智能助手）
  header_text: string   // 副标题 + 用户徽章 + 退出按钮文字
  header_border: string // rgba，横幅底边线 + 退出按钮边框
  card_bg: string       // 引导卡片背景
  card_border: string   // rgba，引导卡片描边
  card_title: string    // 卡片标题（助手已就绪）
  card_text: string     // 卡片正文 + 特性块说明文字
  feature_bg: string    // 特性块背景（态势分析…四块）
  accent: string        // 特性块标题强调色
  danger: string        // 退出按钮 hover（危险态）
}

export interface ThemeColors {
  page: PageColors
  header: HeaderColors
  sidebar: SidebarColors
  messages: MessagesColors
  input: InputColors
  button: ButtonColors
  buttonLight: ButtonLightColors
  buttonPlain: ButtonPlainColors
  buttonPlainLight: ButtonPlainLightColors
  dialog: DialogColors
  accent: AccentColors
  card: CardColors
  status: StatusColors
  scrollbar: ScrollbarColors
  radius: RadiusTokens
  font: FontTokens
  shadow: ShadowTokens
  spa: SpaColors
}

export type ThemePreset = 'ocean_blue' | 'blue_white' | 'red_white' | 'custom'

/** schema 版本号，结构升级时递增 + 在 migrateTheme 增加迁移逻辑 */
export const THEME_SCHEMA_VERSION = 3

export interface ThemeConfig {
  version: number
  preset: ThemePreset
  colors: ThemeColors
}

// ============ 深拷贝 ============
/**
 * 深拷贝 ThemeColors。
 *
 * 用 JSON 法而非 structuredClone：
 * - 颜色数据全是 string + number，JSON 安全
 * - Vue reactive proxy 顶层传入 structuredClone 会抛 DataCloneError
 * - JSON 序列化时 Vue 3 reactive proxy 自动递归 unwrap，无需 toRaw
 * - 性能 ~2-3x，浏览器 100% 兼容
 */
export function cloneThemeColors(c: ThemeColors): ThemeColors {
  return JSON.parse(JSON.stringify(c))
}

/** 深拷贝整个 ThemeConfig（含 version + preset） */
export function cloneTheme(t: ThemeConfig): ThemeConfig {
  return { version: t.version, preset: t.preset, colors: cloneThemeColors(t.colors) }
}

// ============ 预设 ============
type PresetKey = Exclude<ThemePreset, 'custom'>

export const PRESETS: Record<PresetKey, { label: string; colors: ThemeColors }> = {
  ocean_blue: {
    label: '边海防蓝',
    colors: {
      page: { bg: '#1a2332' },
      header: {
        bg: '#162030', text: '#e2e8f0', title: '#3b82f6', border: 'rgba(71,85,105,0.5)',
        icon: '#94a3b8', icon_hover: '#3b82f6', logo: '#3b82f6', logo_accent: '#38bdf8',
        icon_hover_bg: 'rgba(255,255,255,0.04)',
      },
      sidebar: {
        bg: '#1e2a3a', text: '#e2e8f0', muted: '#94a3b8', border: 'rgba(71,85,105,0.5)',
        fold_bg: '#243447', fold_border: 'rgba(71,85,105,0.5)', fold_hover: '#3b82f6',
        hover_bg: 'rgba(255,255,255,0.04)', active: '#3b82f6', active_bg: 'rgba(59,130,246,0.1)',
      },
      messages: {
        user_bg: '#243447', user_text: '#e2e8f0', user_hover: '#2d3f54',
        asst_bg: '#1a2332', asst_text: '#e2e8f0', asst_hover: '#243447', link: '#3b82f6',
        danger: '#ef4444', warn: '#f59e0b', action: '#94a3b8',
        action_bg: 'rgba(255,255,255,0.04)', badge_success: '#10b981',
      },
      input: {
        bg: '#162030', text: '#e2e8f0', placeholder: '#64748b', border: 'rgba(71,85,105,0.5)', focus: 'transparent',
        icon: '#94a3b8', icon_hover_bg: 'rgba(255,255,255,0.04)', icon_hover: '#3b82f6',
        send_bg: '#3b82f6', send_hover: '#2563eb', send_text: '#ffffff',
      },
      button: { primary: '#3b82f6', hover: '#2563eb', text: '#ffffff' },
      // 浅实心默认 = 原 dim/glow/dim-text 派生值显式化（深色主题白字）
      buttonLight: {
        bg: 'rgba(59,130,246,0.1)', bg_hover: 'rgba(37,99,235,0.3)',
        border: 'rgba(59,130,246,0.3)', text: '#ffffff', text_hover: '#ffffff',
      },
      // 朴素按钮默认 = 升级前消费方视觉基调（半透明白软底 / 灰蓝文字）
      buttonPlain: {
        bg: 'rgba(255,255,255,0.06)', bg_hover: 'rgba(255,255,255,0.12)',
        border: 'rgba(71,85,105,0.5)', text: '#cbd5e1', text_hover: '#ffffff',
      },
      // 浅朴素默认 = 现 tab/图标钮静止态视觉（透明底 / muted 字 / hover 显底）
      buttonPlainLight: {
        bg: 'transparent', bg_hover: 'rgba(255,255,255,0.06)',
        border: 'transparent', text: '#94a3b8', text_hover: '#e2e8f0',
      },
      dialog: { bg: '#1e2a3a', title: '#e2e8f0', text: '#e2e8f0', border: 'rgba(71,85,105,0.5)', overlay: 'rgba(0,0,0,0.5)', shadow: 'rgba(0,0,0,0.35)' },
      accent: { brand: '#3b82f6', accent: '#38bdf8', danger: '#ef4444', strong_border: 'rgba(148,163,184,0.7)' },
      card: { bg: '#1e2a3a', text: '#e2e8f0', muted: '#94a3b8', border: 'rgba(71,85,105,0.5)', hover_bg: 'rgba(255,255,255,0.04)', tag_bg: 'rgba(59,130,246,0.15)' },
      status: { success: '#10b981', warning: '#f59e0b', info: '#3b82f6' },
      scrollbar: { thumb: 'rgba(148,163,184,0.3)', thumb_hover: 'rgba(148,163,184,0.5)' },
      radius: { lg: 16, md: 10, sm: 6, pill: 999 },
      font: { base: 14, sm: 12, lg: 16, xl: 18 },
      shadow: { sm: 0.15, md: 0.30, lg: 0.50 },
      // 演示页默认 = 升级前各消费 token 现值（视觉零变化）
      spa: {
        bg: '#1a2332', header_bg: '#162030', header_title: '#3b82f6', header_text: '#e2e8f0',
        header_border: 'rgba(71,85,105,0.5)', card_bg: '#243447', card_border: 'rgba(71,85,105,0.5)',
        card_title: '#3b82f6', card_text: '#94a3b8', feature_bg: '#2d3f54', accent: '#3b82f6',
        danger: '#ef4444',
      },
    },
  },
  blue_white: {
    label: '经典蓝',
    colors: {
      page: { bg: '#f8fafc' },
      header: {
        bg: '#ffffff', text: '#000000', title: '#1d4ed8', border: 'rgba(15,23,42,0.08)',
        icon: '#64748b', icon_hover: '#1d4ed8', logo: '#1d4ed8', logo_accent: '#60a5fa',
        icon_hover_bg: 'rgba(15,23,42,0.05)',
      },
      sidebar: {
        bg: '#ffffff', text: '#000000', muted: '#000000', border: 'rgba(15,23,42,0.08)',
        fold_bg: '#ffffff', fold_border: 'rgba(15,23,42,0.1)', fold_hover: '#1d4ed8',
        hover_bg: 'rgba(15,23,42,0.04)', active: '#1d4ed8', active_bg: 'rgba(29,78,216,0.08)',
      },
      messages: {
        user_bg: '#dbeafe', user_text: '#000000', user_hover: '#c7ddf8',
        asst_bg: '#ffffff', asst_text: '#000000', asst_hover: '#f1f5f9', link: '#1d4ed8',
        danger: '#dc2626', warn: '#d97706', action: '#000000',
        action_bg: 'rgba(15,23,42,0.04)', badge_success: '#16a34a',
      },
      input: {
        bg: '#ffffff', text: '#000000', placeholder: '#000000', border: 'rgba(15,23,42,0.12)', focus: 'transparent',
        icon: '#64748b', icon_hover_bg: 'rgba(15,23,42,0.06)', icon_hover: '#1d4ed8',
        send_bg: '#1d4ed8', send_hover: '#1e40af', send_text: '#ffffff',
      },
      button: { primary: '#1d4ed8', hover: '#1e40af', text: '#ffffff' },
      // 浅实心浅色主题：tint 底近白，text 用深字（原 dim-text 的 isLightColor 分支固化）
      buttonLight: {
        bg: 'rgba(29,78,216,0.1)', bg_hover: 'rgba(30,64,175,0.25)',
        border: 'rgba(29,78,216,0.3)', text: '#0f172a', text_hover: '#1d4ed8',
      },
      buttonPlain: {
        bg: '#f5f7fa', bg_hover: '#e8eef7',
        border: 'rgba(15,23,42,0.14)', text: '#475569', text_hover: '#1d4ed8',
      },
      buttonPlainLight: {
        bg: 'transparent', bg_hover: 'rgba(15,23,42,0.06)',
        border: 'transparent', text: '#64748b', text_hover: '#0f172a',
      },
      dialog: { bg: '#ffffff', title: '#000000', text: '#000000', border: 'rgba(15,23,42,0.1)', overlay: 'rgba(15,23,42,0.4)', shadow: 'rgba(15,23,42,0.18)' },
      accent: { brand: '#1d4ed8', accent: '#3b82f6', danger: '#dc2626', strong_border: 'rgba(30,64,175,0.4)' },
      card: { bg: '#ffffff', text: '#000000', muted: '#000000', border: 'rgba(15,23,42,0.1)', hover_bg: 'rgba(15,23,42,0.04)', tag_bg: 'rgba(29,78,216,0.1)' },
      status: { success: '#16a34a', warning: '#d97706', info: '#1d4ed8' },
      scrollbar: { thumb: 'rgba(100,116,139,0.35)', thumb_hover: 'rgba(100,116,139,0.55)' },
      radius: { lg: 16, md: 10, sm: 6, pill: 999 },
      font: { base: 14, sm: 12, lg: 16, xl: 18 },
      shadow: { sm: 0.08, md: 0.15, lg: 0.25 },
      spa: {
        bg: '#f8fafc', header_bg: '#ffffff', header_title: '#1d4ed8', header_text: '#334155',
        header_border: 'rgba(15,23,42,0.08)', card_bg: '#ffffff', card_border: 'rgba(15,23,42,0.08)',
        card_title: '#1d4ed8', card_text: '#64748b', feature_bg: '#dbeafe', accent: '#1d4ed8',
        danger: '#dc2626',
      },
    },
  },
  red_white: {
    label: '经典红',
    colors: {
      page: { bg: '#f8fafc' },
      header: {
        bg: '#ffffff', text: '#000000', title: '#dc2626', border: 'rgba(15,23,42,0.08)',
        icon: '#64748b', icon_hover: '#dc2626', logo: '#dc2626', logo_accent: '#f87171',
        icon_hover_bg: 'rgba(15,23,42,0.05)',
      },
      sidebar: {
        bg: '#ffffff', text: '#000000', muted: '#000000', border: 'rgba(15,23,42,0.08)',
        fold_bg: '#ffffff', fold_border: 'rgba(15,23,42,0.1)', fold_hover: '#dc2626',
        hover_bg: 'rgba(15,23,42,0.04)', active: '#dc2626', active_bg: 'rgba(220,38,38,0.08)',
      },
      messages: {
        user_bg: '#fee2e2', user_text: '#000000', user_hover: '#fecaca',
        asst_bg: '#ffffff', asst_text: '#000000', asst_hover: '#f1f5f9', link: '#dc2626',
        danger: '#ea580c', warn: '#d97706', action: '#000000',
        action_bg: 'rgba(15,23,42,0.04)', badge_success: '#16a34a',
      },
      input: {
        bg: '#ffffff', text: '#000000', placeholder: '#000000', border: 'rgba(15,23,42,0.12)', focus: 'transparent',
        icon: '#64748b', icon_hover_bg: 'rgba(15,23,42,0.06)', icon_hover: '#dc2626',
        send_bg: '#dc2626', send_hover: '#b91c1c', send_text: '#ffffff',
      },
      button: { primary: '#dc2626', hover: '#b91c1c', text: '#ffffff' },
      buttonLight: {
        bg: 'rgba(220,38,38,0.08)', bg_hover: 'rgba(185,28,28,0.22)',
        border: 'rgba(220,38,38,0.3)', text: '#0f172a', text_hover: '#dc2626',
      },
      buttonPlain: {
        bg: '#faf5f5', bg_hover: '#f3e6e6',
        border: 'rgba(185,28,28,0.18)', text: '#5b5454', text_hover: '#dc2626',
      },
      buttonPlainLight: {
        bg: 'transparent', bg_hover: 'rgba(15,23,42,0.06)',
        border: 'transparent', text: '#64748b', text_hover: '#dc2626',
      },
      dialog: { bg: '#ffffff', title: '#000000', text: '#000000', border: 'rgba(185,28,28,0.18)', overlay: 'rgba(15,23,42,0.4)', shadow: 'rgba(15,23,42,0.18)' },
      accent: { brand: '#dc2626', accent: '#f87171', danger: '#ea580c', strong_border: 'rgba(185,28,28,0.4)' },
      card: { bg: '#ffffff', text: '#000000', muted: '#000000', border: 'rgba(15,23,42,0.1)', hover_bg: 'rgba(15,23,42,0.04)', tag_bg: 'rgba(220,38,38,0.1)' },
      status: { success: '#16a34a', warning: '#d97706', info: '#dc2626' },
      scrollbar: { thumb: 'rgba(100,116,139,0.35)', thumb_hover: 'rgba(100,116,139,0.55)' },
      radius: { lg: 16, md: 10, sm: 6, pill: 999 },
      font: { base: 14, sm: 12, lg: 16, xl: 18 },
      shadow: { sm: 0.08, md: 0.15, lg: 0.25 },
      spa: {
        bg: '#f8fafc', header_bg: '#ffffff', header_title: '#dc2626', header_text: '#334155',
        header_border: 'rgba(15,23,42,0.08)', card_bg: '#ffffff', card_border: 'rgba(15,23,42,0.08)',
        card_title: '#dc2626', card_text: '#64748b', feature_bg: '#fee2e2', accent: '#dc2626',
        danger: '#ea580c',
      },
    },
  },
}

// 新用户默认主题 = 经典蓝（blue_white 浅色）。无显式保存偏好的用户（后端
// preferences NULL → theme=null）经 store.ts 回退到此常量，单一真相源。
export const DEFAULT_THEME: ThemeConfig = {
  version: THEME_SCHEMA_VERSION,
  preset: 'blue_white',
  colors: cloneThemeColors(PRESETS.blue_white.colors),
}

// ============ 应用器 ============
/**
 * 写入 92 个用户变量 + 12 个派生变量到 :root。
 *
 * 派生算法集中在此：
 * - brand-dim / brand-glow：从 accent.brand 派生（focus / hover 晕圈）
 * - accent-dim / danger-dim：从 accent.accent / accent.danger 派生
 * - status-*-dim：从 status.success / warning / info 派生（徽章底色 / 边框晕圈）
 */
export function applyTheme(theme: ThemeConfig): void {
  const root = document.documentElement
  const {
    page, header, sidebar, messages, input, button, buttonLight, buttonPlain, buttonPlainLight, dialog, accent,
    card, status, scrollbar, radius, font, shadow, spa,
  } = theme.colors

  // A 页面（1）
  setVar(root, '--ba-page-bg', page.bg)

  // B 顶部栏（9）
  setVar(root, '--ba-header-bg', header.bg)
  setVar(root, '--ba-header-text', header.text)
  setVar(root, '--ba-header-title', header.title)
  setVar(root, '--ba-header-border', header.border)
  // 功能按钮（搜索/用户空间/信息中心/设置/最大化/最小化）图标两态，
  // 独立于 button 组（用户可单独调整，不随全局按钮主色联动）
  setVar(root, '--ba-header-icon', header.icon)
  setVar(root, '--ba-header-icon-hover', header.icon_hover)
  // 彩虹线两色 + 功能按钮 hover 底：独立于 accent/card 组
  setVar(root, '--ba-header-logo', header.logo)
  setVar(root, '--ba-header-logo-accent', header.logo_accent)
  setVar(root, '--ba-header-icon-hover-bg', header.icon_hover_bg)

  // C 侧边栏（10）
  setVar(root, '--ba-sidebar-bg', sidebar.bg)
  setVar(root, '--ba-sidebar-text', sidebar.text)
  setVar(root, '--ba-sidebar-muted', sidebar.muted)
  setVar(root, '--ba-sidebar-border', sidebar.border)
  // 折叠把手（sidebar/main 边界圆钮）三态，独立于 messages/button 组
  setVar(root, '--ba-sidebar-fold-bg', sidebar.fold_bg)
  setVar(root, '--ba-sidebar-fold-border', sidebar.fold_border)
  setVar(root, '--ba-sidebar-fold-hover', sidebar.fold_hover)
  // 分组头 hover 底 + 菜单激活两态：独立于 card/accent 组
  setVar(root, '--ba-sidebar-hover-bg', sidebar.hover_bg)
  setVar(root, '--ba-sidebar-active', sidebar.active)
  setVar(root, '--ba-sidebar-active-bg', sidebar.active_bg)

  // D 消息气泡（12）
  setVar(root, '--ba-messages-user-bg', messages.user_bg)
  setVar(root, '--ba-messages-user-text', messages.user_text)
  setVar(root, '--ba-messages-user-hover', messages.user_hover)
  setVar(root, '--ba-messages-asst-bg', messages.asst_bg)
  setVar(root, '--ba-messages-asst-text', messages.asst_text)
  setVar(root, '--ba-messages-asst-hover', messages.asst_hover)
  setVar(root, '--ba-messages-link', messages.link)
  // 失败/警示/操作按钮/徽章：独立于 accent/status/card/button 组
  setVar(root, '--ba-messages-danger', messages.danger)
  setVar(root, '--ba-messages-warn', messages.warn)
  setVar(root, '--ba-messages-action', messages.action)
  setVar(root, '--ba-messages-action-bg', messages.action_bg)
  setVar(root, '--ba-messages-badge-success', messages.badge_success)

  // E 输入栏（13）
  setVar(root, '--ba-input-bg', input.bg)
  setVar(root, '--ba-input-text', input.text)
  setVar(root, '--ba-input-placeholder', input.placeholder)
  setVar(root, '--ba-input-border', input.border)
  setVar(root, '--ba-input-focus', input.focus)
  // 图标按钮/发送按钮：独立于 sidebar/accent/button 组
  setVar(root, '--ba-input-icon', input.icon)
  setVar(root, '--ba-input-icon-hover-bg', input.icon_hover_bg)
  setVar(root, '--ba-input-icon-hover', input.icon_hover)
  setVar(root, '--ba-input-send-bg', input.send_bg)
  setVar(root, '--ba-input-send-hover', input.send_hover)
  setVar(root, '--ba-input-send-text', input.send_text)

  // F 按钮（3）：实心主按钮（登录/弹窗确定/新建库/开始解析等主要操作）
  setVar(root, '--ba-button-primary', button.primary)
  setVar(root, '--ba-button-hover', button.hover)
  setVar(root, '--ba-button-text', button.text)

  // F2 朴素按钮（5）：关闭/取消/tab/图标钮/面包屑等次要按钮，与实心组独立配置
  setVar(root, '--ba-button-plain-bg', buttonPlain.bg)
  setVar(root, '--ba-button-plain-bg-hover', buttonPlain.bg_hover)
  setVar(root, '--ba-button-plain-border', buttonPlain.border)
  setVar(root, '--ba-button-plain-text', buttonPlain.text)
  setVar(root, '--ba-button-plain-text-hover', buttonPlain.text_hover)

  // F3 浅实心按钮（5）：次级主操作（新建知识库/应用主题/企业选中卡），
  // 原.dim/glow 派生 token 的显式化替代（派生已退役）
  setVar(root, '--ba-button-light-bg', buttonLight.bg)
  setVar(root, '--ba-button-light-bg-hover', buttonLight.bg_hover)
  setVar(root, '--ba-button-light-border', buttonLight.border)
  setVar(root, '--ba-button-light-text', buttonLight.text)
  setVar(root, '--ba-button-light-text-hover', buttonLight.text_hover)

  // F4 浅朴素按钮（5）：tab/面包屑段/图标钮/关闭钮静止态，透明底无边 hover 显底
  setVar(root, '--ba-button-plain-light-bg', buttonPlainLight.bg)
  setVar(root, '--ba-button-plain-light-bg-hover', buttonPlainLight.bg_hover)
  setVar(root, '--ba-button-plain-light-border', buttonPlainLight.border)
  setVar(root, '--ba-button-plain-light-text', buttonPlainLight.text)
  setVar(root, '--ba-button-plain-light-text-hover', buttonPlainLight.text_hover)

  // G 对话框（6）
  setVar(root, '--ba-dialog-bg', dialog.bg)
  setVar(root, '--ba-dialog-title', dialog.title)
  setVar(root, '--ba-dialog-text', dialog.text)
  setVar(root, '--ba-dialog-border', dialog.border)
  setVar(root, '--ba-dialog-overlay', dialog.overlay)
  setVar(root, '--ba-dialog-shadow', dialog.shadow)

  // H 强调（4）
  setVar(root, '--ba-accent-brand', accent.brand)
  setVar(root, '--ba-accent-accent', accent.accent)
  setVar(root, '--ba-accent-danger', accent.danger)
  setVar(root, '--ba-accent-strong-border', accent.strong_border)

  // H2 卡片（6，卡片族通用：workspace 三卡 / 通知条目 / 弹层内卡 / 登录卡）
  setVar(root, '--ba-card-bg', card.bg)
  setVar(root, '--ba-card-text', card.text)
  setVar(root, '--ba-card-muted', card.muted)
  setVar(root, '--ba-card-border', card.border)
  setVar(root, '--ba-card-hover-bg', card.hover_bg)
  setVar(root, '--ba-card-tag-bg', card.tag_bg)

  // H3 状态色（3，语义状态：工具徽章完成态 / 上传徽章 / 通知 severity）
  setVar(root, '--ba-status-success', status.success)
  setVar(root, '--ba-status-warning', status.warning)
  setVar(root, '--ba-status-info', status.info)

  // H4 滚动条（2，全局）
  setVar(root, '--ba-scrollbar-thumb', scrollbar.thumb)
  setVar(root, '--ba-scrollbar-thumb-hover', scrollbar.thumb_hover)

  // I 圆角（4，数值 → px）
  setVar(root, '--ba-radius-lg', `${radius.lg}px`)
  setVar(root, '--ba-radius-md', `${radius.md}px`)
  setVar(root, '--ba-radius-sm', `${radius.sm}px`)
  setVar(root, '--ba-radius-pill', `${radius.pill}px`)

  // J 字号（4，数值 → px）
  setVar(root, '--ba-font-base', `${font.base}px`)
  setVar(root, '--ba-font-sm', `${font.sm}px`)
  setVar(root, '--ba-font-lg', `${font.lg}px`)
  setVar(root, '--ba-font-xl', `${font.xl}px`)

  // K 阴影（3，数值 alpha → 完整 box-shadow 表达式）
  setVar(root, '--ba-shadow-sm', `0 2px 8px rgba(0,0,0,${shadow.sm})`)
  setVar(root, '--ba-shadow-md', `0 8px 24px rgba(0,0,0,${shadow.md})`)
  setVar(root, '--ba-shadow-lg', `0 16px 48px rgba(0,0,0,${shadow.lg})`)

  // O 演示页（12，SPA 独立引导页，独立于聊天面板各区域）
  setVar(root, '--ba-spa-bg', spa.bg)
  setVar(root, '--ba-spa-header-bg', spa.header_bg)
  setVar(root, '--ba-spa-header-title', spa.header_title)
  setVar(root, '--ba-spa-header-text', spa.header_text)
  setVar(root, '--ba-spa-header-border', spa.header_border)
  setVar(root, '--ba-spa-card-bg', spa.card_bg)
  setVar(root, '--ba-spa-card-border', spa.card_border)
  setVar(root, '--ba-spa-card-title', spa.card_title)
  setVar(root, '--ba-spa-card-text', spa.card_text)
  setVar(root, '--ba-spa-feature-bg', spa.feature_bg)
  setVar(root, '--ba-spa-accent', spa.accent)
  setVar(root, '--ba-spa-danger', spa.danger)

  // 派生（11）：brand-dim / brand-glow / button-dim / button-glow / button-hover-dim / button-hover-glow / accent-dim / danger-dim / status-*-dim
  const brandHex = normalizeColor(accent.brand) ?? accent.brand
  const accentHex = normalizeColor(accent.accent) ?? accent.accent
  const dangerHex = normalizeColor(accent.danger) ?? accent.danger
  const successHex = normalizeColor(status.success) ?? status.success
  const warningHex = normalizeColor(status.warning) ?? status.warning
  const infoHex = normalizeColor(status.info) ?? status.info
  setVar(root, '--ba-brand-dim', hexToRgba(brandHex, 0.1) ?? 'rgba(59,130,246,0.1)')
  setVar(root, '--ba-brand-glow', hexToRgba(brandHex, 0.3) ?? 'rgba(59,130,246,0.3)')
  setVar(root, '--ba-accent-dim', hexToRgba(accentHex, 0.12) ?? 'rgba(56,189,248,0.12)')
  setVar(root, '--ba-danger-dim', hexToRgba(dangerHex, 0.15) ?? 'rgba(239,68,68,0.15)')
  setVar(root, '--ba-status-success-dim', hexToRgba(successHex, 0.12) ?? 'rgba(16,185,129,0.12)')
  setVar(root, '--ba-status-warning-dim', hexToRgba(warningHex, 0.12) ?? 'rgba(245,158,11,0.12)')
  setVar(root, '--ba-status-info-dim', hexToRgba(infoHex, 0.12) ?? 'rgba(59,130,246,0.12)')

  // 区域级派生（5）：从各区域强调色派生 dim/glow，替代原先借用全局 brand-dim 等的错位消费
  const foldHoverHex = normalizeColor(sidebar.fold_hover) ?? sidebar.fold_hover
  const msgDangerHex = normalizeColor(messages.danger) ?? messages.danger
  const msgLinkHex = normalizeColor(messages.link) ?? messages.link
  const inputFocusHex = normalizeColor(input.focus) ?? input.focus
  setVar(root, '--ba-sidebar-fold-glow', hexToRgba(foldHoverHex, 0.4) ?? 'rgba(59,130,246,0.4)')
  // 折叠把手 hover 字色：按 fold_hover 亮度自动取对比色（fold_hover 做实底，
  // 字色不能再复用品牌色系变量——三套预设 fold_hover≡active 曾致同色叠加图标消失）
  setVar(root, '--ba-sidebar-fold-text', isLightColor(sidebar.fold_hover) ? '#0f172a' : '#ffffff')
  setVar(root, '--ba-messages-danger-dim', hexToRgba(msgDangerHex, 0.15) ?? 'rgba(239,68,68,0.15)')
  setVar(root, '--ba-messages-link-dim', hexToRgba(msgLinkHex, 0.1) ?? 'rgba(59,130,246,0.1)')
  setVar(root, '--ba-input-focus-dim', hexToRgba(inputFocusHex, 0.1) ?? 'rgba(59,130,246,0.1)')

  // 代码高亮主题随 page.bg 深浅联动（幂等：仅翻转 link.disabled，预览拖动无性能问题）
  syncCodeTheme(isLightColor(page.bg))
}

// ============ hljs 代码高亮双主题 ============
// 深色主题下浅底代码岛（或反之）不可读：按 page.bg 亮度在 github / github-dark
// 两套官方主题间切换，语法 token 色完全跟随。用 <link disabled> 切换——
// 两个样式表只加载一次、切换零闪烁（CSS 双主题标准做法）。
let _codeLinks: { light: HTMLLinkElement; dark: HTMLLinkElement } | null = null

function ensureCodeThemeLinks(): { light: HTMLLinkElement; dark: HTMLLinkElement } | null {
  if (_codeLinks) return _codeLinks
  try {
    const make = (href: string, startDisabled: boolean): HTMLLinkElement => {
      const link = document.createElement('link')
      link.rel = 'stylesheet'
      link.href = href
      link.disabled = startDisabled
      document.head.appendChild(link)
      return link
    }
    // 先启用浅色（默认主题 blue_white 经典蓝为浅底；深色预设由首次 applyTheme 按亮度校正）
    _codeLinks = {
      light: make(githubLightUrl, false),
      dark: make(githubDarkUrl, true),
    }
    return _codeLinks
  } catch {
    // 注入失败（极端环境）静默降级保持单主题，不影响 applyTheme 主流程
    return null
  }
}

function syncCodeTheme(isLight: boolean): void {
  const links = ensureCodeThemeLinks()
  if (!links) return
  links.light.disabled = !isLight
  links.dark.disabled = isLight
}

/** WCAG 相对亮度判断（hex #rrggbb）：≥0.5 视为浅色。非法输入按深色处理 */
export function isLightColor(hex: string): boolean {
  try {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex).trim())
    if (!m) return false
    const n = parseInt(m[1], 16)
    const chan = (v: number): number => {
      const s = v / 255
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
    }
    const lum =
      0.2126 * chan((n >> 16) & 0xff) +
      0.7152 * chan((n >> 8) & 0xff) +
      0.0722 * chan(n & 0xff)
    return lum >= 0.5
  } catch {
    return false
  }
}

function setVar(root: HTMLElement, name: string, value: string | number): void {
  root.style.setProperty(name, String(value))
}

// ============ 校验 / 迁移 ============
/**
 * 合法性校验 + 向前兼容填充。
 *
 * 处理：
 * - null / undefined / 非对象 → 返 DEFAULT_THEME
 * - version 字段缺失或低于当前 → migrateTheme 补齐
 * - preset 非法 → 'custom'
 * - HEX / rgba / number 字段非法 → 单字段 fallback 到 DEFAULT_THEME 对应字段
 * - 字段缺失 → 同上
 */
export function sanitizeTheme(raw: unknown): ThemeConfig {
  if (!raw || typeof raw !== 'object') return cloneDefault()
  const r = raw as Record<string, any>

  // version 校验 + 迁移
  const rawVersion = typeof r.version === 'number' ? r.version : 1
  if (rawVersion > THEME_SCHEMA_VERSION) {
    // 未来版本数据落到旧前端：用默认（保守）
    return cloneDefault()
  }
  const migrated = rawVersion < THEME_SCHEMA_VERSION ? migrateTheme(r, rawVersion) : r

  // preset 校验
  const preset: ThemePreset = isValidPreset(migrated.preset) ? migrated.preset : 'custom'

  // 内置预设归一化：预设 colors 以前端常量为准，后端存量副本漂移时加载即自愈
  //（「选中预设卡但颜色非预设值」的错乱态只在加载瞬间存在；用户微调走
  // switchToCustom → preset='custom' 保存，不经过本分支。
  // PRESETS 是静态字面量，天然满足 schema，无需逐字段校验）
  if (preset !== 'custom') {
    return {
      version: THEME_SCHEMA_VERSION,
      preset,
      colors: cloneThemeColors(PRESETS[preset].colors),
    }
  }

  // colors 逐字段校验（custom：fallback 基座取 DEFAULT_THEME；
  // 存量旧主题缺四级按钮组/spa 组时按默认值回填）
  const fallback = DEFAULT_THEME.colors
  const c = migrated.colors ?? {}
  const colors: ThemeColors = {
    page: sanitizePage(c.page, fallback.page),
    header: sanitizeHeader(c.header, fallback.header),
    sidebar: sanitizeSidebar(c.sidebar, fallback.sidebar),
    messages: sanitizeMessages(c.messages, fallback.messages),
    input: sanitizeInput(c.input, fallback.input),
    button: sanitizeButton(c.button, fallback.button),
    // buttonPlain / buttonLight / buttonPlainLight 整组后端 Optional（纯新增，旧数据无此组时落预设默认）
    buttonPlain: sanitizeButtonPlain(c.buttonPlain, fallback.buttonPlain),
    buttonLight: sanitizeButtonLight(c.buttonLight, fallback.buttonLight),
    buttonPlainLight: sanitizeButtonPlainLight(c.buttonPlainLight, fallback.buttonPlainLight),
    dialog: sanitizeDialog(c.dialog, fallback.dialog),
    accent: sanitizeAccent(c.accent, fallback.accent),
    card: sanitizeCard(c.card, fallback.card),
    status: sanitizeStatus(c.status, fallback.status),
    scrollbar: sanitizeScrollbar(c.scrollbar, fallback.scrollbar),
    radius: sanitizeRadius(c.radius, fallback.radius),
    font: sanitizeFont(c.font, fallback.font),
    shadow: sanitizeShadow(c.shadow, fallback.shadow),
    // spa 整组后端 Optional（v3 无感升级）：旧数据无此组时落预设默认
    spa: sanitizeSpa(c.spa, fallback.spa),
  }

  return {
    version: THEME_SCHEMA_VERSION,
    preset,
    colors,
  }
}

function cloneDefault(): ThemeConfig {
  return {
    version: THEME_SCHEMA_VERSION,
    preset: DEFAULT_THEME.preset,
    colors: cloneThemeColors(DEFAULT_THEME.colors),
  }
}

function isValidPreset(v: unknown): v is ThemePreset {
  return v === 'ocean_blue' || v === 'blue_white' || v === 'red_white' || v === 'custom'
}

// ============ 单字段校验 helpers ============
function sanitizeHex(input: unknown, fallback: string): string {
  if (typeof input !== 'string') return fallback
  const norm = normalizeColor(input)
  return norm ?? fallback
}

function sanitizeRgba(input: unknown, fallback: string): string {
  if (typeof input !== 'string') return fallback
  const trimmed = input.trim()
  // transparent 是合法 CSS 全透明字面量（浅朴素组 bg/border 预设使用）
  if (trimmed.toLowerCase() === 'transparent') return 'transparent'
  if (/^rgba?\(/i.test(trimmed)) {
    if (rgbaGetAlpha(trimmed) !== null) return trimmed
  }
  return fallback
}

function sanitizeNumber(input: unknown, fallback: number, min = 0, max = 1000): number {
  if (typeof input !== 'number' || !Number.isFinite(input)) return fallback
  return Math.min(Math.max(input, min), max)
}

// ============ 11 组校验 ============
function sanitizePage(raw: any, fb: PageColors): PageColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
  }
}

function sanitizeHeader(raw: any, fb: HeaderColors): HeaderColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    text: sanitizeHex(raw?.text, fb.text),
    title: sanitizeHex(raw?.title, fb.title),
    border: sanitizeRgba(raw?.border, fb.border),
    // icon/icon_hover/logo/logo_accent/icon_hover_bg 后端 Optional（v3 无感升级）：旧数据缺失时落预设默认
    icon: sanitizeHex(raw?.icon, fb.icon),
    icon_hover: sanitizeHex(raw?.icon_hover, fb.icon_hover),
    logo: sanitizeHex(raw?.logo, fb.logo),
    logo_accent: sanitizeHex(raw?.logo_accent, fb.logo_accent),
    icon_hover_bg: sanitizeRgba(raw?.icon_hover_bg, fb.icon_hover_bg),
  }
}

function sanitizeSidebar(raw: any, fb: SidebarColors): SidebarColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    text: sanitizeHex(raw?.text, fb.text),
    muted: sanitizeHex(raw?.muted, fb.muted),
    border: sanitizeRgba(raw?.border, fb.border),
    // fold/hover/active 三组后端 Optional（v3 无感升级）：旧数据缺失时落预设默认
    fold_bg: sanitizeHex(raw?.fold_bg, fb.fold_bg),
    fold_border: sanitizeRgba(raw?.fold_border, fb.fold_border),
    fold_hover: sanitizeHex(raw?.fold_hover, fb.fold_hover),
    hover_bg: sanitizeRgba(raw?.hover_bg, fb.hover_bg),
    active: sanitizeHex(raw?.active, fb.active),
    active_bg: sanitizeRgba(raw?.active_bg, fb.active_bg),
  }
}

function sanitizeMessages(raw: any, fb: MessagesColors): MessagesColors {
  return {
    user_bg: sanitizeHex(raw?.user_bg, fb.user_bg),
    user_text: sanitizeHex(raw?.user_text, fb.user_text),
    user_hover: sanitizeHex(raw?.user_hover, fb.user_hover),
    asst_bg: sanitizeHex(raw?.asst_bg, fb.asst_bg),
    asst_text: sanitizeHex(raw?.asst_text, fb.asst_text),
    // asst_hover 及 danger/warn/action/action_bg/badge_success 后端 Optional（v3 无感升级）
    asst_hover: sanitizeHex(raw?.asst_hover, fb.asst_hover),
    link: sanitizeHex(raw?.link, fb.link),
    danger: sanitizeHex(raw?.danger, fb.danger),
    warn: sanitizeHex(raw?.warn, fb.warn),
    action: sanitizeHex(raw?.action, fb.action),
    action_bg: sanitizeRgba(raw?.action_bg, fb.action_bg),
    badge_success: sanitizeHex(raw?.badge_success, fb.badge_success),
  }
}

function sanitizeInput(raw: any, fb: InputColors): InputColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    text: sanitizeHex(raw?.text, fb.text),
    placeholder: sanitizeHex(raw?.placeholder, fb.placeholder),
    border: sanitizeRgba(raw?.border, fb.border),
    focus: sanitizeHex(raw?.focus, fb.focus),
    // icon/send 系列后端 Optional（v3 无感升级）：旧数据缺失时落预设默认
    icon: sanitizeHex(raw?.icon, fb.icon),
    icon_hover_bg: sanitizeRgba(raw?.icon_hover_bg, fb.icon_hover_bg),
    icon_hover: sanitizeHex(raw?.icon_hover, fb.icon_hover),
    send_bg: sanitizeHex(raw?.send_bg, fb.send_bg),
    send_hover: sanitizeHex(raw?.send_hover, fb.send_hover),
    send_text: sanitizeHex(raw?.send_text, fb.send_text),
  }
}

function sanitizeButton(raw: any, fb: ButtonColors): ButtonColors {
  return {
    primary: sanitizeHex(raw?.primary, fb.primary),
    hover: sanitizeHex(raw?.hover, fb.hover),
    text: sanitizeHex(raw?.text, fb.text),
  }
}

/** hex 或 rgba 均合法的颜色字段（朴素按钮底色跨预设两种形态都有） */
function sanitizeHexOrRgba(input: unknown, fallback: string): string {
  const viaHex = sanitizeHex(input, '')
  if (viaHex !== '') return viaHex
  return sanitizeRgba(input, fallback)
}

function sanitizeButtonPlain(raw: any, fb: ButtonPlainColors): ButtonPlainColors {
  return {
    bg: sanitizeHexOrRgba(raw?.bg, fb.bg),
    bg_hover: sanitizeHexOrRgba(raw?.bg_hover, fb.bg_hover),
    border: sanitizeHexOrRgba(raw?.border, fb.border),
    text: sanitizeHex(raw?.text, fb.text),
    text_hover: sanitizeHex(raw?.text_hover, fb.text_hover),
  }
}

/** 浅实心：bg/bg_hover/border 允许 hex/rgba；text 色阶跨预设深浅均有，亦放宽 rgba（transparent 合法） */
function sanitizeButtonLight(raw: any, fb: ButtonLightColors): ButtonLightColors {
  return {
    bg: sanitizeHexOrRgba(raw?.bg, fb.bg),
    bg_hover: sanitizeHexOrRgba(raw?.bg_hover, fb.bg_hover),
    border: sanitizeHexOrRgba(raw?.border, fb.border),
    text: sanitizeHexOrRgba(raw?.text, fb.text),
    text_hover: sanitizeHexOrRgba(raw?.text_hover, fb.text_hover),
  }
}

/** 浅朴素：bg/border 跨预设含 transparent 字面量（rgba），全字段放宽 hex/rgba */
function sanitizeButtonPlainLight(raw: any, fb: ButtonPlainLightColors): ButtonPlainLightColors {
  return {
    bg: sanitizeHexOrRgba(raw?.bg, fb.bg),
    bg_hover: sanitizeHexOrRgba(raw?.bg_hover, fb.bg_hover),
    border: sanitizeHexOrRgba(raw?.border, fb.border),
    text: sanitizeHexOrRgba(raw?.text, fb.text),
    text_hover: sanitizeHexOrRgba(raw?.text_hover, fb.text_hover),
  }
}

function sanitizeDialog(raw: any, fb: DialogColors): DialogColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    // title/text：v3 无感升级（旧后端数据缺失时落预设默认）
    title: sanitizeHex(raw?.title, fb.title),
    text: sanitizeHex(raw?.text, fb.text),
    border: sanitizeRgba(raw?.border, fb.border),
    overlay: sanitizeRgba(raw?.overlay, fb.overlay),
    shadow: sanitizeRgba(raw?.shadow, fb.shadow),
  }
}

function sanitizeAccent(raw: any, fb: AccentColors): AccentColors {
  return {
    brand: sanitizeHex(raw?.brand, fb.brand),
    accent: sanitizeHex(raw?.accent, fb.accent),
    danger: sanitizeHex(raw?.danger, fb.danger),
    strong_border: sanitizeRgba(raw?.strong_border, fb.strong_border),
  }
}

function sanitizeCard(raw: any, fb: CardColors): CardColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    text: sanitizeHex(raw?.text, fb.text),
    muted: sanitizeHex(raw?.muted, fb.muted),
    border: sanitizeRgba(raw?.border, fb.border),
    hover_bg: sanitizeRgba(raw?.hover_bg, fb.hover_bg),
    tag_bg: sanitizeRgba(raw?.tag_bg, fb.tag_bg),
  }
}

function sanitizeStatus(raw: any, fb: StatusColors): StatusColors {
  return {
    success: sanitizeHex(raw?.success, fb.success),
    warning: sanitizeHex(raw?.warning, fb.warning),
    info: sanitizeHex(raw?.info, fb.info),
  }
}

function sanitizeScrollbar(raw: any, fb: ScrollbarColors): ScrollbarColors {
  return {
    thumb: sanitizeRgba(raw?.thumb, fb.thumb),
    thumb_hover: sanitizeRgba(raw?.thumb_hover, fb.thumb_hover),
  }
}

function sanitizeRadius(raw: any, fb: RadiusTokens): RadiusTokens {
  return {
    lg: sanitizeNumber(raw?.lg, fb.lg, 0, 200),
    md: sanitizeNumber(raw?.md, fb.md, 0, 200),
    sm: sanitizeNumber(raw?.sm, fb.sm, 0, 200),
    pill: sanitizeNumber(raw?.pill, fb.pill, 0, 9999),
  }
}

function sanitizeFont(raw: any, fb: FontTokens): FontTokens {
  return {
    base: sanitizeNumber(raw?.base, fb.base, 8, 100),
    sm: sanitizeNumber(raw?.sm, fb.sm, 8, 100),
    lg: sanitizeNumber(raw?.lg, fb.lg, 8, 100),
    xl: sanitizeNumber(raw?.xl, fb.xl, 8, 100),
  }
}

function sanitizeShadow(raw: any, fb: ShadowTokens): ShadowTokens {
  return {
    sm: sanitizeNumber(raw?.sm, fb.sm, 0, 1),
    md: sanitizeNumber(raw?.md, fb.md, 0, 1),
    lg: sanitizeNumber(raw?.lg, fb.lg, 0, 1),
  }
}

function sanitizeSpa(raw: any, fb: SpaColors): SpaColors {
  return {
    bg: sanitizeHex(raw?.bg, fb.bg),
    header_bg: sanitizeHex(raw?.header_bg, fb.header_bg),
    header_title: sanitizeHex(raw?.header_title, fb.header_title),
    header_text: sanitizeHex(raw?.header_text, fb.header_text),
    header_border: sanitizeRgba(raw?.header_border, fb.header_border),
    card_bg: sanitizeHex(raw?.card_bg, fb.card_bg),
    card_border: sanitizeRgba(raw?.card_border, fb.card_border),
    card_title: sanitizeHex(raw?.card_title, fb.card_title),
    card_text: sanitizeHex(raw?.card_text, fb.card_text),
    feature_bg: sanitizeHex(raw?.feature_bg, fb.feature_bg),
    accent: sanitizeHex(raw?.accent, fb.accent),
    danger: sanitizeHex(raw?.danger, fb.danger),
  }
}

/**
 * 版本迁移扩展点。
 *
 * v1 → v2：schema 变化太大（v1 是 4 组 × 18 字段，v2 是 11 组 × 43 字段，且语义不同：
 * v1 surface.bg_light 在 v2 拆为 header.bg + input.bg 两个独立变量），无法机器推导用户意图。
 * 用户已确认「重置为默认」策略：直接返 DEFAULT_THEME。
 *
 * v2 → v3：新增 card/status/scrollbar 三组 11 字段。表面上只是新增（可补默认值），
 * 但这 11 个字段对应的组件（workspace 卡片族 / 通知条目 / 弹层内卡）在 v2 时代全部是
 * 硬编码深底白色，不存在可迁移的「用户旧值」；且 v2 存量主题多为深色系，补默认 card 值
 * 与用户其余组的浅色配置会冲突。用户已确认统一走重置策略。
 *
 * 未来 v3 → v4 时：若字段只是新增（向后兼容），可在 raw 上补默认字段后返回；
 * 若字段语义变更（如本次），仍走重置策略。
 */
function migrateTheme(_raw: any, _fromVersion: number): ThemeConfig {
  return cloneDefault()
}
