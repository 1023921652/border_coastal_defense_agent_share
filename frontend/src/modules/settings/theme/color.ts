// 颜色转换 + 对比度工具（HSL / HEX / RGBA 互转 + WCAG 对比度）
//
// 设计原则（工业级）：
// - 防御式：所有解析函数遇非法输入返 null，不抛异常
// - 大小写无关：HEX 输入接受任意大小写，统一输出小写
// - 3 位 HEX 自动扩展（#abc → #aabbcc）
// - clamp 边界：alpha [0,1]、hue mod 360、饱和度/亮度 [0,100]
// - WCAG 2.1 相对亮度算法（sRGB → 线性 RGB）
// - 单元测试覆盖：往返一致性、边界值、非法输入

/** HSL 颜色（h: 0-360, s: 0-100, l: 0-100） */
export interface HslColor {
  h: number
  s: number
  l: number
}

/** RGB 颜色（r/g/b: 0-255） */
export interface RgbColor {
  r: number
  g: number
  b: number
}

const HEX_PATTERN = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i
const RGBA_PATTERN = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*(-?[\d.]+)\s*)?\)$/i
const HSL_FUNC_PATTERN = /^hsla?\(\s*(-?\d+)\s*,\s*(-?[\d.]+)%\s*,\s*(-?[\d.]+)%\s*(?:,\s*(-?[\d.]+)\s*)?\)$/i

function clamp(v: number, min: number, max: number): number {
  return Math.min(Math.max(v, min), max)
}

function normalizeHex(input: string): string | null {
  const m = input.trim().match(HEX_PATTERN)
  if (!m) return null
  let hex = m[1]
  if (hex.length === 3) {
    hex = hex
      .split('')
      .map((c) => c + c)
      .join('')
  }
  return `#${hex.toLowerCase()}`
}

function hueToRgb(p: number, q: number, t: number): number {
  if (t < 0) t += 1
  if (t > 1) t -= 1
  if (t < 1 / 6) return p + (q - p) * 6 * t
  if (t < 1 / 2) return q
  if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6
  return p
}

/** HEX → RGB，非法返 null */
export function hexToRgb(hex: string): RgbColor | null {
  const n = normalizeHex(hex)
  if (!n) return null
  const num = parseInt(n.slice(1), 16)
  return {
    r: (num >> 16) & 0xff,
    g: (num >> 8) & 0xff,
    b: num & 0xff,
  }
}

/** RGB → HEX（输出 #rrggbb 小写） */
export function rgbToHex(r: number, g: number, b: number): string {
  const toHex = (v: number) => clamp(Math.round(v), 0, 255).toString(16).padStart(2, '0')
  return `#${toHex(r)}${toHex(g)}${toHex(b)}`
}

/** RGB → HSL */
export function rgbToHsl(r: number, g: number, b: number): HslColor {
  const rN = clamp(r, 0, 255) / 255
  const gN = clamp(g, 0, 255) / 255
  const bN = clamp(b, 0, 255) / 255
  const max = Math.max(rN, gN, bN)
  const min = Math.min(rN, gN, bN)
  const l = (max + min) / 2
  let h = 0
  let s = 0
  const d = max - min
  if (d !== 0) {
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
    switch (max) {
      case rN:
        h = (gN - bN) / d + (gN < bN ? 6 : 0)
        break
      case gN:
        h = (bN - rN) / d + 2
        break
      default:
        h = (rN - gN) / d + 4
    }
    h *= 60
  }
  return { h: Math.round(h), s: Math.round(s * 100), l: Math.round(l * 100) }
}

/** HSL → RGB */
export function hslToRgb(h: number, s: number, l: number): RgbColor {
  const hN = ((clamp(h, 0, 360) % 360) || 0) / 360
  const sN = clamp(s, 0, 100) / 100
  const lN = clamp(l, 0, 100) / 100
  if (sN === 0) {
    const v = lN * 255
    return { r: v, g: v, b: v }
  }
  const q = lN < 0.5 ? lN * (1 + sN) : lN + sN - lN * sN
  const p = 2 * lN - q
  return {
    r: hueToRgb(p, q, hN + 1 / 3) * 255,
    g: hueToRgb(p, q, hN) * 255,
    b: hueToRgb(p, q, hN - 1 / 3) * 255,
  }
}

