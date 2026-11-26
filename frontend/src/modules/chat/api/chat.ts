// chat 域 API：OpenAI 兼容 /v1/chat/completions（非流式 + SSE 流式）；语音见 voice.ts
import { getClient } from '@/core/http/client'
import { streamChat as sseStream } from '@/core/http/sse'
import { getAuthContext } from '@/core/auth-context'
import { ApiError } from '@/core/errors/apiError'
import type {
  OpenAIChatRequest,
  OpenAIChatResponse,
  OpenAIStreamChunk,
} from '@/modules/chat/types'

// thread_id 由客户端显式注入 X-Thread-Id header，值 = supervisor-consult
// （auth store SUPERVISOR_THREAD_ID——主控值班员对话 thread，与调度变体
// supervisor-timer 分离；研判结论经 situation_agent 回写注入本 thread）
// 注意：路径无 /api 前缀，后端 OpenAI 路由原生是 /v1/...；vite 反代单独配了 /v1 规则
const THREAD_ID_HEADER = 'X-Thread-Id'

/** 取当前会话 scope；未登录直接抛 ApiError（理论上已过认证中间层，走到这说明状态错乱） */
function threadIdOrThrow(): string {
  const tid = getAuthContext().getThreadId()
  if (!tid) {
    throw new ApiError('会话未初始化，请重新登录', 401, 'no_thread_id')
  }
  return tid
}

export async function chat(req: OpenAIChatRequest): Promise<OpenAIChatResponse> {
  const threadId = threadIdOrThrow()
  const { data } = await getClient().post<OpenAIChatResponse>('/v1/chat/completions', req, {
    headers: { [THREAD_ID_HEADER]: threadId },
  })
  return data
}

export async function streamChat(
  req: OpenAIChatRequest,
  onChunk: (chunk: OpenAIStreamChunk) => void,
  signal?: AbortSignal,
): Promise<void> {
  const threadId = threadIdOrThrow()
  return sseStream<OpenAIStreamChunk>({
    url: '/v1/chat/completions',
    body: { ...req, stream: true },
    onChunk,
    signal,
    extraHeaders: { [THREAD_ID_HEADER]: threadId },
  })
}
