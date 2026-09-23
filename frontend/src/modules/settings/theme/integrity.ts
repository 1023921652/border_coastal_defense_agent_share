// 主题面板 REGION_GROUPS 数据完整性校验 + 类型派生（v3 两级：区域 → 组件）
//
// 设计：
// - ThemeColorPath：递归提取 ThemeColors 所有 'cat.field' 路径（编译期校验 typo）
// - FieldDef.type：显式声明字段类型（'color' | 'number'），由分组数据提供元数据
// - RegionDef / SectionDef：v3 两级结构（一级=界面区域，二级=组件类型）
// - flattenRegionGroups：两级展平为 FieldDef 列表（渲染层 O(1) 索引 / 校验层共用）
// - verifyGroupsIntegrity / verifyRegionsIntegrity：运行期校验全覆盖 54 项 + 无 typo + 无空组
//   单测 + DEV 启动双保险，prod 零开销（仅在 import.meta.env.DEV 调用）

import { DEFAULT_THEME, type ThemeColors } from './schema'

// 递归路径类型：从 ThemeColors 提取所有 'cat.field' 字符串字面量联合
// 例如：'page.bg' | ... | 'shadow.lg'
type ColorPath<T, P extends string = ''> = T extends object
  ? {
      [K in keyof T & string]: ColorPath<
        T[K],
        P extends '' ? K : `${P}.${K}`
      >
    }[keyof T & string]
  : P

export type ThemeColorPath = ColorPath<ThemeColors>

// 字段类型：'color' 用 HEX/rgba 字符串，'number' 用数值（radius/font/shadow）
export type FieldType = 'color' | 'number'

// 字段定义：path 编译期校验，type/rgba 仅展示与校验用途
export interface FieldDef {
  path: ThemeColorPath
  label: string
  type: FieldType
  /** 仅 type='color' 有意义；为 true 时是 rgba 字符串字段 */
  rgba?: boolean
  /** section 内静态小标题分组（如「按钮」菜单内的 实心/朴素）；渲染时组变化处插标题行 */
  group?: string
}

// 分组定义：key 为业务自定义字符串字面量（ThemePanel 内部收窄为 CategoryKey）
export interface GroupDef<K extends string = string> {
  key: K
  label: string
  fields: readonly FieldDef[]
}

// v3 二级：组件类型分组（如「消息气泡」「按钮」）
export interface SectionDef<K extends string = string> {
  key: K
  label: string
  fields: readonly FieldDef[]
}

// v3 一级：界面区域（如「聊天界面」「全局样式」）
export interface RegionDef<K extends string = string> {
  key: K
  label: string
  sections: readonly SectionDef[]
}

/**
 * 两级区域结构展平为 FieldDef 列表。
 *
 * 渲染层构建 path → FieldDef 索引、校验层收集全部引用 path 都用它。
 * 不做去重（去重语义由调用方决定：校验层用 Set，索引层首次写入优先）。
 */
export function flattenRegionGroups(regions: readonly RegionDef[]): FieldDef[] {
  const out: FieldDef[] = []
  for (const region of regions) {
    for (const section of region.sections) {
      out.push(...section.fields)
    }
  }
  return out
}

// 元数据派生：从 FieldDef 读取 type，避免重复判断
export function isColorField(f: FieldDef): boolean {
  return f.type === 'color'
}

export function isNumberField(f: FieldDef): boolean {
  return f.type === 'number'
}

export function isRgbaField(f: FieldDef): boolean {
  return f.type === 'color' && f.rgba === true
}

/**
 * 兼容旧入口：从 path 字符串判断是否 rgba 字段。
 *
 * 新代码应优先用 isRgbaField(f)（基于 FieldDef 元数据）。
 * 本函数保留给少量不持有 FieldDef 的调用点（如单测），
 * 通过 path 后缀粗略判断（v3 中 border/overlay/shadow/hover_bg/tag_bg/thumb 类字段都是 rgba）。
 */
