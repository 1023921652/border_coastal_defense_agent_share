// randomUuid 单测：secure context 走 crypto.randomUUID；非安全上下文
// （http 非 localhost，randomUUID undefined）走 getRandomValues 手拼 v4 兜底。
// 发送链曾因裸调 randomUUID 在 LAN-IP http 源下 TypeError 静默死亡。
import { describe, it, expect, afterEach } from 'vitest'
import { randomUuid } from '@/core/utils/uuid'

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

const realRandomUuid = crypto.randomUUID

afterEach(() => {
  Object.defineProperty(crypto, 'randomUUID', {
    value: realRandomUuid,
    writable: true,
    configurable: true,
  })
})

describe('randomUuid', () => {
  it('secure context：randomUUID 可用时直接走原生实现', () => {
    expect(UUID_V4.test(randomUuid())).toBe(true)
  })

  it('非安全上下文：randomUUID 不可用时兜底手拼 v4，不抛异常', () => {
    Object.defineProperty(crypto, 'randomUUID', {
      value: undefined,
      writable: true,
      configurable: true,
    })
    const id = randomUuid()
    expect(UUID_V4.test(id)).toBe(true)
  })

  it('兜底路径多次调用不重复', () => {
    Object.defineProperty(crypto, 'randomUUID', {
      value: undefined,
      writable: true,
      configurable: true,
    })
    const ids = new Set(Array.from({ length: 100 }, () => randomUuid()))
    expect(ids.size).toBe(100)
  })
})
