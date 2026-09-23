// chat store thinking 流式分支单测（delta.thinking 协议消费侧）
//
// 覆盖：
// - 增量追加：多帧 thinking 拼接 + 同帧 content 被忽略（防双显）
// - 清零归档：''（on_tool_start 帧）把当前段 push 进 thinkingHistory；
//   与 tool_status 同帧时两者都处理（归档 + 徽章 merge，不互相吞）
// - 搬家：null → content = thinking + 已累积 content（预算耗尽场景拼接完整）
// - flag off 旧行为：无 thinking 字段的 chunk 走 content 分支照旧追加
// - error chunk（'[stream error] ' 前缀）不被 thinking 分支拦截
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { OpenAIStreamChunk } from '@/modules/chat/types'

// ============ mock 重依赖（IndexedDB / axios / 语音 composable，与被测分支无关） ============
vi.mock('@/modules/chat/imageStore', () => ({
  saveImage: vi.fn(),
  loadImage: vi.fn(),
  deleteImages: vi.fn(),
  deleteByPrefix: vi.fn(),
  migrateImagePrefix: vi.fn(),
  base64ToBlob: vi.fn(),
  blobToBase64: vi.fn(),
  cacheGet: vi.fn(),
  cachePut: vi.fn(),
}))
vi.mock('@/modules/chat/api/chat', () => ({
  chat: vi.fn(),
  streamChat: vi.fn(),
}))
vi.mock('@/modules/chat/api/history', () => ({
  downloadAsset: vi.fn(),
  uploadAsset: vi.fn(),
  deleteAsset: vi.fn(),
  listSessions: vi.fn(),
}))
vi.mock('@/modules/chat/voice/useVoiceSession', () => ({
  useVoiceSession: vi.fn(() => ({ state: { status: { value: 'idle' }, partialText: { value: '' } }, start: vi.fn(), stop: vi.fn() })),
}))
// 中断路径用：sendStream → currentScope() → getAuthContext().getThreadId()
vi.mock('@/core/auth-context', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/core/auth-context')>()
  return {
    ...actual,
    getAuthContext: () => ({
      getThreadId: () => 'u1',
      getAccessToken: () => 't',
      onUnauthorized: vi.fn(),
    }),
  }
})

import { useChatStore } from '@/modules/chat/store'
import { streamChat } from '@/modules/chat/api/chat'

function chunk(delta: Record<string, unknown>): OpenAIStreamChunk {
  return {
    id: 'c1',
    object: 'chat.completion.chunk',
    created: 0,
    model: 'm',
    choices: [
      {
        index: 0,
        delta: delta as OpenAIStreamChunk['choices'][0]['delta'],
        finish_reason: null,
      },
    ],
  }
}

