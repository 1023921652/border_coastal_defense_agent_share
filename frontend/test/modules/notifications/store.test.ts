// 通知 store 单元测试
//
// 覆盖：
// - State 初始值（items/connected/_seenIds 等）
// - Getters：unreadCount / criticalUnreadCount / sortedItems
// - _onPush：去重 / 面板开关分支 / 高亮触发
// - markRead：乐观更新 + 失败回滚
// - markAllRead：批量乐观 + 失败回滚
// - refresh：成功加载 + 错误状态写入
// - loadMore：去重合并 + 状态切换
// - 高亮自动撤销（3s 后 latestId = null）
// - fallbackPoll：SSE 断线时启动 30s 轮询
// - connect / disconnect：abort 句柄管理
// - 弹出记录协议（displayed_at 真相源）：_onPush 上报 / refreshIncremental 只弹未弹过的
//   （主 bug 回归）/ _popPending catch-up / 每会话一次守卫 / 登出抑制 markRead
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

// ============ mock 依赖（用 vi.hoisted 让 factory 可引用）============
const mocks = vi.hoisted(() => {
  return {
    listNotifications: vi.fn(),
    markReadApi: vi.fn(),
    markAllReadApi: vi.fn(),
    deleteNotificationApi: vi.fn(),
    getPendingPopupsApi: vi.fn(),
    markDisplayedApi: vi.fn(),
    streamNotifications: vi.fn(),
    elNotification: vi.fn(() => ({ close: vi.fn() })),
    elMessage: { success: vi.fn(), error: vi.fn() },
  }
})

vi.mock('@/modules/notifications/api', () => ({
  listNotifications: (...args: unknown[]) => mocks.listNotifications(...args),
  markRead: (...args: unknown[]) => mocks.markReadApi(...args),
  markAllRead: (...args: unknown[]) => mocks.markAllReadApi(...args),
  deleteNotification: (...args: unknown[]) => mocks.deleteNotificationApi(...args),
  getPendingPopups: (...args: unknown[]) => mocks.getPendingPopupsApi(...args),
  markDisplayed: (...args: unknown[]) => mocks.markDisplayedApi(...args),
}))
vi.mock('@/modules/notifications/stream', () => ({
  streamNotifications: (...args: unknown[]) => mocks.streamNotifications(...args),
}))
vi.mock('element-plus', () => ({
  ElNotification: (...args: unknown[]) => mocks.elNotification(...args),
  ElMessage: mocks.elMessage,
}))

// 必须在 mock 之后导入
import { useNotificationsStore } from '@/modules/notifications/store'
import { useUiStore } from '@/core/stores/ui'

// ============ helpers ============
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

