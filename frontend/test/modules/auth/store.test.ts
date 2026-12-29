// auth store 测试：固定账号自动登录（登录页已删的演示形态）
//
// 覆盖：
// - autoLogin：凭据未配置直接落错误态（不触 api）
// - autoLogin：两步成功（step1 → 第一家企业 → step2，isAuthed + 密码不留内存）
// - autoLogin：step1 401 invalid_credentials / 429 限流 / 空企业列表的文案分支
// - tryAutoLogin：无 refresh → autoLogin；refresh 失效 → autoLogin；已认证（embed
//   token 注入）→ 不动
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ApiError } from '@/core/errors/apiError'
import type { TokenOut } from '@/modules/auth/types'

// config 是模块单例——mock 掉，用例内改 hoisted 可变对象控制凭据
// （getter 每次访问求值，快照式工厂对象改不动）
const cfg = vi.hoisted(() => ({ autoLoginUsername: 'admin', autoLoginPassword: 'admin123' }))
vi.mock('@/core/config', () => ({
  config: {
    get autoLoginUsername() {
      return cfg.autoLoginUsername
    },
    get autoLoginPassword() {
      return cfg.autoLoginPassword
    },
  },
}))

const api = vi.hoisted(() => ({
  login: vi.fn(),
  loginEnterprise: vi.fn(),
  refresh: vi.fn(),
  getMe: vi.fn(),
}))
vi.mock('@/modules/auth/api', () => api)

import { useAuthStore } from '@/modules/auth/store'

function tokenOut(): TokenOut {
  const payload = { sub: '1', tenant_id: 7 }
  return {
    access_token: `h.${btoa(JSON.stringify(payload))}.s`,
    refresh_token: 'rt-1',
    token_type: 'Bearer',
    expires_in: 1800,
    roles: [],
    scopes: [],
  }
}

function step1Resp(enterprises: Array<{ id: number; name: string }>) {
  return {
    user_id: 1,
    username: 'admin',
    enterprises: enterprises.map((e) => ({ ...e, slug: 'th', role: 'owner' })),
  }
}

beforeEach(() => {
  localStorage.clear()
  cfg.autoLoginUsername = 'admin'
  cfg.autoLoginPassword = 'admin123'
  api.login.mockReset()
  api.loginEnterprise.mockReset()
  api.refresh.mockReset()
  api.getMe.mockReset()
  setActivePinia(createPinia())
})

describe('autoLogin（固定账号自动登录）', () => {
  it('凭据未配置：不触 api，直接落错误态', async () => {
    cfg.autoLoginUsername = ''
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(api.login).not.toHaveBeenCalled()
    expect(auth.autoLoginError).toContain('未配置自动登录凭据')
    expect(auth.autoLoginPending).toBe(false)
    expect(auth.isAuthed).toBe(false)
  })

  it('两步成功：step1 → 第一家企业 → step2，isAuthed 且密码不留内存', async () => {
    api.login.mockResolvedValue(step1Resp([{ id: 7, name: '天和防务' }]))
    api.loginEnterprise.mockResolvedValue(tokenOut())
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(api.login).toHaveBeenCalledWith({ identifier: 'admin', password: 'admin123' })
    expect(api.loginEnterprise).toHaveBeenCalledWith(
      expect.objectContaining({ enterprise_id: 7, identifier: 'admin', password: 'admin123' }),
    )
    expect(auth.isAuthed).toBe(true)
    expect(auth.enterprise?.name).toBe('天和防务')
    expect(auth.pendingPassword).toBe('')
    expect(auth.autoLoginPending).toBe(false)
    expect(auth.autoLoginError).toBeNull()
  })

  it('step1 凭据错误（401 invalid_credentials）：文案指向 .env 检查', async () => {
    api.login.mockRejectedValue(new ApiError('用户名或密码错误', 401, 'invalid_credentials'))
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(auth.autoLoginError).toContain('VITE_AUTO_LOGIN_USERNAME')
    expect(auth.isAuthed).toBe(false)
    expect(auth.autoLoginPending).toBe(false)
  })

  it('step1 限流（429）：文案提示稍后重试', async () => {
    api.login.mockRejectedValue(new ApiError('Rate limit exceeded', 429))
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(auth.autoLoginError).toContain('限流')
  })

  it('企业列表为空：no_enterprise 文案', async () => {
    api.login.mockResolvedValue(step1Resp([]))
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(auth.autoLoginError).toContain('未加入任何企业')
    expect(api.loginEnterprise).not.toHaveBeenCalled()
  })

  it('step2 失败（企业被冻结等）：透出友好中文文案', async () => {
    api.login.mockResolvedValue(step1Resp([{ id: 7, name: '天和防务' }]))
    api.loginEnterprise.mockRejectedValue(new ApiError('企业已被冻结', 403, 'enterprise_frozen'))
    const auth = useAuthStore()
    await auth.autoLogin()
    expect(auth.autoLoginError).toContain('企业已被冻结')
    expect(auth.autoLoginPending).toBe(false)
  })
})

describe('tryAutoLogin（启动续期 + 自动登录接线）', () => {
  it('无 refresh token：直接 autoLogin', async () => {
    api.login.mockResolvedValue(step1Resp([{ id: 7, name: '天和防务' }]))
    api.loginEnterprise.mockResolvedValue(tokenOut())
    const auth = useAuthStore()
    await auth.tryAutoLogin()
    expect(api.refresh).not.toHaveBeenCalled()
    expect(api.login).toHaveBeenCalled()
    expect(auth.isAuthed).toBe(true)
  })

  it('refresh 失效（stale token）：清态后 autoLogin 重登', async () => {
    localStorage.setItem('v3_refresh_token', 'stale')
    api.refresh.mockRejectedValue(new ApiError('invalid_token', 401, 'invalid_token'))
    api.login.mockResolvedValue(step1Resp([{ id: 7, name: '天和防务' }]))
    api.loginEnterprise.mockResolvedValue(tokenOut())
    const auth = useAuthStore() // state 初始化读 localStorage 拿到 stale
    await auth.tryAutoLogin()
    expect(api.refresh).toHaveBeenCalledWith({ refresh_token: 'stale' })
    expect(api.login).toHaveBeenCalled()
    expect(auth.isAuthed).toBe(true)
  })

  it('已认证（embed token 注入语义）：直接返回，不 refresh 不 autoLogin', async () => {
    const auth = useAuthStore()
    auth.applyTokens(tokenOut(), undefined)
    await auth.tryAutoLogin()
    expect(api.refresh).not.toHaveBeenCalled()
    expect(api.login).not.toHaveBeenCalled()
    expect(auth.isAuthed).toBe(true)
  })
})