/** HEX → HSL，非法返 null */
export function hexToHsl(hex: string): HslColor | null {
  const rgb = hexToRgb(hex)
  if (!rgb) return null
  return rgbToHsl(rgb.r, rgb.g, rgb.b)
}

/** HSL → HEX（h: 0-360, s/l: 0-100，自动 clamp） */
export function hslToHex(h: number, s: number, l: number): string {
  const rgb = hslToRgb(h, s, l)
  return rgbToHex(rgb.r, rgb.g, rgb.b)
}

/** HEX + alpha → rgba 字符串，alpha 自动 clamp [0,1]，HEX 非法返 null */
export function hexToRgba(hex: string, alpha: number): string | null {
  const rgb = hexToRgb(hex)
  if (!rgb) return null
  const a = clamp(alpha, 0, 1)
  return `rgba(${Math.round(rgb.r)}, ${Math.round(rgb.g)}, ${Math.round(rgb.b)}, ${a})`
}

/** rgba(...) / rgb(...) 字符串 → HEX（不含 alpha），非法返 null */
export function rgbaToHex(rgba: string): string | null {
  const m = rgba.trim().match(RGBA_PATTERN)
  if (!m) return null
  const [, r, g, b] = m
  return rgbToHex(parseInt(r, 10), parseInt(g, 10), parseInt(b, 10))
}

/** 解析 rgba 字符串的 alpha 值，非法返 null */
export function rgbaGetAlpha(rgba: string): number | null {
  const m = rgba.trim().match(RGBA_PATTERN)
  if (!m) return null
  return m[4] !== undefined ? clamp(parseFloat(m[4]), 0, 1) : 1
}

/** hsl(h, s%, l%) 函数字符串 → HSL 对象，非法返 null */
export function hslFuncToHsl(input: string): HslColor | null {
  const m = input.trim().match(HSL_FUNC_PATTERN)
  if (!m) return null
  return {
    h: clamp(parseInt(m[1], 10), 0, 360),
    s: clamp(parseFloat(m[2]), 0, 100),
    l: clamp(parseFloat(m[3]), 0, 100),
  }
}

/**
 * 任意颜色字符串 → HEX（#rrggbb），失败返 null。
 * 支持 hex（带/不带 #）/ rgb / rgba / hsl / hsla 多种格式。
 */
export function normalizeColor(input: string): string | null {
  if (typeof input !== 'string') return null
  const s = input.trim()
  if (!s) return null
  // transparent 原样透传（主题字段可用透明关掉对应效果，如输入栏焦点高亮）
  if (s.toLowerCase() === 'transparent') return 'transparent'
  // 优先 hex（兼容无 # 前缀）
  const hex = normalizeHex(s)
  if (hex) return hex
  if (/^rgba?\(/i.test(s)) {
    return rgbaToHex(s)
  }
  if (/^hsla?\(/i.test(s)) {
    const hsl = hslFuncToHsl(s)
    if (!hsl) return null
    const rgb = hslToRgb(hsl.h, hsl.s, hsl.l)
    return rgbToHex(rgb.r, rgb.g, rgb.b)
  }
  return null
}

/**
 * WCAG 2.1 相对亮度（sRGB → 线性 RGB → 加权求和）。
 * 输入 HEX 非法时返 -1（调用方可判失败）。
 */
export function relativeLuminance(hex: string): number {
  const rgb = hexToRgb(hex)
  if (!rgb) return -1
  const toLinear = (c: number) => {
    const v = c / 255
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)
  }
  const r = toLinear(rgb.r)
  const g = toLinear(rgb.g)
  const b = toLinear(rgb.b)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/**
 * 两个颜色的对比度比（WCAG 2.1）。范围 [1, 21]。
 * 任一颜色非法时返 -1。
 */
export function contrastRatio(fg: string, bg: string): number {
  const l1 = relativeLuminance(fg)
  const l2 = relativeLuminance(bg)
  if (l1 < 0 || l2 < 0) return -1
  const lighter = Math.max(l1, l2)
  const darker = Math.min(l1, l2)
  return (lighter + 0.05) / (darker + 0.05)
}