describe('notifications store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.useFakeTimers()
    mocks.listNotifications.mockReset()
    mocks.markReadApi.mockReset()
    mocks.markAllReadApi.mockReset()
    mocks.deleteNotificationApi.mockReset()
    mocks.streamNotifications.mockReset()
    mocks.elNotification.mockReset()
    mocks.elMessage.success.mockReset()
    mocks.elMessage.error.mockReset()
    mocks.getPendingPopupsApi.mockReset()
    mocks.markDisplayedApi.mockReset()
    // 弹出协议默认值：catch-up 空 / 上报成功
    mocks.getPendingPopupsApi.mockResolvedValue([])
    mocks.markDisplayedApi.mockResolvedValue(0)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  // ============ State 初始值 ============
  describe('initial state', () => {
    it('starts empty', () => {
      const s = useNotificationsStore()
      expect(s.items).toEqual([])
      expect(s.connected).toBe(false)
      expect(s.latestId).toBeNull()
      expect(s.hasMore).toBe(true)
      expect(s.loadingMore).toBe(false)
      expect(s.refreshError).toBeNull()
    })
  })

  // ============ Getters ============
  describe('getters', () => {
    it('unreadCount counts only unread', () => {
      const s = useNotificationsStore()
      s.items = [
        makeItem({ id: 1, status: 'unread' }),
        makeItem({ id: 2, status: 'read' }),
        makeItem({ id: 3, status: 'unread' }),
        makeItem({ id: 4, status: 'archived' }),
      ]
      expect(s.unreadCount).toBe(2)
    })

    it('criticalUnreadCount counts only critical + unread', () => {
      const s = useNotificationsStore()
      s.items = [
        makeItem({ id: 1, severity: 'critical', status: 'unread' }),
        makeItem({ id: 2, severity: 'critical', status: 'read' }),
        makeItem({ id: 3, severity: 'info', status: 'unread' }),
        makeItem({ id: 4, severity: 'critical', status: 'unread' }),
      ]
      expect(s.criticalUnreadCount).toBe(2)
    })

    it('sortedItems returns items sorted by id DESC', () => {
      const s = useNotificationsStore()
      s.items = [
        makeItem({ id: 5 }),
        makeItem({ id: 2 }),
        makeItem({ id: 8 }),
        makeItem({ id: 1 }),
      ]
      const ids = s.sortedItems.map((n) => n.id)
      expect(ids).toEqual([8, 5, 2, 1])
    })
  })

  // ============ _onPush：去重 + toast 分支 ============
  describe('_onPush', () => {
    it('appends new item + dedupes by id', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('messages')  // 面板打开，不弹 toast
      const item = makeItem({ id: 100 })
      s._onPush(item)
      s._onPush(item)  // 重复
      expect(s.items.length).toBe(1)
      expect(s.items[0].id).toBe(100)
    })

    it('does not show toast when panel is open', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('messages')
      mocks.elNotification.mockClear()
      s._onPush(makeItem({ id: 1 }))
      expect(mocks.elNotification).not.toHaveBeenCalled()
    })

    it('shows toast when panel is closed', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')  // 非 messages 视为关闭
      s._onPush(makeItem({ id: 2, severity: 'info' }))
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
    })

    it('highlights new item and auto-clears after 3s', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('messages')
      s._onPush(makeItem({ id: 42 }))
      expect(s.latestId).toBe(42)
      // 推进 3s
      vi.advanceTimersByTime(3000)
      expect(s.latestId).toBeNull()
    })

    it('critical toast uses duration=0', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      s._onPush(makeItem({ id: 3, severity: 'critical' }))
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      const arg = mocks.elNotification.mock.calls[0][0]
      expect(arg.duration).toBe(0)
      expect(arg.customClass).toContain('critical')
    })

    it('non-critical toast uses duration=1000 (v2 normal severity fast-fade)', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      s._onPush(makeItem({ id: 4, severity: 'success' }))
      const arg = mocks.elNotification.mock.calls[0][0]
      expect(arg.duration).toBe(1000)
    })
  })

  // ============ refresh ============
  describe('refresh', () => {
    it('loads items and sets seenIds', async () => {
      const s = useNotificationsStore()
      // 后端按 id DESC 排序，items[0] 是最新
      const items = [makeItem({ id: 2 }), makeItem({ id: 1 })]
      mocks.listNotifications.mockResolvedValue({ items, has_more: false })
      await s.refresh()
      expect(s.items).toEqual(items)
      expect(s.hasMore).toBe(false)
      // 高亮 items[0].id（最新一条）
      expect(s.latestId).toBe(2)
    })

    it('writes refreshError on failure', async () => {
      const s = useNotificationsStore()
      mocks.listNotifications.mockRejectedValue(new Error('network down'))
      await s.refresh()
      expect(s.refreshError).toBe('network down')
    })
  })

  // ============ loadMore ============
  describe('loadMore', () => {
    it('appends deduped items', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 10 })]
      // @ts-ignore 私有字段
      s._seenIds = new Set([10])
      s.hasMore = true
      mocks.listNotifications.mockResolvedValue({
        items: [
          makeItem({ id: 10 }),  // 已存在
          makeItem({ id: 9 }),
          makeItem({ id: 8 }),
        ],
        has_more: true,
      })
      await s.loadMore()
      expect(s.items.map((n) => n.id).sort((a, b) => b - a))
        .toEqual([10, 9, 8])
    })

    it('no-op when hasMore=false', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 1 })]
      s.hasMore = false
      await s.loadMore()
      expect(mocks.listNotifications).not.toHaveBeenCalled()
    })

    it('no-op when already loading', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 1 })]
      s.hasMore = true
      s.loadingMore = true
      await s.loadMore()
      expect(mocks.listNotifications).not.toHaveBeenCalled()
    })
  })

  // ============ markRead：乐观更新 + 回滚 ============
  describe('markRead', () => {
    it('optimistic update + API call', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 1, status: 'unread' })]
      mocks.markReadApi.mockResolvedValue(undefined)
      await s.markRead(1)
      expect(s.items[0].status).toBe('read')
      expect(s.items[0].read_at).not.toBeNull()
      expect(mocks.markReadApi).toHaveBeenCalledWith(1)
    })

    it('rolls back on API failure', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 2, status: 'unread', read_at: null })]
      mocks.markReadApi.mockRejectedValue(new Error('500'))
      await s.markRead(2)
      expect(s.items[0].status).toBe('unread')
      expect(s.items[0].read_at).toBeNull()
      // v2: store 内 ElMessage 改为 console.error，不再调 ElMessage
    })

    it('no-op when item not found', async () => {
      const s = useNotificationsStore()
      s.items = []
      await s.markRead(99)
      expect(mocks.markReadApi).not.toHaveBeenCalled()
    })

    it('no-op when already read', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 1, status: 'read' })]
      await s.markRead(1)
      expect(mocks.markReadApi).not.toHaveBeenCalled()
    })
  })

  // ============ markAllRead ============
  describe('markAllRead', () => {
    it('batch optimistic + success message', async () => {
      const s = useNotificationsStore()
      s.items = [
        makeItem({ id: 1, status: 'unread' }),
        makeItem({ id: 2, status: 'unread' }),
        makeItem({ id: 3, status: 'read' }),
      ]
      mocks.markAllReadApi.mockResolvedValue(2)
      await s.markAllRead()
      expect(s.items[0].status).toBe('read')
      expect(s.items[1].status).toBe('read')
      expect(mocks.markAllReadApi).toHaveBeenCalled()
      // v2: store 内 ElMessage 改为 console，不再调 ElMessage.success
    })

    it('rolls back on failure', async () => {
      const s = useNotificationsStore()
      s.items = [
        makeItem({ id: 1, status: 'unread', read_at: null }),
        makeItem({ id: 2, status: 'unread', read_at: null }),
      ]
      mocks.markAllReadApi.mockRejectedValue(new Error('500'))
      await s.markAllRead()
      expect(s.items.every((n) => n.status === 'unread')).toBe(true)
      expect(s.items.every((n) => n.read_at === null)).toBe(true)
      // v2: store 内 ElMessage 改为 console.error，不再调 ElMessage
    })

    it('no-op when no unread items', async () => {
      const s = useNotificationsStore()
      s.items = [makeItem({ id: 1, status: 'read' })]
      await s.markAllRead()
      expect(mocks.markAllReadApi).not.toHaveBeenCalled()
    })
  })

  // ============ connect / disconnect ============
  describe('connect / disconnect', () => {
    it('connect subscribes via streamNotifications', () => {
      const s = useNotificationsStore()
      mocks.streamNotifications.mockReturnValue({ abort: vi.fn() })
      s.connect()
      expect(mocks.streamNotifications).toHaveBeenCalledTimes(1)
    })

    it('connect is idempotent', () => {
      const s = useNotificationsStore()
      mocks.streamNotifications.mockReturnValue({ abort: vi.fn() })
      s.connect()
      s.connect()
      expect(mocks.streamNotifications).toHaveBeenCalledTimes(1)
    })

    it('onHello triggers refresh + sets connected', async () => {
      const s = useNotificationsStore()
      // 捕获 handlers
      let handlers: any
      mocks.streamNotifications.mockImplementation((h) => {
        handlers = h
        return { abort: vi.fn() }
      })
      mocks.listNotifications.mockResolvedValue({ items: [], has_more: false })
      s.connect()
      handlers.onHello()
      expect(s.connected).toBe(true)
    })

    it('onError sets disconnected', () => {
      const s = useNotificationsStore()
      let handlers: any
      mocks.streamNotifications.mockImplementation((h) => {
        handlers = h
        return { abort: vi.fn() }
      })
      s.connect()
      s.connected = true
      handlers.onError(new Error('timeout'))
      expect(s.connected).toBe(false)
    })

    it('disconnect aborts and clears toasts', () => {
      const s = useNotificationsStore()
      const abort = vi.fn()
      mocks.streamNotifications.mockReturnValue({ abort })
      s.connect()
      s.disconnect()
      expect(abort).toHaveBeenCalled()
      expect(s.connected).toBe(false)
      expect(s._abort).toBeNull()
    })
  })

  // ============ fallback poll ============
  describe('fallback poll', () => {
    it('onError starts 30s poll if not already running', async () => {
      const s = useNotificationsStore()
      let handlers: any
      mocks.streamNotifications.mockImplementation((h) => {
        handlers = h
        return { abort: vi.fn() }
      })
      mocks.listNotifications.mockResolvedValue({ items: [], has_more: false })
      s.connect()
      handlers.onError(new Error('disconnected'))
      // @ts-ignore 私有字段
      expect(s._pollTimer).not.toBeNull()
      // 推进 30s 触发 refresh
      vi.advanceTimersByTime(30000)
      // 等异步 refresh 完成
      await vi.runAllTicksAsync?.()
      expect(mocks.listNotifications).toHaveBeenCalled()
    })
  })

  // ============ 弹出记录协议（displayed_at 真相源） ============
  describe('popup protocol (displayed_at)', () => {
    it('_onPush reports displayed + optimistically sets displayed_at', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      s._onPush(makeItem({ id: 10 }))
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([10])
      expect(s.items[0].displayed_at).not.toBeNull()
    })

    it('refreshIncremental only toasts undisplayed items (main bug regression)', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat') // 面板关闭
      s.items = [makeItem({ id: 100 })]
      // @ts-ignore 私有字段
      s._seenIds = new Set([100])
      // 降级循环全量拉回：两条历史已弹过（displayed_at 非空）、一条未弹过
      mocks.listNotifications.mockResolvedValue({
        items: [
          makeItem({ id: 103, displayed_at: '2026-08-01T10:00:00+08:00' }),
          makeItem({ id: 102, displayed_at: null }),
          makeItem({ id: 101, displayed_at: '2026-08-01T09:00:00+08:00' }),
        ],
        has_more: false,
      })
      await s.refreshIncremental()
      // 三条全部进列表（新→旧；100 是预置旧条目）
      expect(s.items.map((n) => n.id)).toEqual([103, 102, 101, 100])
      // 仅未弹过的一条弹 toast（历史弹过的不轰炸）
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      // fresh 全量上报已弹出（幂等，含已弹过的）
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([101, 102, 103])
      // 本地 displayed_at 全部置位（仅本轮 fresh 三条；预置 100 不在范围）
      expect(s.items.filter((n) => n.id > 100).every((n) => n.displayed_at != null))
        .toBe(true)
    })

    it('_popPending toasts oldest→newest and reports all rows', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      // API 返回 id DESC（31 新、30 旧）
      mocks.getPendingPopupsApi.mockResolvedValue([
        makeItem({ id: 31, title: 'msg-31' }),
        makeItem({ id: 30, title: 'msg-30' }),
      ])
      await s._popPending(true)
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledWith({
        include_severe_undismissed: true,
        limit: 5,
      })
      // 弹出顺序旧→新
      expect(mocks.elNotification.mock.calls.map((c) => c[0].title))
        .toEqual(['msg-30', 'msg-31'])
      // items 仍新→旧
      expect(s.items.map((n) => n.id)).toEqual([31, 30])
      // 全量上报（后端幂等）
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([31, 30])
    })

    it('_popPending still toasts rows pre-seeded by refresh (SEVERE 重弹链路)', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      // 模拟 _afterHello 真实时序：refresh 已把 SEVERE unread（displayed 弹过）
      // 拉进列表并塞进 _seenIds —— catch-up 仍必须重弹它
      const severe = makeItem({
        id: 31, severity: 'critical', status: 'unread',
        displayed_at: '2026-08-01T10:00:00+08:00',
      })
      s.items = [severe]
      // @ts-ignore 私有字段
      s._seenIds = new Set([31])
      mocks.getPendingPopupsApi.mockResolvedValue([severe, makeItem({ id: 30 })])
      await s._popPending(true)
      // 31 不重复插入，仅 30 新 unshift 进列表（混合插入是 refresh 失败/超 50 条的
      // 边缘场景；真实时序 catch-up 条目几乎都已在 refresh 拉取范围内）
      expect(s.items.map((n) => n.id)).toEqual([30, 31])
      // 两条都弹 toast（核心断言：SEVERE 未人工处理每次登录重弹）
      expect(mocks.elNotification).toHaveBeenCalledTimes(2)
      // 仍全量上报（幂等）
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([31, 30])
    })

    it('_popPending no toast when panel open (rows visible in list)', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('messages')
      mocks.getPendingPopupsApi.mockResolvedValue([makeItem({ id: 40 })])
      await s._popPending(true)
      expect(mocks.elNotification).not.toHaveBeenCalled()
      expect(s.items.map((n) => n.id)).toEqual([40])
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([40])
    })

    it('_popPending failure only warns (no throw)', async () => {
      const s = useNotificationsStore()
      mocks.getPendingPopupsApi.mockRejectedValue(new Error('network'))
      await expect(s._popPending(true)).resolves.toBeUndefined()
    })
  })

  // ============ catch-up 守卫（每会话一次） ============
  describe('catch-up guard', () => {
    /** 显式 flush 微任务链（fake timers 下 await 链需逐 hop 推进） */
    async function flushAsync(times = 8): Promise<void> {
      for (let i = 0; i < times; i++) await Promise.resolve()
    }

    it('onHello runs catch-up once per session', async () => {
      const s = useNotificationsStore()
      let handlers: any
      mocks.streamNotifications.mockImplementation((h: any) => {
        handlers = h
        return { abort: vi.fn() }
      })
      mocks.listNotifications.mockResolvedValue({ items: [], has_more: false })
      s.connect()
      handlers.onHello()
      await flushAsync()
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledTimes(1)
      // SSE 重连（同会话）不重复 catch-up
      handlers.onHello()
      await flushAsync()
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledTimes(1)
    })

    it('onHello catch-up re-pops SEVERE unread already in list (e2e timing)', async () => {
      // 端到端时序回归：refresh 预填 items/_seenIds 后 catch-up 仍重弹
      // （修复前 _seenIds.has 拦截了 _showToast，SEVERE 重弹永不发生）
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      let handlers: any
      mocks.streamNotifications.mockImplementation((h: any) => {
        handlers = h
        return { abort: vi.fn() }
      })
      const severe = makeItem({
        id: 77, severity: 'critical', status: 'unread',
        displayed_at: '2026-08-01T10:00:00+08:00',
      })
      mocks.listNotifications.mockResolvedValue({ items: [severe], has_more: false })
      mocks.getPendingPopupsApi.mockResolvedValue([severe])
      s.connect()
      handlers.onHello()
      await flushAsync()
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      expect(s.items.map((n) => n.id)).toEqual([77]) // 不重复插入
    })

    it('disconnect resets guard for next login', async () => {
      const s = useNotificationsStore()
      let handlers: any
      mocks.streamNotifications.mockImplementation((h: any) => {
        handlers = h
        return { abort: vi.fn() }
      })
      mocks.listNotifications.mockResolvedValue({ items: [], has_more: false })
      s.connect()
      handlers.onHello()
      await flushAsync()
      s.disconnect()
      handlers.onHello()
      await flushAsync()
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledTimes(2)
    })

    it('onError (hello never arrived) runs degraded catch-up once', async () => {
      const s = useNotificationsStore()
      let handlers: any
      mocks.streamNotifications.mockImplementation((h: any) => {
        handlers = h
        return { abort: vi.fn() }
      })
      s.connect()
      handlers.onError(new Error('429'))
      await flushAsync()
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledWith({
        include_severe_undismissed: true,
        limit: 5,
      })
      handlers.onError(new Error('again'))
      await flushAsync()
      expect(mocks.getPendingPopupsApi).toHaveBeenCalledTimes(1)
    })
  })

  // ============ toast 关闭抑制（登出） ============
  describe('toast close suppression', () => {
    function captureOnClose(): (cb: (opts: any) => void) => void {
      // 返回注册器：mock ElNotification 时抓 opts.onClose
      let closeCb: any = null
      mocks.elNotification.mockImplementation((opts: any) => {
        closeCb = opts.onClose
        return { close: vi.fn() }
      })
      return (cb) => cb(closeCb)
    }

    it('severe toast manual close marks read (人工处理)', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      const reg = captureOnClose()
      s._onPush(makeItem({ id: 5, severity: 'critical' }))
      reg((closeCb) => closeCb())
      expect(mocks.markReadApi).toHaveBeenCalledWith(5)
    })

    it('disconnect suppresses markRead (auto-close ≠ manual, token 失效)', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      const reg = captureOnClose()
      s._onPush(makeItem({ id: 6, severity: 'critical' }))
      s.disconnect()
      reg((closeCb) => closeCb()) // 模拟 EP 关闭动画后触发 onClose
      expect(mocks.markReadApi).not.toHaveBeenCalled()
      // 保持 unread → 下次登录 catch-up 重弹
      expect(s.items[0].status).toBe('unread')
    })
  })

  // ============ 会话级 toast 幂等（_toastedIds，需求十八双弹修复） ============
  describe('session toast idempotency', () => {
    /** 显式 flush 微任务链（fake timers 下 await 链需逐 hop 推进） */
    async function flushAsync(times = 8): Promise<void> {
      for (let i = 0; i < times; i++) await Promise.resolve()
    }

    it('POST 即显 × 登录 catch-up 竞态：displayed 上报未落库也不二弹', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      // ① POST 201 即显：notify-impl 拿到 created 直接喂 _onPush（弹第 1 次），
      //    _reportDisplayed 是 fire-and-forget（mock 异步，模拟尚未落库）
      const item = makeItem({ id: 100, displayed_at: null })
      s._onPush(item)
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      // ② _afterHello 时序：refresh 已把 100 塞进 items/_seenIds
      // @ts-ignore 私有字段
      s._seenIds = new Set([100])
      s.items = [item]
      // ③ 后端 displayed 落库时延窗口内，catch-up 查询拉回同一条（displayed_at 仍 NULL）
      mocks.getPendingPopupsApi.mockResolvedValue([makeItem({ id: 100, displayed_at: null })])
      await s._popPending(true)
      await flushAsync()
      // 核心断言：本会话同一条至多弹一次（旧行为：catch-up 二弹 → 用户看到两个 toast）
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      // items 不重复插入 / 上报仍发出（幂等重报优于漏报）
      expect(s.items.map((n) => n.id)).toEqual([100])
      expect(mocks.markDisplayedApi).toHaveBeenCalledWith([100])
    })

    it('本会话从未弹过的 catch-up 新条目不误伤（仍弹一次）', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      // refresh 已进列表但本会话未弹过（如 SSE 断线期间落库的新消息）
      // @ts-ignore 私有字段
      s._seenIds = new Set([50])
      s.items = [makeItem({ id: 50, displayed_at: null })]
      mocks.getPendingPopupsApi.mockResolvedValue([makeItem({ id: 50, displayed_at: null })])
      await s._popPending(true)
      await flushAsync()
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
    })

    it('SEVERE 跨会话重弹不回归：disconnect 清空幂等集合', async () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat')
      // 会话 A：弹过 severe（未人工关闭，status 保持 unread）
      s._onPush(makeItem({ id: 7, severity: 'critical', status: 'unread' }))
      expect(mocks.elNotification).toHaveBeenCalledTimes(1)
      // 登出 → 新会话（幂等集合重置）
      s.disconnect()
      // 会话 B：catch-up 拉回同一条（SEVERE 弹过未人工处理 → 必须重弹）
      mocks.getPendingPopupsApi.mockResolvedValue([
        makeItem({ id: 7, severity: 'critical', status: 'unread', displayed_at: '2026-08-31T10:00:00+08:00' }),
      ])
      await s._popPending(true)
      await flushAsync()
      expect(mocks.elNotification).toHaveBeenCalledTimes(2)
    })
  })

  // ============ 运维消息隔离（ops category：双列表 + 单点拦截） ============
  describe('ops isolation', () => {
    function makeOpsItem(overrides: Partial<any> = {}): any {
      return makeItem({ category: 'ops', severity: 'error', code: 'ops.infra.milvus.unavailable', ...overrides })
    }

    it('getters: unreadCount / criticalUnreadCount 防御性排除 ops（双保险）', () => {
      const s = useNotificationsStore()
      // 防御性场景：旧后端 / 缓存数据混入，items 理论不含 ops 但 getter 必须排除
      s.items = [
        makeItem({ id: 1, status: 'unread' }),
        makeOpsItem({ id: 2, status: 'unread' }),
        makeOpsItem({ id: 3, severity: 'critical', status: 'unread' }),
      ]
      expect(s.unreadCount).toBe(1)
      expect(s.criticalUnreadCount).toBe(0)
    })

    it('getters: opsUnreadCount 只计运维列表', () => {
      const s = useNotificationsStore()
      s.opsItems = [
        makeOpsItem({ id: 10, status: 'unread' }),
        makeOpsItem({ id: 11, status: 'read' }),
        makeOpsItem({ id: 12, status: 'unread' }),
      ]
      expect(s.opsUnreadCount).toBe(2)
    })

    it('getters: sortedOpsItems 按 id DESC', () => {
      const s = useNotificationsStore()
      s.opsItems = [makeOpsItem({ id: 3 }), makeOpsItem({ id: 9 }), makeOpsItem({ id: 5 })]
      expect(s.sortedOpsItems.map((n) => n.id)).toEqual([9, 5, 3])
    })

    it('_onPush 按 category 路由双列表：ops 只进 opsItems + 高亮，不进 items', () => {
      const s = useNotificationsStore()
      s._onPush(makeOpsItem({ id: 500 }))
      expect(s.opsItems.map((n) => n.id)).toEqual([500])
      expect(s.items).toEqual([])
      expect(s.latestId).toBe(500)
    })

    it('_onPush ops 永不弹 toast（面板关闭也不弹）', () => {
      const s = useNotificationsStore()
      const ui = useUiStore()
      ui.setView('chat') // 面板关闭——用户消息会弹，运维不能弹
      s._onPush(makeOpsItem({ id: 501 }))
      expect(mocks.elNotification).not.toHaveBeenCalled()
    })

    it('_onPush ops 不上报 displayed（运维永不走弹出协议，displayed_at 恒 NULL）', () => {
      const s = useNotificationsStore()
      s._onPush(makeOpsItem({ id: 502 }))
      expect(mocks.markDisplayedApi).not.toHaveBeenCalled()
      expect(s.opsItems[0].displayed_at).toBeNull()
    })

    it('_showToast 单点拦截 ops（唯一漏斗，覆盖 SSE / catch-up / 增量全部路径）', () => {
      const s = useNotificationsStore()
      // 即便上游误调 _showToast（如 catch-up 混入），入口首行也必须拦截
      s._showToast(makeOpsItem({ id: 503 }))
      expect(mocks.elNotification).not.toHaveBeenCalled()
    })

    it('refresh 双拉：用户列表 + ops 专查分进双列表，_seenIds 统一去重', async () => {
      const s = useNotificationsStore()
      mocks.listNotifications.mockImplementation((params: any) =>
        params?.category === 'ops'
          ? { items: [makeOpsItem({ id: 900 })], has_more: false }
          : { items: [makeItem({ id: 100 })], has_more: true },
      )
      await s.refresh()
      expect(s.items.map((n) => n.id)).toEqual([100])
      expect(s.opsItems.map((n) => n.id)).toEqual([900])
      expect(s.hasMore).toBe(true) // 以用户列表分页为准
      expect(mocks.listNotifications).toHaveBeenNthCalledWith(2, { limit: 50, category: 'ops' })
      // SSE 推回同 id（任一列表）被 _seenIds 去重
      s._onPush(makeItem({ id: 100 }))
      s._onPush(makeOpsItem({ id: 900 }))
      expect(s.items.length).toBe(1)
      expect(s.opsItems.length).toBe(1)
    })

    it('markRead 命中 opsItems（双列表查找）', async () => {
      const s = useNotificationsStore()
      s.opsItems = [makeOpsItem({ id: 20, status: 'unread' })]
      mocks.markReadApi.mockResolvedValue(undefined)
      await s.markRead(20)
      expect(s.opsItems[0].status).toBe('read')
      expect(mocks.markReadApi).toHaveBeenCalledWith(20)
    })

    it('deleteOne 命中 opsItems（从运维列表移除）', async () => {
      const s = useNotificationsStore()
      s.opsItems = [makeOpsItem({ id: 21 })]
      mocks.deleteNotificationApi.mockResolvedValue(undefined)
      await s.deleteOne(21)
      expect(s.opsItems).toEqual([])
      expect(mocks.deleteNotificationApi).toHaveBeenCalledWith(21)
    })

    it('deleteOne ops 条目失败回滚到运维列表原位', async () => {
      const s = useNotificationsStore()
      s.opsItems = [makeOpsItem({ id: 22 }), makeOpsItem({ id: 23 })]
      mocks.deleteNotificationApi.mockRejectedValue(new Error('500'))
      await s.deleteOne(22)
      expect(s.opsItems.map((n) => n.id)).toEqual([22, 23])
    })
  })
})
