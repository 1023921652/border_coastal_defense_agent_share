// MessagesPanel 四 tab 隔离矩阵组件测试（运维消息隔离）
//
// 覆盖（运维 tab 与用户消息三 tab 互不污染的核心验收点）：
// - 全部 / 未读 / 严重 三 tab：防御性排除 ops（sortedItems 混入 ops 时不渲染）
// - 运维 tab：渲染 sortedOpsItems 专查列表
// - 运维 tab 徽章显示 opsUnreadCount；「全部已读」按钮在运维 tab 不渲染
// - 空态文案四 tab 区分（暂无运维消息）
//
// notifications store 全 mock（getters 经 mocks.state 动态读取）；
// ui store 走真 Pinia（默认 activeView='chat'，仅关闭按钮消费 setView）。
// el-* 组件未注册（vitest 无 auto-import 插件）→ 渲染为未知元素，不影响断言。
import { describe, it, expect, beforeEach, beforeAll, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

// ============ mock：notifications store ============
const mocks = vi.hoisted(() => ({
  state: {
    connected: true,
    unreadCount: 0,
    criticalUnreadCount: 0,
    opsUnreadCount: 0,
    latestId: null as number | null,
    hasMore: false,
    loadingMore: false,
    refreshError: null as string | null,
    sortedItems: [] as any[],
    sortedOpsItems: [] as any[],
  },
  refresh: vi.fn(),
  loadMore: vi.fn(),
  markRead: vi.fn(),
  markAllRead: vi.fn(),
  deleteOne: vi.fn(),
}))

vi.mock('@/modules/notifications/store', () => ({
  useNotificationsStore: () => ({
    get connected() { return mocks.state.connected },
    get unreadCount() { return mocks.state.unreadCount },
    get criticalUnreadCount() { return mocks.state.criticalUnreadCount },
    get opsUnreadCount() { return mocks.state.opsUnreadCount },
    get latestId() { return mocks.state.latestId },
    get hasMore() { return mocks.state.hasMore },
    get loadingMore() { return mocks.state.loadingMore },
    get refreshError() { return mocks.state.refreshError },
    get sortedItems() { return mocks.state.sortedItems },
    get sortedOpsItems() { return mocks.state.sortedOpsItems },
    refresh: mocks.refresh,
    loadMore: mocks.loadMore,
    markRead: mocks.markRead,
    markAllRead: mocks.markAllRead,
    deleteOne: mocks.deleteOne,
  }),
}))

// 必须在 mock 之后导入
import MessagesPanel from '@/modules/notifications/components/MessagesPanel.vue'

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

function makeItem(overrides: Partial<any> = {}): any {
  return {
    id: Math.floor(Math.random() * 100000),
    category: 'document',
    severity: 'info',
    code: 'test.code',
    title: 'test',
    body: null,
    related_type: null,
    related_id: null,
    status: 'unread',
    created_at: new Date().toISOString(),
    read_at: null,
    displayed_at: null,
    ...overrides,
  }
}

function makeOpsItem(overrides: Partial<any> = {}): any {
  return makeItem({ category: 'ops', severity: 'error', code: 'ops.infra.milvus.unavailable', ...overrides })
}

describe('MessagesPanel 四 tab 隔离矩阵', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.state.connected = true
    mocks.state.unreadCount = 0
    mocks.state.criticalUnreadCount = 0
    mocks.state.opsUnreadCount = 0
    mocks.state.latestId = null
    mocks.state.hasMore = false
    mocks.state.loadingMore = false
    mocks.state.refreshError = null
    mocks.state.sortedItems = []
    mocks.state.sortedOpsItems = []
    mocks.refresh.mockReset()
    mocks.loadMore.mockReset()
    mocks.markRead.mockReset()
    mocks.markAllRead.mockReset()
    mocks.deleteOne.mockReset()
  })

  /** tab 索引：0=全部 1=未读 2=严重 3=运维 */
  async function switchTab(wrapper: ReturnType<typeof mount>, idx: number): Promise<void> {
    await wrapper.findAll('.ba-v3-msgs-tabs button')[idx].trigger('click')
    await nextTick()
  }

  it('全部 tab：渲染用户消息，防御性排除混入的 ops 条目', () => {
    mocks.state.sortedItems = [
      makeItem({ id: 2, title: 'user-2' }),
      makeOpsItem({ id: 3, title: 'ops-3' }), // 防御性场景：旧后端混入
      makeItem({ id: 1, title: 'user-1' }),
    ]
    const wrapper = mount(MessagesPanel)
    const titles = wrapper.findAll('.ba-v3-msg-item .ba-v3-msg-title').map((n) => n.text())
    expect(titles).toEqual(['user-2', 'user-1'])
  })

  it('未读 tab：只渲染 unread 且非 ops', async () => {
    mocks.state.sortedItems = [
      makeItem({ id: 1, status: 'unread', title: 'user-unread' }),
      makeItem({ id: 2, status: 'read', title: 'user-read' }),
      makeOpsItem({ id: 3, status: 'unread', title: 'ops-unread' }),
    ]
    const wrapper = mount(MessagesPanel)
    await switchTab(wrapper, 1)
    const titles = wrapper.findAll('.ba-v3-msg-item .ba-v3-msg-title').map((n) => n.text())
    expect(titles).toEqual(['user-unread'])
  })

  it('严重 tab：只渲染 critical 且非 ops', async () => {
    mocks.state.sortedItems = [
      makeItem({ id: 1, severity: 'critical', title: 'user-crit' }),
      makeItem({ id: 2, severity: 'info', title: 'user-info' }),
      makeOpsItem({ id: 3, severity: 'critical', title: 'ops-crit' }), // 运维最低也 error/critical
    ]
    const wrapper = mount(MessagesPanel)
    await switchTab(wrapper, 2)
    const titles = wrapper.findAll('.ba-v3-msg-item .ba-v3-msg-title').map((n) => n.text())
    expect(titles).toEqual(['user-crit'])
  })

  it('运维 tab：渲染 sortedOpsItems 专查列表（用户消息不出现）', async () => {
    mocks.state.sortedItems = [makeItem({ id: 1, title: 'user-1' })]
    mocks.state.sortedOpsItems = [
      makeOpsItem({ id: 90, title: 'milvus-down' }),
      makeOpsItem({ id: 89, title: 'mysql-down' }),
    ]
    const wrapper = mount(MessagesPanel)
    await switchTab(wrapper, 3)
    const titles = wrapper.findAll('.ba-v3-msg-item .ba-v3-msg-title').map((n) => n.text())
    expect(titles).toEqual(['milvus-down', 'mysql-down'])
  })

  it('运维 tab 徽章显示 opsUnreadCount，且「全部已读」按钮不渲染', async () => {
    mocks.state.opsUnreadCount = 2
    const wrapper = mount(MessagesPanel)
    const opsTab = wrapper.findAll('.ba-v3-msgs-tabs button')[3]
    expect(opsTab.text()).toContain('运维')
    expect(opsTab.find('.ba-v3-msg-count').text()).toBe('2')
    // 运维 tab：「全部已读」仅作用于用户消息，不渲染
    await switchTab(wrapper, 3)
    expect(wrapper.find('.ba-v3-msgs-markall').exists()).toBe(false)
    // 用户 tab（全部）：按钮回归
    await switchTab(wrapper, 0)
    expect(wrapper.find('.ba-v3-msgs-markall').exists()).toBe(true)
  })

  it('空态文案：运维 tab 显示「暂无运维消息」', async () => {
    mocks.state.sortedOpsItems = []
    const wrapper = mount(MessagesPanel)
    await switchTab(wrapper, 3)
    expect(wrapper.find('.ba-v3-ws-empty').text()).toContain('暂无运维消息')
  })

  it('运维 tab 条目可标记已读 / 删除（双列表 actions 透传）', async () => {
    mocks.state.sortedOpsItems = [makeOpsItem({ id: 77, status: 'unread' })]
    const wrapper = mount(MessagesPanel)
    await switchTab(wrapper, 3)
    await wrapper.find('.ba-v3-msg-mark').trigger('click')
    expect(mocks.markRead).toHaveBeenCalledWith(77)
    await wrapper.find('.ba-v3-msg-delete').trigger('click')
    expect(mocks.deleteOne).toHaveBeenCalledWith(77)
  })

  it('mount 后主动 refresh 双拉（SSE 丢推的 ops 消息打开面板兜底可见）', async () => {
    mount(MessagesPanel)
    await nextTick()
    expect(mocks.refresh).toHaveBeenCalledTimes(1)
  })
})
