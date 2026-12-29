// MessageList 组件测试：流式结束定位到本轮回答起始位置
//
// 覆盖：
// - 正常结束：streamingIndex ≥0 → -1 且 sticky 时，scrollIntoView({behavior:'smooth',
//   block:'start'}) 定位到本轮 assistant 消息元素（data-msg-id 锚）
// - 用户上滚不劫持：流式期间手动上滚（sticky=false）→ 结束不定位
// - abort-空占位已移除：消息先被 splice → 结束取不到消息 no-op，不抛错
//
// 环境要点：store mock 须 reactive（watch 需要响应式触发）；jsdom 无滚动几何，
// defineProperty 注入 scrollHeight/clientHeight + dispatch scroll 控制 sticky；
// scrollIntoView / scrollTo jsdom 均未实现，统一 stub。
import { describe, it, expect, beforeEach, afterEach, beforeAll, afterAll, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, reactive } from 'vue'
import type { ChatMessage } from '@/modules/chat/types'

const mocks = vi.hoisted(() => ({
  store: null as unknown as Record<string, unknown>,
}))
vi.mock('@/modules/chat/store', () => ({
  useChatStore: () => mocks.store,
}))
vi.mock('@/core/keyboard', () => ({
  registerShortcut: vi.fn(() => () => {}),
}))

// 必须在 mock 之后导入
import MessageList from '@/modules/chat/components/MessageList.vue'

// 轻量 MessageItem stub：只渲染 data-msg-id 锚（真实组件拉 markdown/hljs 链路过重）。
// 渲染函数而非 template 字符串，避免依赖运行时模板编译器
const MessageItemStub = defineComponent({
  name: 'MessageItem',
  props: { msg: { type: Object, required: true } },
  setup(props) {
    const m = props.msg as ChatMessage
    return () =>
      h(
        'div',
        { 'data-msg-id': String(m.id ?? m.message_uuid ?? '') },
        m.content ?? '',
      )
  },
})

// jsdom 缺 CSS.escape 时的兜底（测试 id 均为字母数字+连字符，简化实现即可）
beforeAll(() => {
  const g = globalThis as { CSS?: { escape?: (s: string) => string } }
  if (!g.CSS || typeof g.CSS.escape !== 'function') {
    g.CSS = { ...(g.CSS ?? {}), escape: (s: string) => s.replace(/[^a-zA-Z0-9_-]/g, (c) => `\\${c}`) }
  }
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.scrollTo = vi.fn()
})
afterAll(() => {
  delete (Element.prototype as Partial<Element>).scrollIntoView
  delete (Element.prototype as Partial<Element>).scrollTo
})

const scrollIntoView = () => Element.prototype.scrollIntoView as ReturnType<typeof vi.fn>

let host: HTMLDivElement
let wrapper: ReturnType<typeof mount>

function userMsg(): ChatMessage {
  return { id: 'local-u1', role: 'user', content: '现在有哪些目标', ts: Date.now(), status: 'synced' }
}
function assistantMsg(): ChatMessage {
  return { id: 'local-a1', role: 'assistant', content: '回答正文', ts: Date.now(), status: 'streaming' }
}

/** 建容器 + reactive store + mount（attachTo 容器，MessageList onMounted 靠 document 查询它） */
function setupStore(messages: ChatMessage[], streamingIndex: number) {
  mocks.store = reactive({
    isLoadingOlder: false,
    hasMore: false,
    sessionInitialized: true,
    highlightedMessageId: null,
    selectionMode: false,
    exitSelection: vi.fn(),
    loadOlderPage: vi.fn(async () => {}),
    messages,
    streamingIndex,
  })
  host = document.createElement('div')
  host.className = 'ba-v3-messages'
  document.body.appendChild(host)
  wrapper = mount(MessageList, {
    attachTo: host,
    global: { stubs: { MessageItem: MessageItemStub } },
  })
}

/** 注入远离底部的几何并触发 scroll，把 sticky 翻 false（模拟用户上滚翻历史） */
function scrollAwayFromBottom() {
  Object.defineProperty(host, 'scrollHeight', { value: 2000, configurable: true })
  Object.defineProperty(host, 'clientHeight', { value: 600, configurable: true })
  host.scrollTop = 100 // 距底 1300px > 80 阈值
  host.dispatchEvent(new Event('scroll'))
}

/** 结束一轮流式（store 各收尾路径的公共终态：streamingIndex → -1） */
async function endStream() {
  ;(mocks.store as { streamingIndex: number }).streamingIndex = -1
  await nextTick()
  await nextTick() // 定位在 watch 回调的 nextTick 内，双等确保执行
}

beforeEach(() => {
  scrollIntoView().mockClear()
  Element.prototype.scrollTo = vi.fn() // 重置（messages.length watch 的贴底也会调）
})

afterEach(() => {
  wrapper?.unmount()
  host?.remove()
  mocks.store = null as unknown as Record<string, unknown>
})

describe('流式结束定位到本轮回答起始位置', () => {
  it('sticky 时定位到本轮 assistant 消息顶部（smooth + start）', async () => {
    setupStore([userMsg(), assistantMsg()], 1)
    expect(scrollIntoView()).not.toHaveBeenCalled()

    await endStream()

    expect(scrollIntoView()).toHaveBeenCalledTimes(1)
    expect(scrollIntoView()).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' })
    const target = scrollIntoView().mock.contexts[0] as HTMLElement
    expect(target.getAttribute('data-msg-id')).toBe('local-a1')
  })

  it('用户已上滚（sticky=false）：结束不劫持滚动', async () => {
    setupStore([userMsg(), assistantMsg()], 1)
    scrollAwayFromBottom()

    await endStream()

    expect(scrollIntoView()).not.toHaveBeenCalled()
  })

  it('abort-空占位已被移除：取不到消息 no-op，不抛错', async () => {
    setupStore([userMsg(), assistantMsg()], 1)
    // 复刻 store abort-空占位收尾：catch 内 splice 移除，finally 置 -1
    ;(mocks.store as { messages: ChatMessage[] }).messages.splice(1)

    await endStream()

    expect(scrollIntoView()).not.toHaveBeenCalled()
  })
})
