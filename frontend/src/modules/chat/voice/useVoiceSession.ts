// 实时语音会话 composable：麦克风 PCM 上行 / WS 消息分派 / TTS 播放驱动
//
// 与 store 的分工：本 composable 只管传输与音频（无 Pinia 依赖，依赖注入
// transport / createPlayer / createMic 便于单测）；业务语义（聊天消息落库、
// 互斥、UI 提示）由 chat store 经 onEvent 回调消费。
//
// 已知限制：外放时浏览器 AEC 对 WebAudio 播放的消除有限，TTS 声音可能被
// 误识别 —— getUserMedia 已开 echoCancellation，服务端回声防御（≥2 字
// 子串匹配）拦截 + 单字即可打断；建议用户佩戴耳机。
import { readonly, ref } from 'vue'
import { useSettingsStore } from '@/core/stores/settings'
import { getAuthContext } from '@/core/auth-context'
import { VoicePlayer } from './voicePlayer'
import type { VoicePlayerLike } from './voicePlayer'
import { addPcmWorkletModule, PCM_WORKLET_NAME } from './workletSource'

export type VoiceStatus =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'error'

export type VoiceEvent =
  | { type: 'asr-final'; text: string }
  | { type: 'agent-chunk'; delta: Record<string, unknown> }
  | { type: 'agent-done' }
  | { type: 'interrupted' }
  | { type: 'error'; code: string; message: string; fatal: boolean }
  | { type: 'closed' }

/** WS 传输抽象（默认 WebSocket；测试注入替身） */
export interface VoiceTransport {
  send(text: string): void
  close(code?: number, reason?: string): void
  onmessage: ((ev: { data: string }) => void) | null
  onclose: ((ev: unknown) => void) | null
  onerror: ((ev: unknown) => void) | null
}

export interface MicStream {
  close(): void
}

export interface UseVoiceSessionOptions {
  /** WS 工厂（默认 new WebSocket） */
  transport?: (url: string) => VoiceTransport
  /** 播放器工厂（默认 VoicePlayer） */
  createPlayer?: () => VoicePlayerLike
  /** 麦克风工厂（默认 getUserMedia + AudioWorklet）；回调收到 16k Int16 PCM */
  createMic?: (onChunk: (pcm: ArrayBuffer) => void) => Promise<MicStream>
  /** 业务事件上抛（chat store 消费） */
  onEvent?: (e: VoiceEvent) => void
  /** 非致命错误提示（store 决定怎么展示）；致命错误走 onEvent + 状态终结 */
  onNotice?: (message: string) => void
}

const PING_INTERVAL_MS = 30_000

// 被打断 turn 的 message_id 拒收集合上限（防长会话内存增长，FIFO 淘汰）
const MAX_INTERRUPTED_TURNS = 32

function arrayBufferToB64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let s = ''
  // String.fromCharCode 展开会爆调用栈，按 32KB 分块拼
  const CHUNK = 0x8000
  for (let i = 0; i < bytes.length; i += CHUNK) {
    s += String.fromCharCode(...bytes.subarray(i, i + CHUNK))
  }
  return btoa(s)
}

/** WS URL：settings.apiUrl（''=同源 / http(s) 绝对）→ ws(s)。
 *  apiUrl 为 '/'（部分宿主以此强制同源）时同样回落 origin——WebSocket
 *  构造器只接受绝对 URL，相对路径会抛 SyntaxError */
export function buildWsUrl(apiUrl: string, token: string, origin: string): string {
  const raw = apiUrl && apiUrl !== '/' ? apiUrl : origin
  const base = raw.replace(/\/+$/, '').replace(/^http/, 'ws')
  return `${base}/api/v3/voice/session?token=${encodeURIComponent(token)}`
}

