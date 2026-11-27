// 统一配置入口（镜像 backend/app/core/config.py 的 pydantic-settings 模式）
//
// 职责边界：
// - 编译期配置（.env 的 VITE_* 变量）→ 本文件 config 单例，进程内只读
// - 运行期可变状态（embed opts / localStorage / 面板开关）→ core/stores/settings，初始值吃 config.*
//
// 解析策略（对应 pydantic 启动期校验）：
// - DEV：非法值直接 throw（启动即失败，尽早暴露配置错误）
// - PROD / TEST：console.warn + 回退默认值（不让配置错误打死线上产物）

export interface AppConfig {
  /** 后端 API 基地址；'' = 同源（SPA 走 vite proxy） */
  readonly apiUrl: string
  readonly debugMode: boolean
  /** 聊天历史持久化开关初始值（core/stores/settings 消费） */
  readonly chatHistoryEnabled: boolean
  /** 聊天历史保留天数初始值，[0,365] */
  readonly chatHistoryRetentionDays: number
  /** 图片上传大小上限 MB */
  readonly uploadMaxImageMb: number
  /** 文档上传大小上限 MB */
  readonly uploadMaxDocMb: number
  /** SSE 流式超时毫秒数 */
  readonly sseTimeoutMs: number
  /** 自动登录账号（登录页已删的演示形态）：空 = 功能关闭（SPA 停自动登录错误态，embed 无 token 时面板空转）。VITE_ 前缀会打进 bundle，仅限演示环境使用 */
  readonly autoLoginUsername: string
  readonly autoLoginPassword: string
}

const env = import.meta.env as ImportMetaEnv
const isDev = import.meta.env.DEV

/** 配置解析失败时的统一出口：DEV 炸启动，PROD/TEST 降级 warn */
function invalid(key: string, value: string | undefined, reason: string): void {
  const msg = `[config] 环境变量 ${key}=${JSON.stringify(value)} 非法：${reason}，回退默认值`
  if (isDev) throw new Error(msg)
  console.warn(msg)
}

function parseString(key: string, fallback: string): string {
  const raw = env[key]
  if (raw === undefined || raw === '') return fallback
  return raw
}

function parseBool(key: string, fallback: boolean): boolean {
  const raw = env[key]
  if (raw === undefined || raw === '') return fallback
  const v = raw.trim().toLowerCase()
  if (v === 'true' || v === '1') return true
  if (v === 'false' || v === '0') return false
  invalid(key, raw, '应为 true/false')
  return fallback
}

function parseIntRange(key: string, fallback: number, min: number, max: number): number {
  const raw = env[key]
  if (raw === undefined || raw === '') return fallback
  const n = Number(raw.trim())
  if (!Number.isFinite(n) || !Number.isInteger(n)) {
    invalid(key, raw, `应为 [${min},${max}] 内整数`)
    return fallback
  }
  if (n < min || n > max) {
    invalid(key, raw, `超出范围 [${min},${max}]`)
    return fallback
  }
  return n
}

function loadConfig(): AppConfig {
  return {
    apiUrl: parseString('VITE_API_URL', ''),
    debugMode: parseBool('VITE_DEBUG_MODE', false),
    chatHistoryEnabled: parseBool('VITE_CHAT_HISTORY_ENABLED', true),
    chatHistoryRetentionDays: parseIntRange('VITE_CHAT_HISTORY_RETENTION_DAYS', 7, 0, 365),
    uploadMaxImageMb: parseIntRange('VITE_UPLOAD_MAX_IMAGE_MB', 10, 1, 100),
    uploadMaxDocMb: parseIntRange('VITE_UPLOAD_MAX_DOC_MB', 50, 1, 500),
    sseTimeoutMs: parseIntRange('VITE_SSE_TIMEOUT_MS', 60_000, 1_000, 600_000),
    autoLoginUsername: parseString('VITE_AUTO_LOGIN_USERNAME', ''),
    autoLoginPassword: parseString('VITE_AUTO_LOGIN_PASSWORD', ''),
  }
}

/** 模块加载时解析一次（单例语义，对应后端 settings 实例） */
export const config: Readonly<AppConfig> = loadConfig()

// 自动登录凭据缺失是「功能关闭」而非非法值（不 throw）；但登录页已删，
// SPA 缺凭据将停在自动登录错误态——DEV/PROD 提示一次（TEST 静默防测试噪音）
if (!import.meta.env.TEST && !config.autoLoginUsername && !config.autoLoginPassword) {
  console.warn(
    '[config] 未配置 VITE_AUTO_LOGIN_USERNAME / VITE_AUTO_LOGIN_PASSWORD 自动登录凭据：' +
      'SPA 启动将停留在自动登录错误态（embed 未注入 token 时面板空转）',
  )
}
