// 统一配置入口：.env → 只读 config 单件（镜像 frontend core/config.ts 范式）
// DEV 非法值 warn + 回退默认（宿主页是演示项目，启动不 throw）；
// 宿主自有 localStorage key 一律 bcd_ 前缀（避开 SDK 的 v3_* 家族与 v3_chat_* purge 遍历）

const env = import.meta.env

function str(key: string, fallback: string): string {
  const v = env[key]
  if (typeof v !== 'string' || v.trim() === '') return fallback
  return v.trim()
}

function int(key: string, fallback: number, min: number, max: number): number {
  const raw = env[key]
  const n = typeof raw === 'string' ? Number.parseInt(raw, 10) : Number.NaN
  if (Number.isNaN(n)) return fallback
  if (n < min || n > max) {
    console.warn(`[config] ${key}=${n} 超出 [${min},${max}]，回退默认 ${fallback}`)
    return fallback
  }
  return n
}

export interface AppConfig {
  /** 静默认证账号（演示级约定；生产应由平台认证体系签发） */
  readonly authIdentifier: string
  readonly authPassword: string
  /** 企业匹配名；登录 step1 列表按名匹配，失配回退第一家企业 */
  readonly authEnterprise: string
  /** 登录 device_info（后端审计可见） */
  readonly authDeviceInfo: string
  /** access 提前刷新余量（秒） */
  readonly refreshMarginSec: number
  /** SDK ready 等待超时（毫秒） */
  readonly sdkReadyTimeoutMs: number
}

export const config: Readonly<AppConfig> = Object.freeze({
  authIdentifier: str('VITE_AUTH_IDENTIFIER', 'admin'),
  authPassword: str('VITE_AUTH_PASSWORD', ''),
  authEnterprise: str('VITE_AUTH_ENTERPRISE', ''),
  authDeviceInfo: str('VITE_AUTH_DEVICE_INFO', 'BCD-Web-Console'),
  refreshMarginSec: int('VITE_REFRESH_MARGIN_SEC', 120, 15, 3600),
  sdkReadyTimeoutMs: int('VITE_SDK_READY_TIMEOUT_MS', 15000, 3000, 120000),
})
