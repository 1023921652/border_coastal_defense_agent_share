// SSE 流式：fetch + ReadableStream + AbortController
// - 超时吃 config.sseTimeoutMs（AbortController.abort）
// - 解析 SSE data 行 → 泛型 chunk T（协议类型由调用方提供，core 不依赖业务域）
// - 客户端断开（abort）不抛错（让上层静默处理）
// - Bearer 注入：与 axios 拦截器对齐，由 auth-context 提供 accessToken
// - 错误标准化：网络断/超时/401 全部抛 ApiError 子类，sendStream catch 后标 [回答失败]
import { resolveApiUrl } from '@/core/http/client'
import { getAuthContext } from '@/core/auth-context'
import { ApiError, NetworkError, TimeoutError } from '@/core/errors/apiError'
import { config } from '@/core/config'

export interface SSEOptions<T = unknown> {
  url: string
  body: unknown
  signal?: AbortSignal
  timeoutMs?: number
  onChunk: (chunk: T) => void
  /** 额外请求头（如 X-Thread-Id），由调用方注入 */
  extraHeaders?: Record<string, string>
}

export async function streamChat<T = unknown>(opts: SSEOptions<T>): Promise<void> {
  const controller = new AbortController()
  const timeoutMs = opts.timeoutMs ?? config.sseTimeoutMs
  const timeout = setTimeout(() => controller.abort(new DOMException('timeout', 'TimeoutError')), timeoutMs)

  // 外部 signal（用户主动取消）
  if (opts.signal) {
    if (opts.signal.aborted) controller.abort(opts.signal.reason)
    else opts.signal.addEventListener('abort', () => controller.abort(opts.signal!.reason), { once: true })
  }

  let resp: Response
  try {
    const token = getAuthContext().getAccessToken()
    resp = await fetch(resolveApiUrl(opts.url), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(opts.extraHeaders || {}),
      },
      body: JSON.stringify(opts.body),
      signal: controller.signal,
    })
  } catch (e) {
    // 用户主动 abort / 超时 abort：DOMException AbortError
    if (e instanceof DOMException && e.name === 'AbortError') {
      if (opts.signal?.aborted) throw e // 用户取消，原样抛
      throw new TimeoutError()
    }
    throw new NetworkError()
  } finally {
    clearTimeout(timeout)
  }

  if (!resp.ok || !resp.body) {
    // 流式 401：经 auth-context 通知清 token，UI 切登录
    if (resp.status === 401) {
      getAuthContext().onUnauthorized('登录已失效，请重新登录')
    }
    throw new ApiError(`stream init failed: ${resp.status} ${resp.statusText}`, resp.status)
  }

  // dev 模式校验响应头 X-Thread-Id：后端 _resolve_thread_id 可能走了更高优先级源（如 metadata.chat_id）
  // 与前端传入值不一致时 warn，便于排查「多轮记忆串话」类问题；生产静默（agent 仍正常工作）
  if (import.meta.env.DEV) {
    const actualTid = resp.headers.get('X-Thread-Id')
    const expectedTid = getAuthContext().getThreadId()
    if (actualTid && expectedTid && actualTid !== expectedTid) {
      console.warn(
        `[sse] thread_id mismatch: sent=${expectedTid} actual=${actualTid} (后端可能命中更高优先级源)`,
      )
    }
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buf = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      // 按 SSE 协议双换行分块
      const blocks = buf.split('\n\n')
      buf = blocks.pop() || ''
      for (const block of blocks) {
        const line = block.startsWith('data: ') ? block.slice(6).trim() : block.trim()
        if (!line || line === '[DONE]') continue
        try {
          const chunk = JSON.parse(line) as T
          opts.onChunk(chunk)
        } catch {
          // 忽略 malformed chunk（LLM 流式中间帧偶尔会拼错）
        }
      }
    }
  } finally {
    clearTimeout(timeout)
  }
}
