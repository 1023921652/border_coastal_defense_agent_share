// 主题状态机 store（自 core/stores/settings 拆出；settings store 只管运行时设置）
//
// 状态：theme（当前主题，后端权威）+ committedTheme（上次 PUT 成功快照，dirty/revert 基线）
// 后端 preferences 是权威源；唯一本地持久化是「登录页主题快照」——只服务 pre-login
// 的登录页渲染（同浏览器记住上次主题），写入时机 = 最后一次成功同步后端的主题。
import { defineStore } from 'pinia'
import { getPreferences, putPreferencesTheme } from '@/modules/settings/theme/api'
import {
  applyTheme,
  cloneTheme,
  DEFAULT_THEME,
  sanitizeTheme,
  type ThemeConfig,
} from '@/modules/settings/theme/schema'
import { useNotify } from '@/core/notify'
import { explainThemeApiError } from '@/modules/settings/theme/apiError'
import { useSettingsStore } from '@/core/stores/settings'

interface ThemeState {
  /** 当前主题（不持久化 localStorage；后端权威，未登录用 DEFAULT_THEME） */
  theme: ThemeConfig
  /** 已持久化到后端的主题快照（dirty 判断 + revert 用） */
  committedTheme: ThemeConfig
}

// setTheme 防抖 PUT 句柄：800ms 内只发最后一次请求
let _themePutTimer: ReturnType<typeof setTimeout> | null = null
const THEME_PUT_DEBOUNCE_MS = 800

// ---- 登录页主题快照（localStorage）----
// 同浏览器记住「上次登录时」的主题：登录页 pre-auth 无法调 GET preferences，
// 只能本地读快照渲染；PUT 失败不写，保证快照始终≈后端值（登录后 GET 权威覆盖）
const LOGIN_SNAPSHOT_KEY = 'v3_login_theme_snapshot'

function readLoginSnapshot(): ThemeConfig | null {
  try {
    const raw = localStorage.getItem(LOGIN_SNAPSHOT_KEY)
    if (!raw) return null
    // sanitizeTheme 接受 unknown：脏数据 / schema 版本漂移统一落回字段级默认值
    return sanitizeTheme(JSON.parse(raw))
  } catch {
    return null // 隐私模式读抛异常 / JSON.parse 失败
  }
}

function writeLoginSnapshot(theme: ThemeConfig): void {
  try {
    localStorage.setItem(LOGIN_SNAPSHOT_KEY, JSON.stringify(theme))
  } catch {
    // 隐私模式 / quota 满：快照是纯增强，失败不影响主流程
    if (import.meta.env.DEV) console.warn('[theme] login snapshot write failed (quota/private mode)')
  }
}

