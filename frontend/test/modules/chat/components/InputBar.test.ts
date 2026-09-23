// InputBar 组件测试（微信桌面端风格改版）
//
// 覆盖：
// - 布局结构：多行 textarea 主体在上 + 底部工具行（3 图标靠左 + 发送按钮最右）+ 顶部拖拽手柄
// - 高度拖拽：pointerdown/move/up 主链 / clamp 边界 / pointercancel 中断清理 / 非主键忽略
// - 键盘调整高度（ArrowUp/End/Home，a11y）
// - Enter 发送 / Shift+Enter 不发送（原生换行）
// - 发送按钮 disabled 边界：isProcessing 时空文本仍可点（停止语义修复）
// - isProcessing 渲染停止图标
// - 实时语音：按钮二态 / 打字互斥 / 字幕条（徽标+partial）/ 语音活跃时输入禁用
import { describe, it, expect, beforeEach, beforeAll, vi } from 'vitest'
import { mount } from '@vue/test-utils'

// ============ mock 依赖（store / composables / notify 全 mock，无 pinia / 无浏览器 API 依赖） ============
const mocks = vi.hoisted(() => ({
  isProcessing: false,
  isVoiceActive: false,
  voiceStatus: 'idle' as string,
  voicePartialText: '',
  sendStream: vi.fn(async () => {}),
  abort: vi.fn(),
  startVoiceSession: vi.fn(async () => {}),
  stopVoiceSession: vi.fn(),
}))

vi.mock('@/modules/chat/store', () => ({
  useChatStore: () => ({
    // getter：mount 时求值一次，用例先设 mocks.* 再 mount
    get isProcessing() {
      return mocks.isProcessing
    },
    get isVoiceActive() {
      return mocks.isVoiceActive
    },
    get voiceStatus() {
      return mocks.voiceStatus
    },
    get voicePartialText() {
      return mocks.voicePartialText
    },
    sendStream: mocks.sendStream,
    abort: mocks.abort,
    startVoiceSession: mocks.startVoiceSession,
    stopVoiceSession: mocks.stopVoiceSession,
  }),
}))

vi.mock('@/modules/chat/composables/useScreenshot', () => ({
  shouldTriggerScreenshot: () => false,
  captureVisibleViewport: vi.fn(async () => null),
}))

vi.mock('@/core/notify', () => ({
  useNotify: () => ({ success: vi.fn(), warning: vi.fn(), error: vi.fn() }),
}))

// 必须在 mock 之后导入
import InputBar from '@/modules/chat/components/InputBar.vue'
import { nextTick } from 'vue'

// ============ helpers ============
// jsdom 无布局：offsetHeight 恒 0，stub 为可控起点高度
function stubHeight(wrapper: ReturnType<typeof mount>, value: number) {
  Object.defineProperty(wrapper.element, 'offsetHeight', { value, configurable: true })
}

beforeAll(() => {
  // jsdom 未实现 Pointer Capture API：stub 为空（??= 保留未来真实实现）
  ;(Element.prototype as any).setPointerCapture ??= () => {}
  ;(Element.prototype as any).releasePointerCapture ??= () => {}
})

beforeEach(() => {
  mocks.isProcessing = false
  mocks.isVoiceActive = false
  mocks.voiceStatus = 'idle'
  mocks.voicePartialText = ''
  mocks.sendStream.mockClear()
  mocks.abort.mockClear()
  mocks.startVoiceSession.mockClear()
  mocks.stopVoiceSession.mockClear()
})

