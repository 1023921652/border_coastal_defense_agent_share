// 颜色工具单测：往返一致性 / 边界值 / 非法输入 / WCAG 对比度
//
// 覆盖：
// - HEX 3/6 位互转、大小写无关
// - hexToHsl / hslToHex 往返一致性
// - hexToRgb / rgbToHex 往返一致性
// - hexToRgba / rgbaToHex / rgbaGetAlpha
// - normalizeColor 兼容 hex/rgb/rgba/hsl/hsla
// - contrastRatio / relativeLuminance（WCAG 校准点）
// - clamp 边界：alpha / hue / sat / light
// - 非法输入返 null（防御式）
import { describe, it, expect } from 'vitest'
import {
  hexToRgb,
  rgbToHex,
  rgbToHsl,
  hslToRgb,
  hexToHsl,
  hslToHex,
  hexToRgba,
  rgbaToHex,
  rgbaGetAlpha,
  hslFuncToHsl,
  normalizeColor,
  relativeLuminance,
  contrastRatio,
} from '@/modules/settings/theme/color'

describe('color utils', () => {
  // ============ HEX ↔ RGB ============
  describe('hexToRgb / rgbToHex', () => {
    it('parses 6-digit HEX', () => {
      expect(hexToRgb('#3b82f6')).toEqual({ r: 59, g: 130, b: 246 })
      expect(hexToRgb('3b82f6')).toEqual({ r: 59, g: 130, b: 246 })
    })

    it('expands 3-digit HEX', () => {
      expect(hexToRgb('#abc')).toEqual({ r: 170, g: 187, b: 204 })
      expect(hexToRgb('fff')).toEqual({ r: 255, g: 255, b: 255 })
    })

    it('case-insensitive, outputs lowercase', () => {
      expect(hexToRgb('#ABCDEF')).toEqual({ r: 171, g: 205, b: 239 })
    })

    it('round-trips through rgbToHex', () => {
      const hex = '#3b82f6'
      const rgb = hexToRgb(hex)!
      expect(rgbToHex(rgb.r, rgb.g, rgb.b)).toBe(hex)
    })

    it('clamps out-of-range RGB', () => {
      expect(rgbToHex(300, -10, 128)).toBe('#ff0080')
    })

    it('returns null for invalid HEX', () => {
      expect(hexToRgb('#gggggg')).toBeNull()
      expect(hexToRgb('not-a-color')).toBeNull()
      expect(hexToRgb('')).toBeNull()
      expect(hexToRgb('#12')).toBeNull() // 长度不对
      expect(hexToRgb('#12345')).toBeNull()
    })
  })

  // ============ RGB ↔ HSL ============
  describe('rgbToHsl / hslToRgb', () => {
    it('converts pure red', () => {
      expect(rgbToHsl(255, 0, 0)).toEqual({ h: 0, s: 100, l: 50 })
    })

    it('converts pure green', () => {
      expect(rgbToHsl(0, 255, 0)).toEqual({ h: 120, s: 100, l: 50 })
    })

    it('converts pure blue', () => {
      expect(rgbToHsl(0, 0, 255)).toEqual({ h: 240, s: 100, l: 50 })
    })

    it('gray has zero saturation', () => {
      expect(rgbToHsl(128, 128, 128)).toEqual({ h: 0, s: 0, l: 50 })
    })

    it('round-trips HSL → RGB → HSL within ±1 tolerance', () => {
      const cases = [
        { h: 215, s: 84, l: 62 },
        { h: 0, s: 0, l: 100 },
        { h: 120, s: 50, l: 30 },
        { h: 300, s: 80, l: 70 },
      ]
      for (const c of cases) {
        const rgb = hslToRgb(c.h, c.s, c.l)
        const back = rgbToHsl(rgb.r, rgb.g, rgb.b)
        expect(Math.abs(back.h - c.h)).toBeLessThanOrEqual(1)
        expect(Math.abs(back.s - c.s)).toBeLessThanOrEqual(1)
        expect(Math.abs(back.l - c.l)).toBeLessThanOrEqual(1)
      }
    })

    it('clamps hue and channels', () => {
      const rgb = hslToRgb(400, 150, -10) // 360 + 40, over-sat, negative
      expect(rgb.r).toBeGreaterThanOrEqual(0)
      expect(rgb.r).toBeLessThanOrEqual(255)
    })
  })

  // ============ HEX ↔ HSL ============
  describe('hexToHsl / hslToHex', () => {
    it('converts #3b82f6 to expected HSL', () => {
      const hsl = hexToHsl('#3b82f6')!
      // 精确算法 h≈217（rgb 59,130,246），允许 ±2 误差
      expect(hsl.h).toBeGreaterThanOrEqual(215)
      expect(hsl.h).toBeLessThanOrEqual(220)
      expect(hsl.s).toBeGreaterThanOrEqual(80)
      expect(hsl.s).toBeLessThanOrEqual(95)
      expect(hsl.l).toBeGreaterThanOrEqual(55)
      expect(hsl.l).toBeLessThanOrEqual(65)
    })

    it('round-trips hex → hsl → hex', () => {
      const cases = ['#3b82f6', '#ffffff', '#000000', '#a855f7', '#10b981']
      for (const hex of cases) {
        const hsl = hexToHsl(hex)!
        const back = hslToHex(hsl.h, hsl.s, hsl.l)
        // HSL 往返可能有 ±1 误差，比较近似
        const orig = hexToRgb(hex)!
        const rev = hexToRgb(back)!
        expect(Math.abs(orig.r - rev.r)).toBeLessThanOrEqual(2)
        expect(Math.abs(orig.g - rev.g)).toBeLessThanOrEqual(2)
        expect(Math.abs(orig.b - rev.b)).toBeLessThanOrEqual(2)
      }
    })

    it('returns null for invalid HEX', () => {
      expect(hexToHsl('#xyz')).toBeNull()
      expect(hexToHsl('')).toBeNull()
    })
  })

  // ============ hexToRgba / rgbaToHex / rgbaGetAlpha ============
  describe('hexToRgba / rgbaToHex / rgbaGetAlpha', () => {
    it('composes rgba with alpha', () => {
      expect(hexToRgba('#3b82f6', 0.1)).toBe('rgba(59, 130, 246, 0.1)')
      expect(hexToRgba('#000000', 0)).toBe('rgba(0, 0, 0, 0)')
      expect(hexToRgba('#ffffff', 1)).toBe('rgba(255, 255, 255, 1)')
    })

    it('clamps alpha', () => {
      expect(hexToRgba('#3b82f6', -1)).toBe('rgba(59, 130, 246, 0)')
      expect(hexToRgba('#3b82f6', 2)).toBe('rgba(59, 130, 246, 1)')
    })

    it('returns null for invalid HEX', () => {
      expect(hexToRgba('not-hex', 0.5)).toBeNull()
    })

    it('parses rgba → hex', () => {
      expect(rgbaToHex('rgba(59, 130, 246, 0.5)')).toBe('#3b82f6')
      expect(rgbaToHex('rgb(0, 0, 0)')).toBe('#000000')
      expect(rgbaToHex('rgba(255,255,255,1)')).toBe('#ffffff')
    })

    it('extracts alpha', () => {
      expect(rgbaGetAlpha('rgba(1,2,3,0.5)')).toBe(0.5)
      expect(rgbaGetAlpha('rgba(1,2,3)')).toBe(1)
      expect(rgbaGetAlpha('rgb(1,2,3)')).toBe(1)
      expect(rgbaGetAlpha('not-rgba')).toBeNull()
    })

    it('clamps extracted alpha', () => {
      // rgba pattern 允许任意小数，clamp 在 [0,1]
      expect(rgbaGetAlpha('rgba(1,2,3,1.5)')).toBe(1)
      expect(rgbaGetAlpha('rgba(1,2,3,-0.5)')).toBe(0)
    })
  })

  // ============ hslFuncToHsl ============
  describe('hslFuncToHsl', () => {
    it('parses hsl() function', () => {
      expect(hslFuncToHsl('hsl(215, 84%, 62%)')).toEqual({ h: 215, s: 84, l: 62 })
      expect(hslFuncToHsl('hsla(0, 0%, 100%, 0.5)')).toEqual({ h: 0, s: 0, l: 100 })
    })

    it('clamps values', () => {
      expect(hslFuncToHsl('hsl(400, 150%, -10%)')).toEqual({ h: 360, s: 100, l: 0 })
    })

    it('returns null for invalid', () => {
      expect(hslFuncToHsl('hsl(abc)')).toBeNull()
      expect(hslFuncToHsl('not-hsl')).toBeNull()
    })
  })

  // ============ normalizeColor ============
  describe('normalizeColor', () => {
    it('passes through valid HEX', () => {
      expect(normalizeColor('#3b82f6')).toBe('#3b82f6')
      expect(normalizeColor('3b82f6')).toBe('#3b82f6')
      expect(normalizeColor('#ABC')).toBe('#aabbcc')
      expect(normalizeColor('#ABCDEF')).toBe('#abcdef')
    })

    it("passes through 'transparent' as-is", () => {
      expect(normalizeColor('transparent')).toBe('transparent')
      expect(normalizeColor('TRANSPARENT')).toBe('transparent')
    })

    it('converts rgba → hex', () => {
      expect(normalizeColor('rgba(59, 130, 246, 0.5)')).toBe('#3b82f6')
      expect(normalizeColor('rgb(0,0,0)')).toBe('#000000')
    })

    it('converts hsl → hex', () => {
      // hsl(0, 0%, 100%) = #ffffff
      expect(normalizeColor('hsl(0, 0%, 100%)')).toBe('#ffffff')
      // hsl(0, 100%, 50%) = #ff0000
      expect(normalizeColor('hsl(0, 100%, 50%)')).toBe('#ff0000')
    })

    it('returns null for invalid', () => {
      expect(normalizeColor('')).toBeNull()
      expect(normalizeColor('not-a-color')).toBeNull()
      expect(normalizeColor('#xyz')).toBeNull()
    })

    it('handles non-string input', () => {
      expect(normalizeColor(null as unknown as string)).toBeNull()
      expect(normalizeColor(undefined as unknown as string)).toBeNull()
    })
  })

  // ============ WCAG 对比度 ============
  describe('relativeLuminance / contrastRatio', () => {
    it('white luminance ≈ 1.0', () => {
      expect(relativeLuminance('#ffffff')).toBeCloseTo(1.0, 2)
    })

    it('black luminance = 0', () => {
      expect(relativeLuminance('#000000')).toBe(0)
    })

    it('returns -1 for invalid HEX', () => {
      expect(relativeLuminance('not-hex')).toBe(-1)
    })

    it('white vs black contrast = 21', () => {
      expect(contrastRatio('#ffffff', '#000000')).toBeCloseTo(21, 1)
      expect(contrastRatio('#000000', '#ffffff')).toBeCloseTo(21, 1)
    })

    it('same color contrast = 1', () => {
      expect(contrastRatio('#3b82f6', '#3b82f6')).toBe(1)
    })

    it('default theme text vs panel contrast ≥ 4.5 (WCAG AA)', () => {
      // text #e2e8f0 vs bg_panel #1e2a3a
      const r = contrastRatio('#e2e8f0', '#1e2a3a')
      expect(r).toBeGreaterThanOrEqual(4.5)
    })

    it('returns -1 if either color invalid', () => {
      // 注意：'bad' 实际是合法 3 位 HEX（#bbaadd），故用真正非法输入
      expect(contrastRatio('#ffffff', 'not-a-color')).toBe(-1)
      expect(contrastRatio('not-a-color', '#ffffff')).toBe(-1)
      expect(contrastRatio('#zzzzzz', '#ffffff')).toBe(-1)
    })
  })
})