export const useThemeStore = defineStore('theme', {
  state: (): ThemeState => ({
    theme: cloneTheme(DEFAULT_THEME),
    committedTheme: cloneTheme(DEFAULT_THEME),
  }),
  getters: {
    // dirty 判断：当前 theme 与上次 PUT 成功的快照比较（JSON 比较稳定，schema 全是 string）
    hasUncommittedThemeChanges: (s) =>
      JSON.stringify(s.theme) !== JSON.stringify(s.committedTheme),
  },
  actions: {
    /**
     * embed 宿主品牌色注入（opts.primaryColor）。
     * 走 theme 体系而非直接覆写 CSS 变量：brand-dim/glow 等派生同步重算、
     * theme state 与 :root 保持一致（否则下次 applyTheme 会把宿主品牌色冲掉）。
     * 同步前移 committedTheme：宿主注入视为「会话级已确认」基线，不产生假 dirty
     *（否则主题面板关闭时 revertLocalTheme 会把品牌色撤回）。
     */
    setPrimaryColor(c: string) {
      // 非法色直接忽略（embed 宿主可能传入任意值）
      if (!/^#[0-9a-f]{6}$/i.test(c)) return
      this.theme = {
        ...this.theme,
        preset: 'custom',
        colors: {
          ...this.theme.colors,
          accent: { ...this.theme.colors.accent, brand: c },
        },
      }
      this.committedTheme = cloneTheme(this.theme)
      applyTheme(this.theme)
      writeLoginSnapshot(this.theme)
      // primaryColor 持久化载体在 settings store（v3_settings JSON）
      useSettingsStore().setPrimaryColor(c)
    },
    // 登录成功后从后端拉用户偏好主题；失败静默 fallback 登录页快照 → DEFAULT_THEME
    async loadThemeFromBackend() {
      try {
        const prefs = await getPreferences()
        const sanitized = prefs?.theme ? sanitizeTheme(prefs.theme) : cloneTheme(DEFAULT_THEME)
        this.theme = sanitized
        this.committedTheme = cloneTheme(sanitized)
        applyTheme(sanitized)
        writeLoginSnapshot(sanitized)
      } catch {
        // GET preferences 不应阻塞登录；失败优先回退登录页快照（视觉连续，
        // 快照≈上次成功同步后端的值），无快照再用默认主题
        const fb = readLoginSnapshot() ?? cloneTheme(DEFAULT_THEME)
        this.theme = fb
        this.committedTheme = cloneTheme(fb)
        applyTheme(fb)
      }
    },

    // 登录页主题快照应用（bootstrap 装配期同步调用，须早于未登录首帧
    // ——AutoLoginGate——tryAutoLogin 是异步的等不到它）。命中则三同步
    // （state/committed/:root），未命中 no-op（tokens.scss 静态深色默认兜底）
    initLoginTheme() {
      const snap = readLoginSnapshot()
      if (!snap) return
      this.theme = snap
      this.committedTheme = cloneTheme(snap)
      applyTheme(snap)
    },
    // 仅本地预览：写 :root CSS vars，不 PUT（用户在 ThemePanel 试色时调用）
    applyLocalTheme(theme: ThemeConfig) {
      this.theme = theme
      applyTheme(theme)
    },
    // 手动提交：立即 PUT 当前 this.theme 到后端（用户主动点「应用主题」触发）
    // 成功 → 更新 committedTheme（dirty 清零）；失败 → toast 具体原因 + 保留本地改动可重试
    async commitTheme() {
      try {
        await putPreferencesTheme(this.theme)
        this.committedTheme = cloneTheme(this.theme)
        writeLoginSnapshot(this.theme)
      } catch (e) {
        if (import.meta.env.DEV) console.error('[commitTheme] PUT theme failed:', e)
        const detail = explainThemeApiError(e)
        useNotify().error(`主题保存失败：${detail.message}`, { category: 'system', code: `theme.save.${detail.code}` })
      }
    },
    // 丢弃本地未提交改动：恢复到 committedTheme
    revertLocalTheme() {
      this.theme = cloneTheme(this.committedTheme)
      applyTheme(this.theme)
    },
    // 立即重置为默认 + 立即持久化（「重置为默认」按钮触发，不等应用按钮）
    // 本地已即时生效；PUT 失败回退 committed 基线到重置前快照——本地视觉保留
    // 默认主题，但 dirty=true 诚实反映「未落库」（切走面板时 revert 会还原，
    // 用户可从 toast 感知失败并在下次点「应用」真正保存）
    async resetToDefaultAndPersist() {
      const def = cloneTheme(DEFAULT_THEME)
      const prevCommitted = this.committedTheme
      this.theme = def
      this.committedTheme = cloneTheme(def)
      applyTheme(def)
      try {
        await putPreferencesTheme(def)
        writeLoginSnapshot(def)
      } catch (e) {
        if (import.meta.env.DEV) console.error('[resetToDefaultAndPersist] PUT theme failed:', e)
        this.committedTheme = prevCommitted
        const detail = explainThemeApiError(e)
        useNotify().error(`重置失败：${detail.message}`, { category: 'system', code: `theme.reset.${detail.code}` })
      }
    },
    // 用户改主题：本地立即生效 + 防抖 800ms PUT 后端；失败 toast 具体原因，不回滚
    setTheme(theme: ThemeConfig) {
      this.theme = theme
      applyTheme(theme)
      // 防抖：拖滑块过程只发最后一次 PUT
      if (_themePutTimer) clearTimeout(_themePutTimer)
      _themePutTimer = setTimeout(async () => {
        _themePutTimer = null
        try {
          await putPreferencesTheme(theme)
          writeLoginSnapshot(theme)
        } catch (e) {
          // 同步失败不回滚本地（用户已看到效果）；toast 提示本次会话有效
          if (import.meta.env.DEV) console.error('[setTheme] debounced PUT theme failed:', e)
          const detail = explainThemeApiError(e)
          useNotify().error(`主题同步失败（${detail.message}），仅本次会话有效`, {
            category: 'system',
            code: `theme.sync.${detail.code}`,
          })
        }
      }, THEME_PUT_DEBOUNCE_MS)
    },
    // 登出时恢复登录页快照主题（同浏览器下次登录页显示上次主题；无快照回默认。
    // 登录成功后 GET 后端主题权威覆盖，快照不影响跨浏览器一致性）
    resetTheme() {
      if (_themePutTimer) {
        clearTimeout(_themePutTimer)
        _themePutTimer = null
      }
      const snap = readLoginSnapshot() ?? cloneTheme(DEFAULT_THEME)
      this.theme = snap
      this.committedTheme = cloneTheme(snap)
      applyTheme(snap)
    },
  },
})
