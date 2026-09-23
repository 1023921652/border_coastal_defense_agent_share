// TTS 音频播放器：tts-chunk（24kHz s16le mono PCM，b64）→ AudioBuffer 无缝队列播放
//
// 设计要点：
// - AudioContext 用默认采样率（不传约束——Safari 对非硬件采样率构造会抛错）
// - AudioBuffer 自带 sampleRate，浏览器播放时自动重采样 24k → ctx 采样率
// - 无缝调度：nextStartTime = max(ctx.currentTime, nextStartTime) 逐段接龙
// - seq 全局自增（跨 TTS 段连续）：<= lastSeq 的迟到分片直接丢弃
//   （barge-in 取消后旧 turn 的迟到音频不应再播）
// - stop() 幂等：所有活 source 立即 stop + 清调度（barge-in 即调）
// - 全部播完（无 pending 且无活 source）触发 onDrained（兜底回 listening）
export interface VoicePlayerLike {
  push(b64: string, seq: number): void
  stop(): void
  close(): void
  onDrained: (() => void) | null
}

interface ScheduledChunk {
  seq: number
  buffer: AudioBuffer
}

export class VoicePlayer implements VoicePlayerLike {
  onDrained: (() => void) | null = null

  private ctx: AudioContext | null = null
  private nextStartTime = 0
  private lastSeq = 0
  private pending: ScheduledChunk[] = []
  private activeSources = new Set<AudioBufferSourceNode>()
  private closed = false
  private drainTimer: ReturnType<typeof setTimeout> | null = null

  /** 首个 tts-chunk 到达时懒建（AudioContext 需用户手势后创建才不会被挂起） */
  private ensureCtx(): AudioContext | null {
    if (this.closed) return null
    if (!this.ctx) {
      const Ctor: typeof AudioContext | undefined =
        globalThis.AudioContext ??
        (globalThis as { webkitAudioContext?: typeof AudioContext })
          .webkitAudioContext
      if (!Ctor) return null
      this.ctx = new Ctor()
      // 自动播放策略：resume 失败不致命（后续交互后再试）
      void this.ctx.resume().catch(() => {})
    }
    if (this.ctx.state === 'suspended') void this.ctx.resume().catch(() => {})
    return this.ctx
  }

  push(b64: string, seq: number): void {
    if (this.closed) return
    if (seq <= this.lastSeq) return // 迟到/重复分片（旧 turn 残留）
    const ctx = this.ensureCtx()
    if (!ctx) return

    const binary = atob(b64)
    const int16 = new Int16Array(binary.length / 2)
    for (let i = 0; i < int16.length; i++) {
      int16[i] = (binary.charCodeAt(i * 2) & 0xff) | (binary.charCodeAt(i * 2 + 1) << 8)
    }
    const floats = new Float32Array(int16.length)
    for (let i = 0; i < int16.length; i++) floats[i] = int16[i] / 0x8000

    const buffer = ctx.createBuffer(1, floats.length, 24000)
    buffer.copyToChannel(floats, 0)

    this.pending.push({ seq, buffer })
    this.pending.sort((a, b) => a.seq - b.seq)
    this.flushPending()
  }

  private flushPending(): void {
    const ctx = this.ctx
    if (!ctx) return
    if (this.nextStartTime < ctx.currentTime) this.nextStartTime = ctx.currentTime
    while (this.pending.length) {
      const { seq, buffer } = this.pending.shift()!
      const source = ctx.createBufferSource()
      source.buffer = buffer
      source.connect(ctx.destination)
      const startAt = this.nextStartTime
      source.start(startAt)
      this.nextStartTime = startAt + buffer.duration
      this.lastSeq = seq
      this.activeSources.add(source)
      source.onended = () => {
        this.activeSources.delete(source)
        this.checkDrained()
      }
    }
  }

  private checkDrained(): void {
    if (this.pending.length || this.activeSources.size) return
    if (this.drainTimer) clearTimeout(this.drainTimer)
    // onended 触发有毫秒级抖动；等一小拍确认无新分片再上报
    this.drainTimer = setTimeout(() => {
      if (!this.pending.length && !this.activeSources.size) this.onDrained?.()
    }, 60)
  }

  /** 立即停播并清空队列（barge-in）；幂等 */
  stop(): void {
    for (const s of this.activeSources) {
      try {
        s.onended = null
        s.stop(0)
      } catch {
        // already stopped
      }
    }
    this.activeSources.clear()
    this.pending = []
    this.nextStartTime = 0
    if (this.drainTimer) {
      clearTimeout(this.drainTimer)
      this.drainTimer = null
    }
  }

  /** 释放 AudioContext（会话结束时） */
  close(): void {
    this.stop()
    this.closed = true
    if (this.ctx) {
      void this.ctx.close().catch(() => {})
      this.ctx = null
    }
  }
}