// ============ 布局结构（微信风格） ============
describe('布局结构', () => {
  it('底部工具行：3 个工具图标 + 发送按钮位于最右（输入区右下角）', () => {
    const w = mount(InputBar)
    const toolbar = w.find('.ba-v3-input-toolbar')
    expect(toolbar.exists()).toBe(true)
    expect(toolbar.findAll('.ba-v3-btn-icon')).toHaveLength(3)
    const btns = toolbar.findAll('button')
    expect(btns).toHaveLength(4)
    expect(btns[3].classes()).toContain('ba-v3-btn-send')
  })

  it('多行 textarea 主体位于工具行上方（占满输入区宽度）', () => {
    const w = mount(InputBar)
    const ta = w.element.querySelector('.ba-v3-input')!
    const toolbar = w.element.querySelector('.ba-v3-input-toolbar')!
    expect(ta.tagName).toBe('TEXTAREA')
    expect(
      ta.compareDocumentPosition(toolbar) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })

  it('顶部渲染拖拽手柄（separator 语义可键盘访问）', () => {
    const w = mount(InputBar)
    const handle = w.find('.ba-v3-resize-handle')
    expect(handle.exists()).toBe(true)
    expect(handle.attributes('role')).toBe('separator')
    expect(handle.attributes('aria-label')).toBe('调整输入区高度')
    expect(handle.attributes('tabindex')).toBe('0')
  })
})

// ============ 高度拖拽 ============
describe('高度拖拽', () => {
  it('向上拖增高：start(h=200, y=300) → move(y=200) = 300px', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('pointerdown', { button: 0, clientY: 300, pointerId: 1 })
    await handle.trigger('pointermove', { clientY: 200, pointerId: 1 })
    expect(w.element.style.height).toBe('300px')
  })

  it('向下拖收缩', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('pointerdown', { button: 0, clientY: 300, pointerId: 1 })
    await handle.trigger('pointermove', { clientY: 400, pointerId: 1 })
    expect(w.element.style.height).toBe('128px')
  })

  it('clamp：上限 320 / 下限 128', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('pointerdown', { button: 0, clientY: 300, pointerId: 1 })
    await handle.trigger('pointermove', { clientY: -9999, pointerId: 1 })
    expect(w.element.style.height).toBe('320px')
    await handle.trigger('pointermove', { clientY: 99999, pointerId: 1 })
    expect(w.element.style.height).toBe('128px')
  })

  it('pointercancel 中断后 pointermove 不再改高度', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('pointerdown', { button: 0, clientY: 300, pointerId: 1 })
    await handle.trigger('pointercancel', { pointerId: 1 })
    await handle.trigger('pointermove', { clientY: 0, pointerId: 1 })
    expect(w.element.style.height).toBe('')
  })

  it('非主键 pointerdown（右键）不进入拖拽', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('pointerdown', { button: 2, clientY: 300, pointerId: 1 })
    await handle.trigger('pointermove', { clientY: 100, pointerId: 1 })
    expect(w.element.style.height).toBe('')
  })

  it('键盘 ArrowUp/End/Home 调整并 clamp', async () => {
    const w = mount(InputBar)
    stubHeight(w, 200)
    const handle = w.find('.ba-v3-resize-handle')
    await handle.trigger('keydown', { key: 'ArrowUp' })
    expect(w.element.style.height).toBe('216px')
    await handle.trigger('keydown', { key: 'End' })
    expect(w.element.style.height).toBe('320px')
    await handle.trigger('keydown', { key: 'Home' })
    expect(w.element.style.height).toBe('128px')
  })
})

// ============ 发送行为 ============
describe('发送行为', () => {
  it('Enter 发送：sendStream 收到文本、输入框清空', async () => {
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('hello')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(mocks.sendStream).toHaveBeenCalledWith('hello', [])
    expect((ta.element as HTMLTextAreaElement).value).toBe('')
  })

  it('Shift+Enter 不触发发送（原生换行）', async () => {
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('hello')
    await ta.trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(mocks.sendStream).not.toHaveBeenCalled()
  })

  it('空文本非处理中：发送按钮 disabled', () => {
    const w = mount(InputBar)
    expect(w.find('.ba-v3-btn-send').attributes('disabled')).toBeDefined()
  })

  it('正常态：胶囊文字按钮「发送」，无图标 svg', () => {
    const w = mount(InputBar)
    const send = w.find('.ba-v3-btn-send')
    expect(send.text()).toBe('发送')
    expect(send.find('svg').exists()).toBe(false)
  })

  it('空文本 + isProcessing：按钮可点（停止语义）且渲染停止图标与「停止」文字', () => {
    mocks.isProcessing = true
    const w = mount(InputBar)
    expect(w.find('.ba-v3-btn-send').attributes('disabled')).toBeUndefined()
    expect(w.find('.ba-v3-btn-send .ba-v3-icon-square').exists()).toBe(true)
    expect(w.find('.ba-v3-btn-send').text()).toContain('停止')
  })
})

