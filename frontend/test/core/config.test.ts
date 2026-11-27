// config 单例测试：.env → AppConfig 解析（合法值 / DEV throw / PROD warn+fallback）
//
// config 是模块加载时解析的单例，测试用 vi.resetModules + 动态 import 重新解析。
// vitest 运行时 import.meta.env.DEV = true（对应 dev 模式语义）→ 非法值直接 throw；
// PROD 降级分支用 vi.stubEnv('DEV', false) 覆盖后重载验证。
import { describe, it, expect, vi, afterEach } from 'vitest'

async function loadConfigFresh() {
  vi.resetModules()
  return (await import('@/core/config')).config
}

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('config 单例解析', () => {
  it('默认值：未设置任何变量时全部回落', async () => {
    const config = await loadConfigFresh()
    expect(config.apiUrl).toBe('')
    expect(config.debugMode).toBe(false)
    expect(config.chatHistoryEnabled).toBe(true)
    expect(config.chatHistoryRetentionDays).toBe(7)
    expect(config.uploadMaxImageMb).toBe(10)
    expect(config.uploadMaxDocMb).toBe(50)
    expect(config.sseTimeoutMs).toBe(60_000)
  })

  it('合法值：各变量正确读入（含大小写/空白容错）', async () => {
    vi.stubEnv('VITE_API_URL', 'https://api.example.com')
    vi.stubEnv('VITE_DEBUG_MODE', ' TRUE ')
    vi.stubEnv('VITE_CHAT_HISTORY_ENABLED', '0')
    vi.stubEnv('VITE_CHAT_HISTORY_RETENTION_DAYS', '30')
    vi.stubEnv('VITE_UPLOAD_MAX_IMAGE_MB', '20')
    vi.stubEnv('VITE_UPLOAD_MAX_DOC_MB', '100')
    vi.stubEnv('VITE_SSE_TIMEOUT_MS', '120000')
    const config = await loadConfigFresh()
    expect(config.apiUrl).toBe('https://api.example.com')
    expect(config.debugMode).toBe(true)
    expect(config.chatHistoryEnabled).toBe(false)
    expect(config.chatHistoryRetentionDays).toBe(30)
    expect(config.uploadMaxImageMb).toBe(20)
    expect(config.uploadMaxDocMb).toBe(100)
    expect(config.sseTimeoutMs).toBe(120_000)
  })

  it('DEV 环境：非法布尔/整数直接 throw（启动即失败，对应 pydantic 启动期校验）', async () => {
    vi.stubEnv('VITE_DEBUG_MODE', 'yes')
    await expect(loadConfigFresh()).rejects.toThrow('VITE_DEBUG_MODE')
    vi.unstubAllEnvs()

    vi.stubEnv('VITE_CHAT_HISTORY_RETENTION_DAYS', 'abc')
    await expect(loadConfigFresh()).rejects.toThrow('VITE_CHAT_HISTORY_RETENTION_DAYS')
    vi.unstubAllEnvs()

    vi.stubEnv('VITE_UPLOAD_MAX_IMAGE_MB', '999') // 越界 [1,100]
    await expect(loadConfigFresh()).rejects.toThrow('VITE_UPLOAD_MAX_IMAGE_MB')
  })

  it('PROD 环境（DEV=false）：非法值 warn + 回退默认值，不抛错', async () => {
    vi.stubEnv('DEV', false)
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubEnv('VITE_DEBUG_MODE', 'yes')
    vi.stubEnv('VITE_CHAT_HISTORY_RETENTION_DAYS', '999')
    vi.stubEnv('VITE_UPLOAD_MAX_IMAGE_MB', '0')
    const config = await loadConfigFresh()
    expect(config.debugMode).toBe(false)
    expect(config.chatHistoryRetentionDays).toBe(7)
    expect(config.uploadMaxImageMb).toBe(10)
    expect(warnSpy).toHaveBeenCalledTimes(3)
    warnSpy.mockRestore()
  })

  it('自动登录凭据：VITE_AUTO_LOGIN_USERNAME/PASSWORD 读入；缺省空串（功能关闭）', async () => {
    vi.stubEnv('VITE_AUTO_LOGIN_USERNAME', 'admin')
    vi.stubEnv('VITE_AUTO_LOGIN_PASSWORD', 'admin123')
    const config = await loadConfigFresh()
    expect(config.autoLoginUsername).toBe('admin')
    expect(config.autoLoginPassword).toBe('admin123')
    // 缺省分支须显式 stub 空串：vitest 会加载仓库 .env（含演示凭据），
    // unstub 后 import.meta.env 仍读到 admin，测不到真正「未设置」态
    vi.stubEnv('VITE_AUTO_LOGIN_USERNAME', '')
    vi.stubEnv('VITE_AUTO_LOGIN_PASSWORD', '')
    const def = await loadConfigFresh()
    expect(def.autoLoginUsername).toBe('')
    expect(def.autoLoginPassword).toBe('')
  })
})