describe('chat store onStreamChunk thinking 协议', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  function pushAssistant() {
    const store = useChatStore()
    store.messages.push({ id: 'local-1', role: 'assistant', content: '' })
    return store
  }

  it('增量追加：多帧拼接进 thinking，同帧 content 被忽略（防双显）', () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: '查各防区', thinking: '查各防区' }))
    store.onStreamChunk(0, chunk({ content: '天气需先', thinking: '天气需先' }))
    const m = store.messages[0]
    expect(m.thinking).toBe('查各防区天气需先')
    expect(m.content).toBe('') // 同帧 content 不进正文
  })

  it("清零归档：'' 信号把当前段归档 thinkingHistory 并清缓冲", () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: 'x', thinking: '第一轮思考' }))
    store.onStreamChunk(0, chunk({ thinking: '' }))
    const m = store.messages[0]
    expect(m.thinkingHistory).toEqual(['第一轮思考'])
    expect(m.thinking).toBe('')
  })

  it('清零与 tool_status 同帧：两者都处理（归档 + 徽章 merge）', () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: 'x', thinking: '调用说明' }))
    store.onStreamChunk(0, chunk({
      content: '',
      thinking: '',
      tool_status: { name: 'route_to_intel_query', label: '情报查询', state: 'start', run_id: 'r1' },
    }))
    const m = store.messages[0]
    expect(m.thinkingHistory).toEqual(['调用说明'])
    expect(m.thinking).toBe('')
    expect(m.toolHistory).toHaveLength(1)
    expect(m.toolHistory?.[0].state).toBe('start')
  })

  it('null 搬家：thinking 双写（归档保留 + 正文拼接）并置 thinkingDone', () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: '最终', thinking: '最终' }))
    store.onStreamChunk(0, chunk({ content: '汇总', thinking: '汇总' }))
    store.onStreamChunk(0, chunk({ thinking: null }))
    const m = store.messages[0]
    expect(m.content).toBe('最终汇总')
    // 最终轮文本不从折叠区移除：归档为 thinkingHistory 末段
    expect(m.thinkingHistory).toEqual(['最终汇总'])
    expect(m.thinking).toBe('')
    expect(m.thinkingDone).toBe(true)
  })

  it('null 搬家：预算耗尽后 content 已累积 → 拼接成完整正文', () => {
    const store = pushAssistant()
    // 前段走 thinking；后段后端省略 thinking 字段（8192 预算耗尽），content 正常累积
    store.onStreamChunk(0, chunk({ content: '前半', thinking: '前半' }))
    store.onStreamChunk(0, chunk({ content: '后半' }))
    store.onStreamChunk(0, chunk({ thinking: null }))
    const m = store.messages[0]
    expect(m.content).toBe('前半后半')
    // 折叠区最终段只含 thinking 前缀（后端截断固有）
    expect(m.thinkingHistory).toEqual(['前半'])
  })

  it('flag off 旧行为：无 thinking 字段 → content 照旧追加', () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: '中间思考' }))
    store.onStreamChunk(0, chunk({ content: '最终回复' }))
    const m = store.messages[0]
    expect(m.content).toBe('中间思考最终回复')
    expect(m.thinking).toBeUndefined()
    expect(m.thinkingHistory).toBeUndefined()
  })

  it('用时统计：首个增量记录 startTs（后续不覆盖），null 搬家计算 elapsedMs', () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    try {
      const store = pushAssistant()
      store.onStreamChunk(0, chunk({ content: 'x', thinking: '第一帧' }))
      vi.setSystemTime(1_002_000)
      store.onStreamChunk(0, chunk({ content: 'y', thinking: '第二帧' }))
      expect(store.messages[0].thinkingStartTs).toBe(1_000_000) // 不被第二帧覆盖
      vi.setSystemTime(1_003_500)
      store.onStreamChunk(0, chunk({ thinking: null }))
      expect(store.messages[0].thinkingElapsedMs).toBe(3_500)
    } finally {
      vi.useRealTimers()
    }
  })

  it('中断兜底：abort 时 thinking 归档 + elapsed 按中断时刻计算', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    try {
      vi.mocked(streamChat).mockImplementation(
        async (_req, onChunk) => {
          onChunk(chunk({ content: '中途', thinking: '中途思考' }))
          vi.setSystemTime(1_002_000)
          throw new DOMException('aborted', 'AbortError')
        },
      )
      const store = useChatStore()
      await store.sendStream('hi')
      const m = store.messages[1] // [0]=user 占位，[1]=assistant
      expect(m.role).toBe('assistant')
      expect(m.thinkingHistory).toEqual(['中途思考'])
      expect(m.thinkingDone).toBe(true)
      expect(m.thinkingElapsedMs).toBe(2_000)
    } finally {
      vi.useRealTimers()
      vi.mocked(streamChat).mockReset()
    }
  })

  it("error chunk 不被 thinking 分支拦截：'[stream error] ' 走失败路径", () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: '[stream error] boom' }))
    const m = store.messages[0]
    expect(m.status).toBe('failed')
    expect(m.content).toBe('[回答失败] [stream error] boom')
    expect(store.lastError).toBe('[stream error] boom')
  })
})
