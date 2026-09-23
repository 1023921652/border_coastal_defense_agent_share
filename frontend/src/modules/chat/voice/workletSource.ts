// AudioWorklet 处理器源码字符串（内联分发，不依赖 public/ 资产）
//
// 为什么是字符串常量而不是独立 .js 文件：
// lib 构建（vite build --mode lib）宿主只引 dist/*.js + css，public/ 资产的
// URL 不可控 —— 运行时 Blob URL 内联分发是 SPA / embed 双形态唯一统一方案。
//
// 处理器职责：Capture AudioWorklet 128 帧块 → 软件线性插值降采样
// （ctx.sampleRate → targetRate，典型 48000→16000）→ Float32 [-1,1] → Int16 →
// 每 chunkFrames 样本（1600 = 100ms@16k）postMessage 一次（transfer 零拷贝）。
//
// 注：worklet 全局作用域没有 window/document，只有 sampleRate /
// sampleFrame / AudioWorkletProcessor / registerProcessor。
export const PCM_WORKLET_NAME = 'pcm-downsample-processor'

export const WORKLET_SOURCE = /* js */ `
class PcmDownsampleProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super()
    const opts = (options && options.processorOptions) || {}
    this.targetRate = opts.targetRate || 16000
    this.chunkFrames = opts.chunkFrames || 1600
    this.step = sampleRate / this.targetRate
    // 输入域浮点游标（跨 process 调用连续，保证块边界无重复/丢失样本）
    this.pos = 0
    this.buf = new Int16Array(this.chunkFrames)
    this.filled = 0
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (!ch) return true
    while (this.pos < ch.length) {
      const i = Math.floor(this.pos)
      const frac = this.pos - i
      // 相邻两样本线性插值（末样本退化 s0，块边界误差 << 1 LSB，可忽略）
      const s0 = ch[i]
      const s1 = i + 1 < ch.length ? ch[i + 1] : s0
      let v = s0 + (s1 - s0) * frac
      if (v < -1) v = -1
      else if (v > 1) v = 1
      this.buf[this.filled++] = v < 0 ? v * 0x8000 : v * 0x7fff
      if (this.filled === this.buf.length) {
        this.port.postMessage(this.buf.buffer, [this.buf.buffer])
        this.buf = new Int16Array(this.chunkFrames)
        this.filled = 0
      }
      this.pos += this.step
    }
    this.pos -= ch.length
    return true
  }
}
registerProcessor('${PCM_WORKLET_NAME}', PcmDownsampleProcessor)
`

/** 把内联源码注册进 AudioContext 的 audioWorklet（Blob URL，用后即焚） */
export async function addPcmWorkletModule(
  ctx: BaseAudioContext,
): Promise<void> {
  const blob = new Blob([WORKLET_SOURCE], { type: 'text/javascript' })
  const url = URL.createObjectURL(blob)
  try {
    await ctx.audioWorklet.addModule(url)
  } finally {
    URL.revokeObjectURL(url)
  }
}
