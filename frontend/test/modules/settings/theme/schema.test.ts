// sanitizeTheme 内置预设归一化 + custom fallback 单测
//
// 背景：内置预设（ocean_blue/blue_white/red_white）的 colors 以后端存量副本形式
// 存储，与前端 PRESETS 常量存在漂移温床（旧版本保存 / 历史 PUT）。漂移副本被
// 原样保留时会出现「选中预设卡但 tint 非预设值」的错乱态（预设卡初始与
// 切回后样式不一致的根因）。sanitizeTheme 现将内置预设整体归一化为前端常量。
//
// 覆盖：
// - 内置预设（缺组 / 含漂移合法值）→ 整体归一化为 PRESETS 当前定义
// - custom 缺组：回填 DEFAULT_THEME；自定义合法字段原样保留
import { describe, it, expect } from 'vitest'
import {
  DEFAULT_THEME,
  PRESETS,
  cloneThemeColors,
  sanitizeTheme,
} from '@/modules/settings/theme/schema'
import type { ThemeColors } from '@/modules/settings/theme/schema'

/** 仿后端存量旧主题：完整 blue_white 颜色但缺三级按钮组（+可选 spa 组） */
function legacyBlueWhite(drop: Array<keyof ThemeColors> = []): unknown {
  const colors = cloneThemeColors(PRESETS.blue_white.colors) as Record<string, unknown>
  for (const key of ['buttonLight', 'buttonPlain', 'buttonPlainLight', ...drop]) {
    delete colors[key]
  }
  return { version: 3, preset: 'blue_white', colors }
}

describe('sanitizeTheme 内置预设归一化', () => {
  it('内置预设缺三级按钮组 → 整体归一化为该预设（非 ocean_blue）', () => {
    const result = sanitizeTheme(legacyBlueWhite())
    expect(result.colors.buttonLight).toEqual(PRESETS.blue_white.colors.buttonLight)
    expect(result.colors.buttonPlain).toEqual(PRESETS.blue_white.colors.buttonPlain)
    expect(result.colors.buttonPlainLight).toEqual(PRESETS.blue_white.colors.buttonPlainLight)
  })

  it('内置预设含漂移合法值 → 归一化为 PRESETS（回归：预设卡初始/切回一致）', () => {
    const raw = legacyBlueWhite() as { colors: { buttonLight?: unknown } }
    // 后端存量副本携带与前端预设不同的合法 buttonLight（漂移深 tint）
    raw.colors.buttonLight = {
      bg: 'rgba(59,130,246,0.4)', bg_hover: 'rgba(37,99,235,0.6)',
      border: 'rgba(59,130,246,0.5)', text: '#ffffff', text_hover: '#ffffff',
    }
    const result = sanitizeTheme(raw)
    expect(result.preset).toBe('blue_white')
    expect(result.colors.buttonLight).toEqual(PRESETS.blue_white.colors.buttonLight)
  })

  it('spa 组缺失同样按预设归一化（同模式无感升级组）', () => {
    const result = sanitizeTheme(legacyBlueWhite(['spa']))
    expect(result.colors.spa).toEqual(PRESETS.blue_white.colors.spa)
  })
})

describe('sanitizeTheme custom 分支', () => {
  it('custom 缺组 → 回填 DEFAULT_THEME', () => {
    const colors = cloneThemeColors(DEFAULT_THEME.colors) as Record<string, unknown>
    for (const key of ['buttonLight', 'buttonPlain', 'buttonPlainLight']) {
      delete colors[key]
    }
    const result = sanitizeTheme({ version: 3, preset: 'custom', colors })
    expect(result.preset).toBe('custom')
    expect(result.colors.buttonPlain).toEqual(DEFAULT_THEME.colors.buttonPlain)
  })

  it('custom 的自定义合法字段原样保留（不被 DEFAULT 基座改写）', () => {
    const colors = cloneThemeColors(DEFAULT_THEME.colors) as { buttonLight?: unknown }
    colors.buttonLight = {
      bg: '#112233', bg_hover: '#223344', border: '#334455',
      text: '#ffffff', text_hover: '#ffffff',
    }
    const result = sanitizeTheme({ version: 3, preset: 'custom', colors })
    expect(result.colors.buttonLight).toEqual(colors.buttonLight)
  })
})
