// 通知 SSE 流式客户端（GET /v1/notifications/stream）
// - fetch + ReadableStream + AbortController（与 core/http/sse.ts 同模式）
// - 指数退避重连：1s / 2s / 4s / 8s / 16s / 30s 上限，加 500ms 抖动防雪崩
// - 最大重试 10 次，超过放弃（用户可手动重连，未来加 notification 提示）
// - 401 经 auth-context.onUnauthorized 通知清 token + 切登录（与 axios 拦截器对齐）
// - 双换行分块解析；支持 'event: hello' / 'event: notification' / ': ping' 心跳
import { resolveApiUrl } from '@/core/http/client'
import { getAuthContext } from '@/core/auth-context'
import type { NotificationItem } from './types'

const MAX_RETRY = 10
const BASE_DELAY_MS = 1000
const MAX_DELAY_MS = 30000
const JITTER_MAX_MS = 500

export interface StreamHandlers {
  onHello: () => void
  onMessage: (n: NotificationItem) => void
  onError: (e: Error) => void
}

/**
 * 启动 SSE 长连接，返回外置 abort 句柄。
 * 调用方持有 abort，在登出 / unmount 时调用 .abort() 释放。
 *
 * 重连策略：网络断 / 5xx → 指数退避 + 抖动；401 → 立即停止（auth 处理）。
 */
export function streamNotifications(h: StreamHandlers): AbortController {
  let attempt = 0
  let stopped = false
  let timer: ReturnType<typeof setTimeout> | null = null
  let currentController: AbortController | null = null

  async function connect(): Promise<void> {
    if (stopped) return
    currentController = new AbortController()

    let resp: Response
    try {
      const token = getAuthContext().getAccessToken()
      resp = await fetch(resolveApiUrl('/v1/notifications/stream'), {
        method: 'GET',
        headers: {
          Accept: 'text/event-stream',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        signal: currentController.signal,
      })
    } catch (e) {
      if (stopped) return
      if (e instanceof DOMException && e.name === 'AbortError') return
      h.onError(e instanceof Error ? e : new Error('network error'))
      scheduleReconnect()
      return
    }

    if (resp.status === 401) {
      // 经 auth-context 通知清 token + 触发自动重登（真实实现见 app/bootstrap::installAuthContext）
      getAuthContext().onUnauthorized('登录已失效，请重新登录')
      h.onError(new Error('SSE 401'))
      return  // 不重连
    }

    if (!resp.ok || !resp.body) {
      h.onError(new Error(`SSE init failed: ${resp.status}`))
      scheduleReconnect()
      return
    }

    // 成功连接：重置 attempt
    attempt = 0

    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buf = ''
    try {
      while (!stopped) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        const events = buf.split('\n\n')
        buf = events.pop() ?? ''
        for (const evt of events) parseAndDispatch(evt, h)
      }
    } catch (e) {
      if (stopped) return
      if (e instanceof DOMException && e.name === 'AbortError') return
      h.onError(e instanceof Error ? e : new Error('stream read error'))
    }

    // 循环退出（连接断开）→ 安排重连
    if (!stopped) scheduleReconnect()
  }

  function scheduleReconnect(): void {
    if (stopped) return
    if (attempt >= MAX_RETRY) {
      h.onError(new Error(`SSE max retry (${MAX_RETRY}) reached`))
      return
    }
    attempt++
    const base = Math.min(BASE_DELAY_MS * 2 ** (attempt - 1), MAX_DELAY_MS)
    const jitter = Math.random() * JITTER_MAX_MS
    const delay = base + jitter
    timer = setTimeout(() => {
      void connect()
    }, delay)
  }

  function parseAndDispatch(raw: string, h: StreamHandlers): void {
    // raw 形如：'event: hello\ndata: {"ok":true}'
    // 或：'event: notification\ndata: {...}'
    // 或：': ping'（注释心跳，忽略）
    if (!raw) return
    let event = 'message'
    const dataLines: string[] = []
    for (const line of raw.split('\n')) {
      if (line.startsWith(':')) continue  // 注释行
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
    }
    if (!dataLines.length) return
    const data = dataLines.join('\n')
    if (event === 'hello') {
      h.onHello()
    } else if (event === 'notification') {
      try {
        const n = JSON.parse(data) as NotificationItem
        h.onMessage(n)
      } catch {
        console.warn('[notifications SSE] parse failed:', data.slice(0, 200))
      }
    }
  }

  function stop(): void {
    stopped = true
    if (currentController) currentController.abort(new DOMException('user stop', 'AbortError'))
    if (timer) clearTimeout(timer)
    timer = null
  }

  void connect()
  // 返回一个像 AbortController 的对象（含自定义 abort 句柄）
  return { abort: stop } as AbortController
}