// ============ 实时语音会话（按钮二态 + 字幕条 + 输入禁用） ============
describe('实时语音会话', () => {
  it('语音按钮二态：idle 点击调 startVoiceSession / 活跃点击调 stopVoiceSession', async () => {
    const w = mount(InputBar)
    const btn = w.find('.ba-v3-btn-voice')
    await btn.trigger('click')
    expect(mocks.startVoiceSession).toHaveBeenCalledTimes(1)
    expect(mocks.stopVoiceSession).not.toHaveBeenCalled()

    mocks.isVoiceActive = true
    mocks.voiceStatus = 'listening'
    const w2 = mount(InputBar)
    await w2.find('.ba-v3-btn-voice').trigger('click')
    expect(mocks.stopVoiceSession).toHaveBeenCalledTimes(1)
    expect(mocks.startVoiceSession).toHaveBeenCalledTimes(1)
  })

  it('打字进行中点语音按钮不开启', async () => {
    mocks.isProcessing = true
    const w = mount(InputBar)
    await w.find('.ba-v3-btn-voice').trigger('click')
    expect(mocks.startVoiceSession).not.toHaveBeenCalled()
  })

  it('语音活跃时：渲染字幕条（状态徽标 + partial 文本），textarea 与发送按钮禁用', () => {
    mocks.isVoiceActive = true
    mocks.voiceStatus = 'listening'
    mocks.voicePartialText = '今天天气'
    const w = mount(InputBar)
    const strip = w.find('.ba-v3-voice-strip')
    expect(strip.exists()).toBe(true)
    expect(strip.find('.ba-v3-voice-badge').attributes('data-state')).toBe('listening')
    expect(strip.text()).toContain('聆听中')
    expect(strip.text()).toContain('今天天气')
    expect(w.find('.ba-v3-input').attributes('disabled')).toBeDefined()
    expect(w.find('.ba-v3-btn-send').attributes('disabled')).toBeDefined()
  })

  it('状态徽标映射：thinking→◐/思考中，speaking→▶/播报中', () => {
    mocks.isVoiceActive = true
    mocks.voiceStatus = 'thinking'
    let w = mount(InputBar)
    expect(w.find('.ba-v3-voice-badge').text()).toBe('◐')
    expect(w.find('.ba-v3-voice-strip').text()).toContain('思考中')
    w.unmount()

    mocks.voiceStatus = 'speaking'
    w = mount(InputBar)
    expect(w.find('.ba-v3-voice-badge').text()).toBe('▶')
    expect(w.find('.ba-v3-voice-strip').text()).toContain('播报中')
  })

  it('无 partial 文本时字幕条显示占位「请说话…」', () => {
    mocks.isVoiceActive = true
    mocks.voiceStatus = 'listening'
    const w = mount(InputBar)
    expect(w.find('.ba-v3-voice-strip').text()).toContain('请说话…')
  })

  it('语音活跃时 Enter 不触发发送', async () => {
    mocks.isVoiceActive = true
    mocks.voiceStatus = 'listening'
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('hello')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(mocks.sendStream).not.toHaveBeenCalled()
  })
})

// ============ IME 守卫（中文输入法选词确认不误发） ============
// isComposing 是 KeyboardEventInit 原生字段，trigger 直接透传给构造器；
// keyCode 非 init 字段（已废弃），须 dispatchEvent + defineProperty 注入
describe('IME 守卫', () => {
  it('isComposing=true 的 Enter 不发送（输入法选词确认）', async () => {
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('你好')
    await ta.trigger('keydown', { key: 'Enter', isComposing: true })
    expect(mocks.sendStream).not.toHaveBeenCalled()
    expect((ta.element as HTMLTextAreaElement).value).toBe('你好')
  })

  it('keyCode=229 的 Enter 不发送（部分 IME 不设 isComposing 的兜底）', async () => {
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('你好')
    const ev = new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    })
    Object.defineProperty(ev, 'keyCode', { value: 229 })
    ta.element.dispatchEvent(ev)
    await nextTick()
    expect(mocks.sendStream).not.toHaveBeenCalled()
  })

  it('isComposing=true 的 ↑ 不触发历史召回（IME 拼写中方向键不劫持）', async () => {
    const w = mount(InputBar)
    const ta = w.find('.ba-v3-input')
    await ta.setValue('第一条')
    await ta.trigger('keydown', { key: 'Enter' })
    await ta.setValue('')
    await ta.trigger('keydown', { key: 'ArrowUp', isComposing: true })
    expect((ta.element as HTMLTextAreaElement).value).toBe('')
  })
})

