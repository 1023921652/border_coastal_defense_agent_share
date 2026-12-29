// chat store ui_action 带外帧消费单测（需求二十三）
//
// 覆盖：
// - 5 种白名单 action 各自驱动 ui/settings store 状态（真 store 断言）
// - open_panel 非法 view：warn no-op（activeView 不动）
// - 未知 action：向前兼容 no-op
// - 帧不写 msg 任何字段（content / toolHistory / thinking 均不受污染）
import { describe, it, expect, beforeEach, vi, SpyInstance } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { OpenAIStreamChunk } from '@/modules/chat/types'

// ============ mock 重依赖（与被测分支无关，同 store.thinking.test.ts） ============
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
import { useUiStore } from '@/core/stores/ui'
import { useSettingsStore } from '@/core/stores/settings'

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

describe('chat store ui_action 带外帧消费', () => {
  beforeEach(() => {
    localStorage.removeItem('v3_settings') // ui/sidebarCollapsed 初值吃 v3_settings，防跨用例污染
    setActivePinia(createPinia())
  })

  function pushAssistant() {
    const store = useChatStore()
    store.messages.push({ id: 'local-1', role: 'assistant', content: '' })
    return store
  }

  it('open_panel：切到目标视图（四个 view 参数化）', () => {
    for (const v of ['search', 'workspace', 'messages', 'settings'] as const) {
      setActivePinia(createPinia())
      const store = pushAssistant()
      store.onStreamChunk(0, chunk({ content: '', ui_action: { action: 'open_panel', view: v } }))
      expect(useUiStore().activeView).toBe(v)
    }
  })

  it('close_panel：回 chat 视图', () => {
    const store = pushAssistant()
    const ui = useUiStore()
    ui.setView('workspace')
    store.onStreamChunk(0, chunk({ ui_action: { action: 'close_panel' } }))
    expect(ui.activeView).toBe('chat')
  })

  it('toggle_maximize：翻转 panelMaximized', () => {
    const store = pushAssistant()
    const ui = useUiStore()
    expect(ui.panelMaximized).toBe(false)
    store.onStreamChunk(0, chunk({ ui_action: { action: 'toggle_maximize' } }))
    expect(ui.panelMaximized).toBe(true)
  })

  it('minimize_panel：settings.panelOpen 置 false（显 FAB）', () => {
    const store = pushAssistant()
    const settings = useSettingsStore()
    settings.setPanelOpen(true)
    store.onStreamChunk(0, chunk({ ui_action: { action: 'minimize_panel' } }))
    expect(settings.panelOpen).toBe(false)
  })

  it('toggle_sidebar：翻转 sidebarCollapsed', () => {
    const store = pushAssistant()
    const ui = useUiStore()
    ui.setSidebarCollapsed(false) // 前置显式置展开（新用户默认折叠，不依赖默认值）
    store.onStreamChunk(0, chunk({ ui_action: { action: 'toggle_sidebar' } }))
    expect(ui.sidebarCollapsed).toBe(true)
  })

  it('open_panel 非法 view：warn no-op，视图不动', () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      const store = pushAssistant()
      store.onStreamChunk(0, chunk({ ui_action: { action: 'open_panel', view: 'hacked' } }))
      expect(useUiStore().activeView).toBe('chat')
      expect(warnSpy).toHaveBeenCalled()
    } finally {
      warnSpy.mockRestore()
    }
  })

  it('未知 action：向前兼容 no-op（warn + 状态全不动）', () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      const store = pushAssistant()
      const ui = useUiStore()
      ui.setSidebarCollapsed(false) // 显式已知初值（新用户默认折叠）
      store.onStreamChunk(0, chunk({ ui_action: { action: 'future_action' } }))
      expect(ui.activeView).toBe('chat')
      expect(ui.panelMaximized).toBe(false)
      expect(ui.sidebarCollapsed).toBe(false)
      expect(warnSpy).toHaveBeenCalled()
    } finally {
      warnSpy.mockRestore()
    }
  })

  it('帧不污染消息字段：content / toolHistory / thinking 均不变', () => {
    const store = pushAssistant()
    store.onStreamChunk(0, chunk({ content: '', ui_action: { action: 'open_panel', view: 'settings' } }))
    const m = store.messages[0]
    expect(m.content).toBe('')
    expect(m.toolHistory ?? []).toHaveLength(0)
    expect(m.thinking ?? '').toBe('')
  })
})