export function useVoiceSession(opts: UseVoiceSessionOptions = {}) {
  const status = ref<VoiceStatus>('idle')
  const partialText = ref('')

  let transport: VoiceTransport | null = null
  let mic: MicStream | null = null
  let player: VoicePlayerLike | null = null
  let pingTimer: ReturnType<typeof setInterval> | null = null
  let stopping = false // 主动 stop 不走「意外断开」提示
  // barge-in 双保险：服务端 interrupted 带 turn_id（= message_id）记录在此，
  // 迟到的同 turn tts-chunk 直接拒收（后端 turn 代际机制从源头拦截，此处
  // 兜网络在途分片；老后端无 turn_id 时集合恒空，退化为纯 seq 防线）
  const interruptedTurnIds = new Set<string>()

  function rememberInterrupted(turnId: string) {
    if (interruptedTurnIds.size >= MAX_INTERRUPTED_TURNS) {
      const oldest = interruptedTurnIds.values().next().value
      if (oldest !== undefined) interruptedTurnIds.delete(oldest)
    }
    interruptedTurnIds.add(turnId)
  }

  function emit(e: VoiceEvent) {
    opts.onEvent?.(e)
  }

  function send(obj: unknown) {
    try {
      transport?.send(JSON.stringify(obj))
    } catch {
      // 连接已断：静默（onclose 会统一清理）
    }
  }

  function handleMessage(raw: string) {
    let msg: Record<string, unknown>
    try {
      msg = JSON.parse(raw)
    } catch {
      return
    }
    switch (msg.type) {
      case 'session-ready':
        status.value = 'listening'
        break
      case 'asr-partial':
        partialText.value = String(msg.text ?? '')
        break
      case 'asr-final':
        partialText.value = ''
        emit({ type: 'asr-final', text: String(msg.text ?? '') })
        break
      case 'state': {
        const s = String(msg.state)
        if (s === 'listening' || s === 'thinking' || s === 'speaking') {
          status.value = s
        }
        break
      }
      case 'agent-chunk':
        emit({
          type: 'agent-chunk',
          delta: (msg.delta as Record<string, unknown>) ?? {},
        })
        break
      case 'agent-done':
        emit({ type: 'agent-done' })
        break
      case 'tts-chunk':
        if (typeof msg.data === 'string' && typeof msg.seq === 'number') {
          // 被打断 turn 的迟到分片拒收（排在 interrupted 之后到达，seq 全局
          // 递增防不住，靠 message_id 命中拒收集合）
          if (typeof msg.message_id === 'string' && interruptedTurnIds.has(msg.message_id)) {
            break
          }
          player?.push(msg.data, msg.seq)
        }
        break
      case 'interrupted':
        // 服务端确认 barge-in：立即停播（幂等），字幕清空
        player?.stop()
        partialText.value = ''
        if (typeof msg.turn_id === 'string' && msg.turn_id) {
          rememberInterrupted(msg.turn_id)
        }
        emit({ type: 'interrupted' })
        break
      case 'error': {
        const fatal = msg.fatal === true
        const message = String(msg.message ?? '语音会话错误')
        if (fatal) {
          status.value = 'error'
          emit({ type: 'error', code: String(msg.code ?? 'internal'), message, fatal: true })
          teardown()
        } else {
          opts.onNotice?.(message)
        }
        break
      }
      default:
        break
    }
  }

  function teardown() {
    if (pingTimer) {
      clearInterval(pingTimer)
      pingTimer = null
    }
    if (mic) {
      mic.close()
      mic = null
    }
    if (player) {
      player.onDrained = null
      player.close()
      player = null
    }
    if (transport) {
      transport.onmessage = null
      transport.onclose = null
      transport.onerror = null
      try {
        transport.close()
      } catch {
        // already closed
      }
      transport = null
    }
    partialText.value = ''
  }

  async function start(): Promise<void> {
    if (status.value !== 'idle' && status.value !== 'error') return
    const token = getAuthContext().getAccessToken()
    if (!token) throw new Error('请先登录后再使用语音对话')
    status.value = 'connecting'
    stopping = false

    try {
      player = opts.createPlayer ? opts.createPlayer() : new VoicePlayer()
      player.onDrained = () => {
        // 服务端 state(listening) 丢失时的兜底（正常路径由 state 消息驱动）
        if (status.value === 'speaking') status.value = 'listening'
      }
      const createMic =
        opts.createMic ?? ((onChunk: (pcm: ArrayBuffer) => void) => createDefaultMic(onChunk))
      // 麦克风先于 WS：权限被拒 / 无设备时不必建连接
      mic = await createMic((pcm) => {
        send({ type: 'audio-chunk', data: arrayBufferToB64(pcm) })
      })
    } catch (e) {
      teardown()
      status.value = 'error'
      throw e
    }

    const url = buildWsUrl(useSettingsStore().apiUrl, token, globalThis.location?.origin ?? '')
    const openTransport =
      opts.transport ?? ((u: string) => new WebSocket(u) as unknown as VoiceTransport)
    const ws = openTransport(url)
    transport = ws
    ws.onmessage = (ev) => handleMessage(String(ev.data))
    ws.onclose = () => {
      const wasConnected = status.value !== 'connecting'
      if (transport === ws) {
        teardown()
        if (!stopping) {
          status.value = 'error'
          if (wasConnected) {
            opts.onNotice?.('语音会话已断开')
          } else {
            opts.onNotice?.('语音服务连接失败')
          }
          emit({ type: 'closed' })
        } else {
          status.value = 'idle'
          emit({ type: 'closed' })
        }
      }
    }
    ws.onerror = () => {
      // 具体错误经 onclose 统一处理
    }

    pingTimer = setInterval(() => send({ type: 'ping' }), PING_INTERVAL_MS)
  }

  /** 主动结束（幂等）：先通知服务端，再全量清理 */
  function stop() {
    if (!transport && !mic && !player) {
      status.value = 'idle'
      return
    }
    stopping = true
    send({ type: 'session-control', action: 'stop' })
    teardown()
    status.value = 'idle'
  }

  /** 手动打断当前播报（幂等）：乐观本地停播 + 通知服务端取消 turn/TTS；
   *  状态由服务端 interrupted + state(listening) 确认（复用既有处理链） */
  function interrupt() {
    if (!transport) return
    player?.stop()
    partialText.value = ''
    send({ type: 'session-control', action: 'interrupt' })
  }

  return {
    status: readonly(status),
    partialText: readonly(partialText),
    start,
    stop,
    interrupt,
  }
}

