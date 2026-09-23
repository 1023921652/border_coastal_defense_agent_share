// useVoiceSession 单元测试（依赖注入替身：transport / player / mic，不碰浏览器 API）
//
// 覆盖：消息→状态映射 / partial 字幕 / asr-final→agent turn 事件链 /
// interrupted→player.stop / tts-chunk→player.push / 错误分流（fatal 终结、
// 非 fatal 提示）/ onclose 清理与提示 / 主动 stop 不提示 / ping 心跳 / URL 构造
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useVoiceSession } from '@/modules/chat/voice/useVoiceSession'
import type { VoiceEvent, VoiceTransport } from '@/modules/chat/voice/useVoiceSession'
import { buildWsUrl } from '@/modules/chat/voice/useVoiceSession'

// ============ 替身 ============
class FakeTransport implements VoiceTransport {
  static instances: FakeTransport[] = []
  sent: string[] = []
  closed = false
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null

  constructor(public url: string) {
    FakeTransport.instances.push(this)
  }

  send(text: string) {
    this.sent.push(text)
  }

  close() {
    this.closed = true
  }

  /** 测试驱动：服务端消息注入 */
  server(msg: unknown) {
    this.onmessage?.({ data: JSON.stringify(msg) })
  }

  serverClose() {
    this.onclose?.({})
  }
}

class FakePlayer {
  pushed: { b64: string; seq: number }[] = []
  stopCalls = 0
  closed = false
  onDrained: (() => void) | null = null

  push(b64: string, seq: number) {
    this.pushed.push({ b64, seq })
  }

  stop() {
    this.stopCalls++
  }

  close() {
    this.closed = true
  }
}

function fakeMic() {
  return {
    close: vi.fn(),
  }
}

// ============ auth / settings stub ============
vi.mock('@/core/auth-context', () => ({
  getAuthContext: () => ({
    getAccessToken: () => 'test-token',
    getThreadId: () => '101',
    isAuthed: () => true,
    onUnauthorized: () => {},
  }),
}))

const settingsState = { apiUrl: '' }
vi.mock('@/core/stores/settings', () => ({
  useSettingsStore: () => settingsState,
}))

beforeEach(() => {
  FakeTransport.instances = []
  settingsState.apiUrl = ''
})

function makeSession(events: VoiceEvent[], notices: string[] = []) {
  const player = new FakePlayer()
  const session = useVoiceSession({
    transport: (url) => new FakeTransport(url),
    createPlayer: () => player,
    createMic: async () => fakeMic(),
    onEvent: (e) => events.push(e),
    onNotice: (m) => notices.push(m),
  })
  return { session, player }
}

