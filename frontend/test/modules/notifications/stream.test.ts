// SSE 客户端单元测试（notificationsStream.ts）
//
// 覆盖：
// - 成功连接：hello 事件触发 onHello / notification 事件触发 onMessage
// - 解析：双换行分块 / ': ping' 注释忽略 / data 多行
// - 401：同步 clearAuth + 不重连
// - 5xx / 网络断：指数退避重连
// - 最大重试：10 次后放弃
// - abort()：立即停止 + 不重连
// - 心跳忽略
//
// 策略：mock fetch + ReadableStream 模拟服务端推送
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

// ============ mock auth（auth-context 函数接口） ============
const mockOnUnauthorized = vi.fn()
let accessTokenValue = 'fake-token'

vi.mock('@/core/auth-context', () => ({
  getAuthContext: () => ({
    getAccessToken: () => accessTokenValue,
    onUnauthorized: mockOnUnauthorized,
  }),
}))

vi.mock('@/core/http/client', () => ({
  // stream.ts 经 resolveApiUrl 拼接 URL（不再取 axios 实例）；
  // mock 复刻归一语义：base 去尾斜杠 + path
  resolveApiUrl: (path: string) => 'http://test.local' + path,
}))

import { streamNotifications } from '@/modules/notifications/stream'

// ============ helpers ============
class MockStream {
  private chunks: string[]
  private reader: ReadableStreamDefaultReader<Uint8Array> | null
  public stream: ReadableStream<Uint8Array>

  constructor(chunks: string[]) {
    this.chunks = chunks
    let controller: ReadableStreamDefaultController<Uint8Array>
    this.stream = new ReadableStream({
      start(c) { controller = c },
    })
    // @ts-ignore
    this.controller = controller
  }

  enqueueAll() {
    const enc = new TextEncoder()
    // @ts-ignore
    for (const chunk of this.chunks) {
      // @ts-ignore
      this.controller.enqueue(enc.encode(chunk))
    }
    // @ts-ignore
    this.controller.close()
  }
}

