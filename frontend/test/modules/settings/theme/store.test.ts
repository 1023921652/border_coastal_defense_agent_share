// theme store 登录页主题快照单元测试
//
// 覆盖：
// - 快照写入时机：commitTheme PUT 成功写 / 失败不写；setTheme 防抖 PUT 成功写；
//   loadThemeFromBackend GET 成功写；setPrimaryColor（embed 注入）写
// - initLoginTheme：无快照 no-op / 有快照三同步（state/committed/:root）/
//   非法 JSON no-op / 非法色值 sanitize 兜底不抛
// - resetTheme：有快照回退快照 / 无快照回退 DEFAULT
// - loadThemeFromBackend 失败：有快照回退快照（视觉连续）/ 无快照回退 DEFAULT
// - writeLoginSnapshot：setItem 抛异常（隐私模式/quota）不向上抛
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

// ============ mock 依赖（vi.hoisted 让 factory 可引用）============
const mocks = vi.hoisted(() => ({
  getPreferences: vi.fn(),
  putPreferencesTheme: vi.fn(),
}))

vi.mock('@/modules/settings/theme/api', () => ({
  getPreferences: (...a: unknown[]) => mocks.getPreferences(...a),
  putPreferencesTheme: (...a: unknown[]) => mocks.putPreferencesTheme(...a),
}))
vi.mock('@/core/notify', () => ({
  useNotify: () => ({
    info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn(), critical: vi.fn(),
  }),
}))
vi.mock('@/modules/settings/theme/apiError', () => ({
  explainThemeApiError: () => ({
    status: 500, code: 'server_error', message: 'mock 错误', fieldErrors: [],
  }),
}))

// 必须在 mock 之后导入
import { useThemeStore } from '@/modules/settings/theme/store'
import {
  DEFAULT_THEME,
  PRESETS,
  cloneThemeColors,
} from '@/modules/settings/theme/schema'
import type { ThemeConfig } from '@/modules/settings/theme/schema'

// ============ helpers ============
const SNAPSHOT_KEY = 'v3_login_theme_snapshot'

/** 可识别的测试主题：经典蓝 + 篡改 page.bg/buttonLight 造「后端副本漂移」数据 */
function makeTheme(): ThemeConfig {
  const theme: ThemeConfig = {
    version: 3,
    preset: 'blue_white',
    colors: cloneThemeColors(PRESETS.blue_white.colors),
  }
  theme.colors.page.bg = '#123456'
  return theme
}

