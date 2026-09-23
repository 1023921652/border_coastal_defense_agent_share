// 用户偏好 API：GET/PUT /v1/auth/me/preferences[/theme]
// - 与后端 app.api.v1.auth.py 端点对应
// - theme schema 在本模块 schema.ts 定义；此处仅做传输，校验由后端 Pydantic 完成
import { getClient } from '@/core/http/client'
import type { ThemeConfig } from './schema'

/** GET 响应：theme=null 表示用户未配置（前端 fallback DEFAULT_THEME） */
export interface PreferencesOut {
  theme: ThemeConfig | null
}

/** 拉取当前用户偏好。网络/解析失败时返 null（让上层用默认主题）。 */
export async function getPreferences(): Promise<PreferencesOut | null> {
  const client = getClient()
  try {
    const resp = await client.get<PreferencesOut>('/v1/auth/me/preferences')
    return resp.data
  } catch {
    return null
  }
}

/**
 * 覆盖式写入 theme 子键。
 * 调用方应保证 theme 已通过 sanitizeTheme 校验。
 */
export async function putPreferencesTheme(theme: ThemeConfig): Promise<ThemeConfig> {
  const client = getClient()
  const resp = await client.put<PreferencesOut>('/v1/auth/me/preferences/theme', theme)
  // 后端返回完整 PreferencesOut；theme 即我们刚 PUT 的内容
  return resp.data.theme ?? theme
}
