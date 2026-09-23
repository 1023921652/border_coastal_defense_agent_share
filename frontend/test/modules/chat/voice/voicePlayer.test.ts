// VoicePlayer 单元测试：无缝调度 / 迟到分片丢弃 / stop 幂等清队列 / close
//
// jsdom 无 WebAudio：stub AudioContext + AudioBufferSourceNode +
// AudioBuffer（记录 start 调度时间，断言接龙顺序与丢弃行为）。
import { describe, it, expect, beforeEach, vi } from 'vitest'

// ============ WebAudio stub ============
const started: { at: number; duration: number }[] = []

class FakeBuffer {
  duration: number
  constructor(public length: number, public sampleRate: number) {
    this.duration = length / sampleRate
  }
  copyToChannel() {}
}

class FakeSource {
  buffer: FakeBuffer | null = null
  onended: (() => void) | null = null
  connect() {}
  start(at: number) {
    if (!this.buffer) throw new Error('no buffer')
    started.push({ at, duration: this.buffer.duration })
  }
  stop() {}
}

class FakeCtx {
  static instances: FakeCtx[] = []
  currentTime = 0
  state = 'running'
  destination = {}
  constructor() {
    FakeCtx.instances.push(this)
  }
  resume() {
    return Promise.resolve()
  }
  close() {
    return Promise.resolve()
  }
  createBuffer(_channels: number, length: number, rate: number) {
    return new FakeBuffer(length, rate)
  }
  createBufferSource() {
    return new FakeSource()
  }
}

vi.stubGlobal('AudioContext', FakeCtx)

import { VoicePlayer } from '@/modules/chat/voice/voicePlayer'

function silentB64(samples: number): string {
  // Int16 静音，小端 0x0000 重复
  return btoa(String.fromCharCode(...new Uint8Array(samples * 2)))
}

beforeEach(() => {
  started.length = 0
  FakeCtx.instances = []
})

describe('VoicePlayer', () => {
  it('懒建 AudioContext：未 push 前不创建', () => {
    new VoicePlayer()
    expect(FakeCtx.instances).toHaveLength(0)
  })

  it('无缝调度：第二段 start 时间 = 第一段结束时刻', () => {
    const p = new VoicePlayer()
    p.push(silentB64(2400), 1) // 0.1s @24k
    p.push(silentB64(2400), 2)
    expect(started).toHaveLength(2)
    expect(started[0].at).toBe(0)
    expect(started[1].at).toBeCloseTo(0.1, 5)
  })

  it('迟到/重复分片（seq <= lastSeq）丢弃不播（barge-in 后旧 turn 残留）', () => {
    const p = new VoicePlayer()
    p.push(silentB64(2400), 5)
    p.push(silentB64(2400), 5) // 重复
    p.push(silentB64(2400), 3) // 旧 turn 迟到
    expect(started).toHaveLength(1)
  })

  it('stop() 清空调度；幂等；stop 后可接新 turn 分片（seq 继续）', () => {
    const p = new VoicePlayer()
    p.push(silentB64(2400), 1)
    p.stop()
    p.stop() // 二次不抛
    p.push(silentB64(2400), 2)
    expect(started).toHaveLength(2)
    expect(started[1].at).toBe(0) // stop 后 nextStart 归零重置
  })

  it('打断路径不触发 onDrained（drained 语义 = 播完，不是清空）', async () => {
    vi.useFakeTimers()
    try {
      const p = new VoicePlayer()
      const drained = vi.fn()
      p.onDrained = drained
      p.push(silentB64(2400), 1)
      p.stop()
      vi.advanceTimersByTime(200)
      expect(drained).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('close()：stop + 后续 push 静默丢弃', () => {
    const p = new VoicePlayer()
    p.push(silentB64(2400), 1)
    expect(FakeCtx.instances).toHaveLength(1)
    p.close()
    p.push(silentB64(2400), 2)
    expect(started).toHaveLength(1)
  })
})