describe('theme store 登录页主题快照', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.getPreferences.mockReset()
    mocks.putPreferencesTheme.mockReset()
    localStorage.clear()
  })

  afterEach(() => {
    localStorage.clear()
    vi.useRealTimers()
  })

  // ---- 写入时机 ----

  it('commitTheme PUT 成功后写快照（本地预览阶段不写）', async () => {
    mocks.putPreferencesTheme.mockResolvedValueOnce(undefined)
    const store = useThemeStore()
    store.applyLocalTheme(makeTheme())
    expect(localStorage.getItem(SNAPSHOT_KEY)).toBeNull()

    await store.commitTheme()
    expect(mocks.putPreferencesTheme).toHaveBeenCalledTimes(1)
    const snap = JSON.parse(localStorage.getItem(SNAPSHOT_KEY)!) as ThemeConfig
    expect(snap.preset).toBe('blue_white')
    expect(snap.colors.page.bg).toBe('#123456')
  })

  it('commitTheme PUT 失败不写快照', async () => {
    mocks.putPreferencesTheme.mockRejectedValueOnce(new Error('network'))
    const store = useThemeStore()
    store.applyLocalTheme(makeTheme())

    await store.commitTheme()
    expect(localStorage.getItem(SNAPSHOT_KEY)).toBeNull()
  })

  it('setTheme 防抖 PUT 成功后写快照（PUT 前不写）', async () => {
    vi.useFakeTimers()
    mocks.putPreferencesTheme.mockResolvedValueOnce(undefined)
    const store = useThemeStore()

    store.setTheme(makeTheme())
    expect(localStorage.getItem(SNAPSHOT_KEY)).toBeNull()

    await vi.advanceTimersByTimeAsync(800)
    const snap = JSON.parse(localStorage.getItem(SNAPSHOT_KEY)!) as ThemeConfig
    expect(snap.preset).toBe('blue_white')
  })

  it('loadThemeFromBackend GET 成功后写快照', async () => {
    mocks.getPreferences.mockResolvedValueOnce({ theme: makeTheme() })
    const store = useThemeStore()

    await store.loadThemeFromBackend()
    const snap = JSON.parse(localStorage.getItem(SNAPSHOT_KEY)!) as ThemeConfig
    expect(snap.preset).toBe('blue_white')
    // 内置预设归一化：快照存 PRESETS 当前定义（自定义 page.bg 被覆盖为预设值）
    expect(snap.colors.page.bg).toBe(PRESETS.blue_white.colors.page.bg)
  })

  it('GET 返回内置预设漂移数据 → 加载即归一化为 PRESETS（预设卡初始/切回一致）', async () => {
    const drifted = makeTheme()
    drifted.colors.buttonLight = {
      bg: 'rgba(59,130,246,0.4)', bg_hover: 'rgba(37,99,235,0.6)',
      border: 'rgba(59,130,246,0.5)', text: '#ffffff', text_hover: '#ffffff',
    }
    mocks.getPreferences.mockResolvedValueOnce({ theme: drifted })
    const store = useThemeStore()

    await store.loadThemeFromBackend()

    expect(store.theme.preset).toBe('blue_white')
    expect(store.theme.colors).toEqual(PRESETS.blue_white.colors)
  })

  it('setPrimaryColor（embed 注入）同步写快照', () => {
    const store = useThemeStore()

    store.setPrimaryColor('#ff0000')

    const snap = JSON.parse(localStorage.getItem(SNAPSHOT_KEY)!) as ThemeConfig
    expect(snap.preset).toBe('custom')
    expect(snap.colors.accent.brand).toBe('#ff0000')
  })

  // ---- initLoginTheme ----

  it('无快照时 no-op（保持 DEFAULT）', () => {
    const store = useThemeStore()
    store.initLoginTheme()
    expect(store.theme.preset).toBe(DEFAULT_THEME.preset)
    expect(store.committedTheme.preset).toBe(DEFAULT_THEME.preset)
  })

  it('有快照时三同步：theme / committedTheme / :root CSS 变量', () => {
    localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(makeTheme()))
    const store = useThemeStore()

    store.initLoginTheme()

    // 预设快照读取经 sanitizeTheme 归一化：自定义 page.bg 被预设值覆盖
    const expectedBg = PRESETS.blue_white.colors.page.bg
    expect(store.theme.preset).toBe('blue_white')
    expect(store.theme.colors.page.bg).toBe(expectedBg)
    expect(store.committedTheme.colors.page.bg).toBe(expectedBg)
    expect(document.documentElement.style.getPropertyValue('--ba-page-bg')).toBe(expectedBg)
  })

  it('快照为非法 JSON 时 no-op 不抛', () => {
    localStorage.setItem(SNAPSHOT_KEY, '{not valid json')
    const store = useThemeStore()

    expect(() => store.initLoginTheme()).not.toThrow()
    expect(store.theme.preset).toBe(DEFAULT_THEME.preset)
  })

  it('快照含非法色值时 sanitize 字段级兜底不抛', () => {
    localStorage.setItem(
      SNAPSHOT_KEY,
      JSON.stringify({ version: 3, preset: 'blue_white', colors: { page: { bg: 'zzz' } } }),
    )
    const store = useThemeStore()

    expect(() => store.initLoginTheme()).not.toThrow()
    // 非法色落回字段级默认：preset 感知 fallback 取该预设（blue_white）同字段的值
    expect(store.theme.colors.page.bg).toBe(PRESETS.blue_white.colors.page.bg)
  })

  // ---- resetTheme（登出）----

  it('有快照时 resetTheme 回退快照主题（登录页显示上次主题）', () => {
    localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(makeTheme()))
    const store = useThemeStore()

    store.resetTheme()

    expect(store.theme.preset).toBe('blue_white')
    expect(store.committedTheme.preset).toBe('blue_white')
  })

  it('无快照时 resetTheme 回退 DEFAULT', () => {
    const store = useThemeStore()
    store.applyLocalTheme(makeTheme())

    store.resetTheme()

    expect(store.theme.preset).toBe(DEFAULT_THEME.preset)
  })

  // ---- loadThemeFromBackend 失败回退 ----

  it('GET 失败时有快照则回退快照（视觉连续）', async () => {
    localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(makeTheme()))
    mocks.getPreferences.mockRejectedValueOnce(new Error('network'))
    const store = useThemeStore()

    await store.loadThemeFromBackend()

    expect(store.theme.preset).toBe('blue_white')
    expect(store.committedTheme.preset).toBe('blue_white')
  })

  it('GET 失败且无快照时回退 DEFAULT', async () => {
    mocks.getPreferences.mockRejectedValueOnce(new Error('network'))
    const store = useThemeStore()

    await store.loadThemeFromBackend()

    expect(store.theme.preset).toBe(DEFAULT_THEME.preset)
  })

  // ---- 新用户默认主题守护（经典蓝 blue_white）----

  it('GET 返回 theme=null（新用户，后端 preferences=NULL 纯透传）→ 回退 DEFAULT 即经典蓝', async () => {
    mocks.getPreferences.mockResolvedValueOnce({ theme: null })
    const store = useThemeStore()

    await store.loadThemeFromBackend()

    expect(store.theme.preset).toBe('blue_white')
    expect(store.committedTheme.preset).toBe('blue_white')
  })

  it('DEFAULT_THEME 与 blue_white 预设不漂移（单一真相源守护）', () => {
    expect(DEFAULT_THEME.preset).toBe('blue_white')
    expect(DEFAULT_THEME.colors).toEqual(PRESETS.blue_white.colors)
  })

  // ---- 存储异常 ----

  it('快照写失败（隐私模式/quota）不向上抛、不影响主流程', async () => {
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('QuotaExceededError')
    })
    try {
      mocks.putPreferencesTheme.mockResolvedValueOnce(undefined)
      const store = useThemeStore()
      store.applyLocalTheme(makeTheme())

      await expect(store.commitTheme()).resolves.toBeUndefined()
      expect(store.hasUncommittedThemeChanges).toBe(false)
    } finally {
      spy.mockRestore()
    }
  })
})