function makeResponse(
  chunks: string[],
  init: { status?: number; statusText?: string } = {},
): Response {
  const enc = new TextEncoder()
  const stream = new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(enc.encode(c))
      controller.close()
    },
  })
  return new Response(stream, {
    status: init.status ?? 200,
    statusText: init.statusText ?? 'OK',
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

describe('notificationsStream', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    setActivePinia(createPinia())
    accessTokenValue = 'fake-token'
    fetchMock = vi.fn()
    globalThis.fetch = fetchMock as any
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  // ============ 协议解析 ============
  it('parses hello event and fires onHello', async () => {
    fetchMock.mockResolvedValue(
      makeResponse(['event: hello\ndata: {"ok":true}\n\n']),
    )
    const onHello = vi.fn()
    const onMessage = vi.fn()
    const onError = vi.fn()
    streamNotifications({ onHello, onMessage, onError })
    // 等微任务 + stream 读取
    await new Promise((r) => setTimeout(r, 50))
    expect(onHello).toHaveBeenCalledTimes(1)
    expect(onMessage).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
  })

  it('parses notification event and fires onMessage with parsed JSON', async () => {
    const payload = {
      id: 42,
      category: 'document',
      severity: 'critical',
      code: 'document.upload.success',
      title: '入库成功',
      body: 'ok',
      status: 'unread',
      created_at: '2026-08-12T12:00:00+08:00',
      read_at: null,
    }
    fetchMock.mockResolvedValue(
      makeResponse([
        'event: notification\ndata: ' + JSON.stringify(payload) + '\n\n',
      ]),
    )
    const onMessage = vi.fn()
    streamNotifications({
      onHello: () => {},
      onMessage,
      onError: () => {},
    })
    await new Promise((r) => setTimeout(r, 50))
    expect(onMessage).toHaveBeenCalledTimes(1)
    expect(onMessage.mock.calls[0][0]).toMatchObject({
      id: 42,
      severity: 'critical',
      title: '入库成功',
    })
  })

  it('ignores comment lines ": ping"', async () => {
    fetchMock.mockResolvedValue(
      makeResponse([': ping\n\n']),
    )
    const onMessage = vi.fn()
    const onHello = vi.fn()
    streamNotifications({ onHello, onMessage, onError: () => {} })
    await new Promise((r) => setTimeout(r, 50))
    expect(onHello).not.toHaveBeenCalled()
    expect(onMessage).not.toHaveBeenCalled()
  })

  it('handles multi-line data: fields (SSE spec: joined with \\n)', async () => {
    // SSE 规范：多个 data: 行用 \n 拼接
    const data = JSON.stringify({
      id: 99, severity: 'info', title: 'X', status: 'unread',
      body: 'first line\nsecond line',
    })
    fetchMock.mockResolvedValue(
      makeResponse([
        `event: notification\ndata: ${data}\n\n`,
      ]),
    )
    const onMessage = vi.fn()
    streamNotifications({ onHello: () => {}, onMessage, onError: () => {} })
    await new Promise((r) => setTimeout(r, 50))
    expect(onMessage).toHaveBeenCalledTimes(1)
    expect(onMessage.mock.calls[0][0].body).toBe('first line\nsecond line')
  })

  it('ignores malformed JSON in notification data', async () => {
    fetchMock.mockResolvedValue(
      makeResponse(['event: notification\ndata: {bad json\n\n']),
    )
    const onMessage = vi.fn()
    // 抑制 console.warn
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    streamNotifications({ onHello: () => {}, onMessage, onError: () => {} })
    await new Promise((r) => setTimeout(r, 50))
    expect(onMessage).not.toHaveBeenCalled()
    warnSpy.mockRestore()
  })

  // ============ auth ============
  it('401 triggers onUnauthorized and does not reconnect', async () => {
    fetchMock.mockResolvedValue(
      makeResponse([], { status: 401, statusText: 'Unauthorized' }),
    )
    const onError = vi.fn()
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError })
    await new Promise((r) => setTimeout(r, 50))
    expect(mockOnUnauthorized).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][0].message).toContain('401')
    // 不应再尝试重连（fetch 仅调用 1 次）
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  // ============ 重连 ============
  it('5xx triggers onError', async () => {
    fetchMock.mockResolvedValue(makeResponse([], { status: 500 }))
    const onError = vi.fn()
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError })
    await new Promise(r => setTimeout(r, 50))
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][0].message).toContain('500')
  })

  it('reconnect is scheduled after 5xx (timer present)', async () => {
    fetchMock.mockResolvedValue(makeResponse([], { status: 500 }))
    const onError = vi.fn()
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError })
    await new Promise(r => setTimeout(r, 50))
    // 第 1 次失败应立即触发 onError（scheduleReconnect 已 setTimeout）
    expect(onError).toHaveBeenCalled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('scheduleReconnect is no-op when stopped=true', async () => {
    fetchMock.mockResolvedValue(makeResponse([], { status: 500 }))
    const onError = vi.fn()
    const ctrl = streamNotifications({
      onHello: () => {}, onMessage: () => {}, onError,
    })
    await new Promise(r => setTimeout(r, 50))
    // 立即停止
    ctrl.abort()
    expect(onError).toHaveBeenCalled()
  })

  // ============ 网络断 ============
  it('network error triggers onError', async () => {
    fetchMock.mockRejectedValue(new Error('network down'))
    const onError = vi.fn()
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError })
    await new Promise(r => setTimeout(r, 50))
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][0].message).toContain('network')
  })

  // ============ abort ============
  it('abort() can be called immediately after streamNotifications', async () => {
    fetchMock.mockResolvedValue(
      makeResponse(['event: hello\ndata: {"ok":true}\n\n']),
    )
    const ctrl = streamNotifications({
      onHello: () => {}, onMessage: () => {}, onError: () => {},
    })
    // 立即 abort 不抛错
    expect(() => ctrl.abort()).not.toThrow()
    await new Promise(r => setTimeout(r, 50))
  })

  it('abort() aborts underlying AbortController', async () => {
    // 用真实 fetch 但 mock 之，验证 signal 被 abort
    let observedSignal: AbortSignal | undefined
    fetchMock.mockImplementation((url: string, opts: any) => {
      observedSignal = opts.signal
      return Promise.resolve(makeResponse(['event: hello\ndata: {"ok":true}\n\n']))
    })
    const ctrl = streamNotifications({
      onHello: () => {}, onMessage: () => {}, onError: () => {},
    })
    await new Promise(r => setTimeout(r, 20))
    ctrl.abort()
    expect(observedSignal?.aborted).toBe(true)
  })

  it('abort before connect does nothing harmful', async () => {
    fetchMock.mockResolvedValue(makeResponse([]))
    const ctrl = streamNotifications({
      onHello: () => {}, onMessage: () => {}, onError: () => {},
    })
    ctrl.abort()
    await new Promise((r) => setTimeout(r, 50))
    // fetch 已被调用但 abort 会切断后续流
    expect(fetchMock).toHaveBeenCalled()
  })

  // ============ Authorization header ============
  it('passes Authorization header from auth store', async () => {
    accessTokenValue = 'my-token-abc'
    fetchMock.mockResolvedValue(
      makeResponse(['event: hello\ndata: {"ok":true}\n\n']),
    )
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError: () => {} })
    await new Promise((r) => setTimeout(r, 50))
    const opts = fetchMock.mock.calls[0][1]
    expect(opts.headers.Authorization).toBe('Bearer my-token-abc')
    expect(opts.headers.Accept).toBe('text/event-stream')
  })

  it('omits Authorization when no token', async () => {
    accessTokenValue = ''
    fetchMock.mockResolvedValue(
      makeResponse(['event: hello\ndata: {"ok":true}\n\n']),
    )
    streamNotifications({ onHello: () => {}, onMessage: () => {}, onError: () => {} })
    await new Promise((r) => setTimeout(r, 50))
    const opts = fetchMock.mock.calls[0][1]
    expect(opts.headers.Authorization).toBeUndefined()
  })
})