export function isRgbaPath(path: ThemeColorPath): boolean {
  // v3 中 rgba 字段分布：header.border / sidebar.border / input.border /
  // dialog.border / dialog.overlay / dialog.shadow / accent.strong_border /
  // card.border / card.hover_bg / card.tag_bg / scrollbar.thumb / scrollbar.thumb_hover /
  // spa.header_border / spa.card_border
  const RGBA_SUFFIXES = [
    '.border', '.overlay', '.shadow', '.strong_border',
    '.hover_bg', '.tag_bg', '.thumb', '.thumb_hover',
    '.header_border', '.card_border',
  ]
  return RGBA_SUFFIXES.some((s) => path.endsWith(s))
}

/**
 * 校验 GROUPS 数据完整性。
 *
 * 校验三条不变量：
 * 1. 所有 GROUPS 中出现的 path 必须在 DEFAULT_THEME.colors 中真实存在（防 typo / 字段重命名）
 * 2. DEFAULT_THEME.colors 所有字段必须至少在一个 group 中出现（防漏配）
 * 3. 每个 group 至少有 1 个字段（防空组）
 *
 * 失败行为：console.error 列出具体违规项 + throw Error
 * DEV 启动期调用 + vitest 单测双保险；prod 不调用，零运行时开销
 */
export function verifyGroupsIntegrity(groups: readonly GroupDef[]): void {
  const allPaths = new Set<ThemeColorPath>()
  const usedPaths = new Set<ThemeColorPath>()

  // 收集 DEFAULT_THEME.colors 全部字段（v3 = 54 项）
  const colors = DEFAULT_THEME.colors as unknown as Record<string, Record<string, unknown>>
  for (const cat of Object.keys(colors)) {
    for (const field of Object.keys(colors[cat])) {
      allPaths.add(`${cat}.${field}` as ThemeColorPath)
    }
  }

  // 收集 GROUPS 实际引用 + 校验空组
  const emptyGroups: string[] = []
  for (const g of groups) {
    if (g.fields.length === 0) emptyGroups.push(g.key)
    for (const f of g.fields) {
      usedPaths.add(f.path)
    }
  }

  const missing = [...allPaths].filter((p) => !usedPaths.has(p))
  const invalid = [...usedPaths].filter((p) => !allPaths.has(p))

  const errors: string[] = []
  if (missing.length > 0) {
    errors.push(`GROUPS 漏配 CSS 变量（用户无法调整）: ${JSON.stringify(missing)}`)
  }
  if (invalid.length > 0) {
    errors.push(`GROUPS 出现非法 path（typo 或字段已重命名）: ${JSON.stringify(invalid)}`)
  }
  if (emptyGroups.length > 0) {
    errors.push(`GROUPS 存在空组（无字段）: ${JSON.stringify(emptyGroups)}`)
  }

  if (errors.length > 0) {
    const msg = `[Theme] ${errors.join(' | ')}`
    console.error(msg)
    throw new Error(msg)
  }
}

/**
 * 校验 REGION_GROUPS（v3 两级）数据完整性。
 *
 * 在 verifyGroupsIntegrity 三条不变量基础上增加两级结构检查：
 * 4. 每个区域至少有 1 个 section（防空区域）
 * 5. 每个 section 至少有 1 个字段（防空 section）
 *
 * path 覆盖 / typo 校验复用 verifyGroupsIntegrity：把每个 section 视作一个 group。
 */
export function verifyRegionsIntegrity(regions: readonly RegionDef[]): void {
  const emptySections: string[] = []
  const emptyRegions: string[] = []
  const asGroups: GroupDef[] = []

  for (const region of regions) {
    if (region.sections.length === 0) emptyRegions.push(region.key)
    for (const section of region.sections) {
      if (section.fields.length === 0) {
        emptySections.push(`${region.key}.${section.key}`)
      }
      asGroups.push({ key: `${region.key}.${section.key}`, label: section.label, fields: section.fields })
    }
  }

  if (emptyRegions.length > 0 || emptySections.length > 0) {
    const errors: string[] = []
    if (emptyRegions.length > 0) {
      errors.push(`REGION_GROUPS 存在空区域（无 section）: ${JSON.stringify(emptyRegions)}`)
    }
    if (emptySections.length > 0) {
      errors.push(`REGION_GROUPS 存在空 section（无字段）: ${JSON.stringify(emptySections)}`)
    }
    const msg = `[Theme] ${errors.join(' | ')}`
    console.error(msg)
    throw new Error(msg)
  }

  verifyGroupsIntegrity(asGroups)
}