// ============ 历史召回（空输入 ↑ 召回已发送消息，shell 式翻阅） ============
describe('历史召回', () => {
  async function send(w: ReturnType<typeof mount>, content: string) {
    const ta = w.find('.ba-v3-input')
    await ta.setValue(content)
    await ta.trigger('keydown', { key: 'Enter' })
  }

  function inputOf(w: ReturnType<typeof mount>): HTMLTextAreaElement {
    return w.find('.ba-v3-input').element as HTMLTextAreaElement
  }

  it('空输入 ↑ 召回最近一条已发送消息', async () => {
    const w = mount(InputBar)
    await send(w, '第一条')
    await send(w, '第二条')
    const ta = w.find('.ba-v3-input')
    expect(inputOf(w).value).toBe('')
    await ta.trigger('keydown', { key: 'ArrowUp' })
    expect(inputOf(w).value).toBe('第二条')
  })

  it('连续 ↑ 向旧翻，到最旧停住；↓ 向新翻，越过最新退出召回态并清空', async () => {
    const w = mount(InputBar)
    await send(w, '一')
    await send(w, '二')
    await send(w, '三')
    const ta = w.find('.ba-v3-input')
    await ta.trigger('keydown', { key: 'ArrowUp' })
    expect(inputOf(w).value).toBe('三')
    await ta.trigger('keydown', { key: 'ArrowUp' })
    expect(inputOf(w).value).toBe('二')
    await ta.trigger('keydown', { key: 'ArrowUp' })
    expect(inputOf(w).value).toBe('一')
    await ta.trigger('keydown', { key: 'ArrowUp' }) // 已到最旧：停住
    expect(inputOf(w).value).toBe('一')
    await ta.trigger('keydown', { key: 'ArrowDown' })
    expect(inputOf(w).value).toBe('二')
    await ta.trigger('keydown', { key: 'ArrowDown' })
    expect(inputOf(w).value).toBe('三')
    await ta.trigger('keydown', { key: 'ArrowDown' }) // 越过最新：清空退出
    expect(inputOf(w).value).toBe('')
    await ta.trigger('keydown', { key: 'ArrowDown' }) // 已退出召回态：no-op
    expect(inputOf(w).value).toBe('')
  })

  it('非空输入 ↑ 不劫持光标移动（不 preventDefault、内容不变）', async () => {
    const w = mount(InputBar)
    await send(w, '第一条')
    const ta = w.find('.ba-v3-input')
    await ta.setValue('正在输入')
    const ev = new KeyboardEvent('keydown', {
      key: 'ArrowUp',
      bubbles: true,
      cancelable: true,
    })
    ta.element.dispatchEvent(ev)
    await nextTick()
    expect(ev.defaultPrevented).toBe(false)
    expect(inputOf(w).value).toBe('正在输入')
  })

  it('召回态下手动编辑即退出：随后 ↓ 不清空输入', async () => {
    const w = mount(InputBar)
    await send(w, '第一条')
    await send(w, '第二条')
    const ta = w.find('.ba-v3-input')
    await ta.trigger('keydown', { key: 'ArrowUp' }) // 召回「第二条」
    expect(inputOf(w).value).toBe('第二条')
    await ta.setValue('第二条-改') // @input 重置召回游标
    await ta.trigger('keydown', { key: 'ArrowDown' })
    expect(inputOf(w).value).toBe('第二条-改')
  })
})