/** 默认麦克风：getUserMedia（AEC + 降噪 + 单声道）+ AudioWorklet 16k PCM */
async function createDefaultMic(onChunk: (pcm: ArrayBuffer) => void): Promise<MicStream> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error('当前浏览器不支持麦克风采集')
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      echoCancellation: true,
      noiseSuppression: true,
      channelCount: 1,
    },
  })
  // 不传采样率约束（Safari 对非硬件采样率会抛错）——worklet 软件降采样
  const Ctor: typeof AudioContext | undefined =
    globalThis.AudioContext ??
    (globalThis as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!Ctor) throw new Error('当前浏览器不支持 WebAudio')
  const ctx = new Ctor()
  try {
    await addPcmWorkletModule(ctx)
    const src = ctx.createMediaStreamSource(stream)
    const node = new AudioWorkletNode(ctx, PCM_WORKLET_NAME)
    node.port.onmessage = (e: MessageEvent<ArrayBuffer>) => onChunk(e.data)
    src.connect(node) // capture-only：不连 destination，避免外放回路放大
    return {
      close() {
        try {
          node.port.close()
          src.disconnect()
          node.disconnect()
        } catch {
          // 已断开
        }
        stream.getTracks().forEach((t) => t.stop())
        void ctx.close().catch(() => {})
      },
    }
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop())
    void ctx.close().catch(() => {})
    throw e
  }
}