describe('useVoiceSession', () => {
  it('start：建 mic + WS（token 走 query），session-ready → listening', async () => {
    const { session } = makeSession([])
    await session.start()
    const ws = FakeTransport.instances[0]
    expect(ws.url).toContain('/api/v3/voice/session?token=test-token')
    expect(session.status.value).toBe('connecting')
    ws.server({ type: 'session-ready', state: 'listening' })
    expect(session.status.value).toBe('listening')
    session.stop()
  })

  it('asr-partial → 字幕刷新；asr-final → 字幕清空 + 事件上抛', async () => {
    const events: VoiceEvent[] = []
    const { session } = makeSession(events)
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'asr-partial', text: '今天天' })
    expect(session.partialText.value).toBe('今天天')
    ws.server({ type: 'asr-final', text: '今天天气怎么样' })
    expect(session.partialText.value).toBe('')
    expect(events).toContainEqual({ type: 'asr-final', text: '今天天气怎么样' })
    session.stop()
  })

  it('state 消息映射 thinking / speaking / listening', async () => {
    const { session } = makeSession([])
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'state', state: 'thinking' })
    expect(session.status.value).toBe('thinking')
    ws.server({ type: 'state', state: 'speaking' })
    expect(session.status.value).toBe('speaking')
    ws.server({ type: 'state', state: 'listening', reason: 'barge-in' })
    expect(session.status.value).toBe('listening')
    session.stop()
  })

  it('agent-chunk / agent-done 事件透传；tts-chunk → player.push(seq)', async () => {
    const events: VoiceEvent[] = []
    const { session, player } = makeSession(events)
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'agent-chunk', delta: { content: '你好' } })
    ws.server({ type: 'agent-done', finish_reason: 'stop' })
    expect(events).toContainEqual({ type: 'agent-chunk', delta: { content: '你好' } })
    expect(events).toContainEqual({ type: 'agent-done' })
    ws.server({ type: 'tts-chunk', data: 'AAAA', seq: 1 })
    expect(player.pushed).toEqual([{ b64: 'AAAA', seq: 1 }])
    session.stop()
  })

  it('interrupted → player.stop + 字幕清空 + 事件上抛', async () => {
    const events: VoiceEvent[] = []
    const { session, player } = makeSession(events)
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'asr-partial', text: '别说了' })
    ws.server({ type: 'interrupted' })
    expect(player.stopCalls).toBe(1)
    expect(session.partialText.value).toBe('')
    expect(events).toContainEqual({ type: 'interrupted' })
    session.stop()
  })

  it('interrupted(turn_id) 后同 message_id 迟到 tts-chunk 拒收；不同 id 正常播；无 turn_id 兼容', async () => {
    const events: VoiceEvent[] = []
    const { session, player } = makeSession(events)
    await session.start()
    const ws = FakeTransport.instances[0]
    // 老协议：无 turn_id 的 interrupted，拒收集合恒空，tts-chunk 正常 push
    ws.server({ type: 'interrupted' })
    ws.server({ type: 'tts-chunk', message_id: 'm1', data: 'AAAA', seq: 1 })
    expect(player.pushed).toEqual([{ b64: 'AAAA', seq: 1 }])
    // 新协议：interrupted 带 turn_id，同 message_id 的迟到分片拒收
    ws.server({ type: 'interrupted', turn_id: 'm2' })
    ws.server({ type: 'tts-chunk', message_id: 'm2', data: 'BBBB', seq: 2 })
    expect(player.pushed).toHaveLength(1) // BBBB 未入队
    // 新 turn（不同 message_id）不受影响
    ws.server({ type: 'tts-chunk', message_id: 'm3', data: 'CCCC', seq: 3 })
    expect(player.pushed).toEqual([
      { b64: 'AAAA', seq: 1 },
      { b64: 'CCCC', seq: 3 },
    ])
    session.stop()
  })

  it('fatal error → 状态终结 + 事件上抛 + 全清理（mic/player/ws 关闭）', async () => {
    const events: VoiceEvent[] = []
    const notices: string[] = []
    const mic = fakeMic()
    const player = new FakePlayer()
    const session = useVoiceSession({
      transport: (url) => new FakeTransport(url),
      createPlayer: () => player,
      createMic: async () => mic,
      onEvent: (e) => events.push(e),
      onNotice: (m) => notices.push(m),
    })
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'error', code: 'asr_error', message: '识别持续异常', fatal: true })
    expect(session.status.value).toBe('error')
    expect(mic.close).toHaveBeenCalledTimes(1)
    expect(player.closed).toBe(true)
    expect(ws.closed).toBe(true)
    expect(events).toContainEqual({
      type: 'error', code: 'asr_error', message: '识别持续异常', fatal: true,
    })
    expect(notices).toEqual([]) // fatal 走事件不走 notice
  })

  it('非 fatal error → onNotice 提示，会话继续', async () => {
    const notices: string[] = []
    const { session } = makeSession([], notices)
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'error', code: 'tts_error', message: '语音播报暂不可用', fatal: false })
    expect(notices).toEqual(['语音播报暂不可用'])
    expect(session.status.value).toBe('connecting') // 未终结
    session.stop()
  })

  it('WS 意外断开：全清理 + 提示 + closed 事件；主动 stop 无提示', async () => {
    const events: VoiceEvent[] = []
    const notices: string[] = []
    let mic: { close: ReturnType<typeof vi.fn> } | null = null
    const session = useVoiceSession({
      transport: (url) => new FakeTransport(url),
      createPlayer: () => new FakePlayer(),
      createMic: async () => {
        mic = { close: vi.fn() }
        return mic
      },
      onEvent: (e) => events.push(e),
      onNotice: (m) => notices.push(m),
    })
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'session-ready' })
    // 意外断开
    ws.serverClose()
    expect(session.status.value).toBe('error')
    expect(notices).toEqual(['语音会话已断开'])
    expect(events.some((e) => e.type === 'closed')).toBe(true)

    // 主动 stop：无提示，状态回 idle
    notices.length = 0
    const s2 = makeSession([])
    await s2.session.start()
    s2.session.stop()
    FakeTransport.instances[1].serverClose()
    expect(notices).toEqual([])
    expect(s2.session.status.value).toBe('idle')
  })

  it('麦克风拒绝：不建 WS，状态 error', async () => {
    const events: VoiceEvent[] = []
    const session = useVoiceSession({
      transport: (url) => new FakeTransport(url),
      createPlayer: () => new FakePlayer(),
      createMic: async () => {
        throw new Error('权限被拒绝')
      },
      onEvent: (e) => events.push(e),
    })
    await expect(session.start()).rejects.toThrow('权限被拒绝')
    expect(session.status.value).toBe('error')
    expect(FakeTransport.instances).toHaveLength(0)
  })

  it('主动 stop：发送 session-control stop + 清理', async () => {
    const { session } = makeSession([])
    await session.start()
    session.stop()
    const ws = FakeTransport.instances[0]
    const sentTypes = ws.sent.map((s) => JSON.parse(s).type)
    expect(sentTypes).toContain('session-control')
    expect(ws.closed).toBe(true)
    expect(session.status.value).toBe('idle')
  })

  it('interrupt()：乐观本地停播 + 发送 session-control interrupt（会话不终结）', async () => {
    const events: VoiceEvent[] = []
    const { session, player } = makeSession(events)
    await session.start()
    const ws = FakeTransport.instances[0]
    ws.server({ type: 'asr-partial', text: '回声残留' })
    expect(session.partialText.value).toBe('回声残留')

    session.interrupt()
    const ctrl = ws.sent.map((s) => JSON.parse(s)).find((m) => m.type === 'session-control')
    expect(ctrl).toEqual({ type: 'session-control', action: 'interrupt' })
    expect(player.stopCalls).toBe(1)
    expect(session.partialText.value).toBe('')
    // 乐观停播不动状态、不清理连接：等服务端 interrupted + state 确认
    expect(session.status.value).toBe('connecting')
    expect(ws.closed).toBe(false)
    session.stop()
  })

  it('ping 心跳按周期发送', async () => {
    vi.useFakeTimers()
    try {
      // start 的 await 链全是 microtask（替身无 timer），直接 await；
      // 不能用 runAllTimersAsync：ping 是 setInterval，会无限跑下去
      const { session } = makeSession([])
      await session.start()
      const ws = FakeTransport.instances[0]
      const before = ws.sent.filter((s) => JSON.parse(s).type === 'ping').length
      await vi.advanceTimersByTimeAsync(31_000)
      const after = ws.sent.filter((s) => JSON.parse(s).type === 'ping').length
      expect(after).toBeGreaterThan(before)
      session.stop()
    } finally {
      vi.useRealTimers()
    }
  })

  it('audio chunk 经 mic 回调上行（b64）', async () => {
    let micOnChunk: ((pcm: ArrayBuffer) => void) | null = null
    const session = useVoiceSession({
      transport: (url) => new FakeTransport(url),
      createPlayer: () => new FakePlayer(),
      createMic: async (onChunk) => {
        micOnChunk = onChunk
        return fakeMic()
      },
    })
    await session.start()
    micOnChunk!(new Uint8Array([1, 2, 3, 4]).buffer)
    const ws = FakeTransport.instances[0]
    const last = JSON.parse(ws.sent[ws.sent.length - 1])
    expect(last.type).toBe('audio-chunk')
    expect(last.data).toBe(btoa('\x01\x02\x03\x04'))
    session.stop()
  })
})

describe('buildWsUrl', () => {
  it('同源（apiUrl 空）→ wss/ws 按页面协议', () => {
    expect(buildWsUrl('', 'tk', 'https://host')).toBe(
      'wss://host/api/v3/voice/session?token=tk',
    )
    expect(buildWsUrl('', 'tk', 'http://host:5173')).toBe(
      'ws://host:5173/api/v3/voice/session?token=tk',
    )
  })

  it('http 绝对 apiUrl → ws；token 做 URL 编码', () => {
    expect(buildWsUrl('http://localhost:8000', 'a b', '')).toBe(
      'http://localhost:8000'.replace(/^http/, 'ws') +
        '/api/v3/voice/session?token=a%20b',
    )
  })
})
