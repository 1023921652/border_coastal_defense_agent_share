// friendlyMessage 中文映射守护测试（需求十六：登录失败文案中文化）
//
// 根因回归：codeMap 曾写死键 bad_credentials，而后端 AuthError code 是
// invalid_credentials（app/auth/service.py），映射永不命中 → 英文 message 透传。
import { describe, it, expect } from 'vitest'
import { ApiError, fromAxiosError, friendlyMessage } from '@/core/errors/apiError'

describe('fromAxiosError：FastAPI detail dict 路径', () => {
  it('携带后端 code（映射命中前提）', () => {
    const err = fromAxiosError({
      response: {
        status: 401,
        data: { detail: { code: 'invalid_credentials', message: 'invalid username or password' } },
      },
    })
    expect(err).toBeInstanceOf(ApiError)
    expect(err.code).toBe('invalid_credentials')
    expect(err.status).toBe(401)
  })
})

describe('friendlyMessage：后端 code → 中文', () => {
  it('invalid_credentials（本 bug 回归，原 bad_credentials 死键透传英文）', () => {
    const err = new ApiError('invalid username or password', 401, 'invalid_credentials')
    expect(friendlyMessage(err)).toBe('用户名或密码错误')
  })

  it('登录链路其余码全覆盖（login / loginEnterprise 可透出）', () => {
    expect(friendlyMessage(new ApiError('user is disabled', 403, 'user_disabled'))).toBe(
      '账号已禁用，请联系管理员',
    )
    expect(friendlyMessage(new ApiError('email verification required', 403, 'email_not_verified'))).toBe(
      '邮箱未验证，请先完成验证',
    )
    expect(friendlyMessage(new ApiError('enterprise not found', 404, 'enterprise_not_found'))).toBe(
      '企业不存在',
    )
    expect(friendlyMessage(new ApiError('enterprise is frozen', 403, 'enterprise_frozen'))).toBe(
      '企业已被冻结，请联系管理员',
    )
    expect(friendlyMessage(new ApiError('user is not a member of this enterprise', 403, 'not_member'))).toBe(
      '你不是该企业的成员',
    )
  })

  it('未映射码兜底透传原 message（新码不因字典滞后丢信息）', () => {
    const err = new ApiError('invitation has expired', 410, 'invitation_expired')
    expect(friendlyMessage(err)).toBe('invitation has expired')
  })

  it('5xx 未映射兜底中文', () => {
    const err = new ApiError('internal error', 500, 'internal_error')
    expect(friendlyMessage(err)).toBe('服务异常，请稍后重试')
  })
})
