// 通知系统 Pinia store：核心调度
//
// 职责：
// - SSE 生命周期：auth.isAuthed watch（在 Panel.vue 内）触发 connect / disconnect
// - 接收推送：去重 + 插入 list + 按面板开关决定是否弹 ElNotification
// - 乐观更新：markRead / markAllRead / deleteOne 即时响应，失败回滚
// - 高亮管理：latestId 新消息到达时设置，3s 后自动撤销
// - 周期补漏：refreshIncremental 永远跑（connected=60s 兜底 / !connected=15s 积极恢复），
//   对抗 SSE 偶发丢消息（重连窗口、Redis pubsub 无持久化、反代缓冲等）
//
// 三层防御（v2 延迟修复）：
// 1. useNotify POST 成功后立即 _onPush(created) 本地显示（零延迟，SSE 推回时 _seenIds 去重）
// 2. SSE 实时推送（订阅 Redis pubsub notify:{eid}:{uid}）
// 3. refreshIncremental 周期增量拉取（since_id = max(items.id)，最终一致兜底）
//
// Toast 行为（v2 全量持久化 + 严重度分级）：
// - 面板关闭时：弹 ElNotification（top-right，从右→左滑入，多条自上而下堆叠）
// - 面板打开时：仅插入 list + 高亮，不弹 toast（用户已能看到）
// - 普通（info/success）：duration=1000ms 自动淡出
// - 严重（warning/error/critical）：duration=0 手动关闭，onClose → markRead
// - 所有 severity 都落 MySQL（POST /v1/notifications）；DELETE 单条是严重消息唯一清除途径
//
// 运维消息隔离（category='ops'：基础设施异常 + 后端 500）：
// - 双列表：items（用户消息，后端 list 默认排除 ops）/ opsItems（显式 category=ops 专查）
// - 永不弹 toast、不计入铃铛角标、登录 catch-up 不重弹（后端 pending-popups 已排除）
// - _showToast 入口单点拦截 ops——SSE / catch-up / 增量全部路径天然覆盖
// - ops 补漏通道仅两条：SSE 实时 _onPush + 打开消息中心时 MessagesPanel
//   onMounted 主动 refresh() 双拉（refreshIncremental 只补用户消息，后端增量
//   默认排除 ops）——SSE 丢推的运维消息靠打开面板兜底，幂等（refresh 重建 _seenIds）
//
// 弹出记录协议（displayed_at 真相源，修「一次性弹出全部历史通知」bug）：
// - 后端 notifications.displayed_at 记录首次 toast 弹出时间（NULL=未弹过）；
//   toast 弹出 / 面板打开时列表可见均视为已触达 → POST /displayed 批量落库
//   （fire-and-forget，失败仅 warn——幂等重弹优于漏弹，下次登录 catch-up 兜底）
// - NORMAL（info/success）弹过即永不重弹；SEVERE 弹过但未人工处理（status 仍
//   unread）在登录 catch-up（_popPending(true)，每会话一次，limit 5 防轰炸）重新弹出；
//   人工关闭 toast = markRead → status=read → 不再弹
// - 会话级 toast 幂等 _toastedIds：后端 displayed 落库有毫秒级时延，POST 201 即显
//   × 登录 catch-up 查询若跑在上报落库前会双弹同一条——_showToast 以内存集合
//   保证本会话每条至多弹一次；disconnect 清空（SEVERE 跨会话重弹不受影响）
// - refreshIncremental 只弹 displayed_at IS NULL 的新条目（历史弹过的只进列表不弹），
//   修根因：降级循环无 since_id 全量拉回时空 _seenIds 让历史消息全变「新鲜」
// - 登出 _closeAllToasts(true) 抑制 onClose markRead：token 已失效必败；且自动关闭
//   ≠人工处理（保持 unread），下次登录 catch-up 会重新弹出 SEVERE——预期行为
import { defineStore } from 'pinia'
import { ElNotification } from 'element-plus'
import type { NotificationHandle } from 'element-plus'
import {
  listNotifications,
  markRead as markReadApi,
  markAllRead as markAllReadApi,
  deleteNotification as deleteNotificationApi,
  getPendingPopups as getPendingPopupsApi,
  markDisplayed as markDisplayedApi,
} from './api'
import { streamNotifications } from './stream'
import type { NotificationItem, NotificationSeverity } from './types'
import { useUiStore } from '@/core/stores/ui'

const SEVERITY_TO_EP_TYPE: Record<NotificationSeverity, 'success' | 'info' | 'warning' | 'error'> = {
  success: 'success',
  info: 'info',
  warning: 'warning',
  error: 'error',
  critical: 'error',  // critical 也用 EP error type，用 customClass 区分
}

// v2 严重度分级：
// - NORMAL（info/success）：toast 1s 自动淡出
// - SEVERE（warning/error/critical）：toast 手动关闭 + 不被「全部已读」批量清除
const NORMAL_SEVERITIES: ReadonlySet<NotificationSeverity> = new Set(['info', 'success'])
const NORMAL_DURATION_MS = 1000
const SEVERE_DURATION_MS = 0

const HIGHLIGHT_DURATION_MS = 3000

interface State {
  items: NotificationItem[]
  /** 运维消息独立列表（category='ops'：基础设施异常 + 后端 500；与用户消息隔离） */
  opsItems: NotificationItem[]
  connected: boolean
  latestId: number | null
  hasMore: boolean
  loadingMore: boolean
  refreshError: string | null
  // 私有：内部状态（不在 getter 暴露）
  _abort: AbortController | null
  _toasts: Map<number, NotificationHandle>
  _highlightTimer: ReturnType<typeof setTimeout> | null
  _pollTimer: ReturnType<typeof setTimeout> | null
  _seenIds: Set<number>
  /** 登录 catch-up 守卫：每会话只弹一次待弹出集合 */
  _catchupDone: boolean
  /** 会话级 toast 幂等：本会话已弹过 toast 的 id（防 POST 即显 × catch-up 双弹竞态） */
  _toastedIds: Set<number>
  /** 登出关 toast 时抑制 onClose markRead（自动关闭≠人工处理） */
  _suppressCloseMarkRead: boolean
}

export const useNotificationsStore = defineStore('notifications', {
  state: (): State => ({
    items: [],
    opsItems: [],
    connected: false,
    latestId: null,
    hasMore: true,
    loadingMore: false,
    refreshError: null,
    _abort: null,
    _toasts: new Map(),
    _highlightTimer: null,
    _pollTimer: null,
    _seenIds: new Set(),
    _catchupDone: false,
    _toastedIds: new Set(),
    _suppressCloseMarkRead: false,
  }),
  getters: {
    // 用户消息计数（防御性排除 ops：后端 list 已默认排除，items 理论不含——
    // 双保险防旧后端 / 缓存数据混入污染铃铛角标）
    unreadCount: (s) =>
      s.items.filter((n) => n.status === 'unread' && n.category !== 'ops').length,
    criticalUnreadCount: (s) =>
      s.items.filter(
        (n) => n.status === 'unread' && n.severity === 'critical' && n.category !== 'ops',
      ).length,
    /** 运维 tab 专用未读计数（不计入铃铛角标——MessagesToggle 消费 unreadCount） */
    opsUnreadCount: (s) =>
      s.opsItems.filter((n) => n.status === 'unread').length,
    sortedItems: (s) => [...s.items].sort((a, b) => b.id - a.id),
    sortedOpsItems: (s) => [...s.opsItems].sort((a, b) => b.id - a.id),
  },
  actions: {
    // ============ SSE 生命周期 ============
    /** auth.isAuthed true 时建立 SSE 长连接 */
    connect(): void {
      if (this._abort) return
      this._suppressCloseMarkRead = false
      this._abort = streamNotifications({
        onHello: () => {
          this.connected = true
          void this._afterHello()
          this._startRefreshLoop()
        },
        onMessage: (n) => this._onPush(n),
        onError: (e) => {
          this.connected = false
          console.warn('[notifications] SSE error:', e.message)
          // SSE 挂了（信号量 429 / 网络失败，hello 从未到达）也不能丢登录弹出：
          // refreshIncremental 是无 since_id 全量口径，过滤 displayed_at 后不会轰炸
          if (!this._catchupDone) {
            this._catchupDone = true
            void this._popPending(true)
          }
          if (!this._pollTimer) this._startRefreshLoop()
        },
      })
    },

    /** auth.logout / unmount 时立即释放 */
    disconnect(): void {
      this._abort?.abort()
      this._abort = null
      this.connected = false
      this._stopRefreshLoop()
      // suppressMarkRead：token 已失效（登出/401），severe toast 的 onClose markRead
      // 必败刷 console.error；且自动关闭≠人工处理（保持 unread，下次登录重弹）
      this._closeAllToasts(true)
      // 重置守卫：下次登录（新会话）重新执行 catch-up；toast 幂等集合同步清空，
      // 保留 SEVERE「弹过未人工处理跨会话重弹」语义（重弹发生在新会话）
      this._catchupDone = false
      this._toastedIds = new Set()
    },

    // ============ REST ============
    /**
     * 拉取最新 50 条（首屏 / 重连后补漏）。
     * 双拉：用户列表（后端默认排除 ops）+ 运维列表（显式 category=ops），
     * 两个列表的 id 统一进 _seenIds（SSE 推回去重共用一个集合）。
     */
    async refresh(): Promise<void> {
      this.refreshError = null
      try {
        const [res, opsRes] = await Promise.all([
          listNotifications({ limit: 50 }),
          listNotifications({ limit: 50, category: 'ops' }),
        ])
        this.items = res.items
        this.opsItems = opsRes.items
        this.hasMore = res.has_more
        this._seenIds = new Set([...res.items, ...opsRes.items].map((n) => n.id))
        if (this.items.length) {
          this._highlight(this.items[0].id)
        }
      } catch (e) {
        this.refreshError = e instanceof Error ? e.message : 'refresh failed'
        console.error('[notifications] refresh failed:', e)
      }
    },

    /** 加载更多（游标分页） */
    async loadMore(): Promise<void> {
      if (!this.hasMore || this.loadingMore || !this.items.length) return
      this.loadingMore = true
      try {
        const cursor = this.items[this.items.length - 1].id
        const res = await listNotifications({ limit: 50, before_id: cursor })
        // 去重合并
        const fresh = res.items.filter((n) => !this._seenIds.has(n.id))
        for (const n of fresh) this._seenIds.add(n.id)
        this.items.push(...fresh)
        this.hasMore = res.has_more
      } catch (e) {
        console.error('[notifications] loadMore failed:', e)
      } finally {
        this.loadingMore = false
      }
    },

    /**
     * 增量拉取：since_id = max(items.id)，仅返回 id > since_id 的条目。
     *
     * 设计目的：周期性补漏（_startRefreshLoop 调用），对抗 SSE 偶发丢消息：
     * - SSE 重连窗口期 PUBLISH 丢失（Redis pubsub 无持久化）
     * - 反代 / 缓冲层吞消息
     * - event loop 调度阻塞导致协程饿死
     *
     * 与 refresh() 的区别：refresh 是首屏 / 重连全量重建（清空 items + _seenIds）；
     * refreshIncremental 仅追加新条目，不动 has_more / 不调 _highlight（避免历史补漏闪烁）。
     */
    async refreshIncremental(): Promise<void> {
      const sinceId = this.items.length
        ? Math.max(...this.items.map((n) => n.id))
        : null
      try {
        const res = await listNotifications({
          limit: 50,
          since_id: sinceId ?? undefined,
        })
        // API 返回 id DESC（新→旧）；reverse 后按时间顺序 unshift，保证 items 仍是新→旧
        const fresh = res.items
          .filter((n) => !this._seenIds.has(n.id))
          .reverse()
        if (!fresh.length) return
        for (const n of fresh) {
          this._seenIds.add(n.id)
          this.items.unshift(n)
        }
        // 弹出过滤（主 bug 根治点）：仅后端从未记录弹出的（displayed_at IS NULL）才弹
        // toast。降级循环无 since_id 全量拉回 + 空 _seenIds 场景下，历史消息
        // displayed_at 均非空 → 只进列表不弹，不再一次性轰炸
        const toToast = fresh.filter((n) => n.displayed_at == null)
        if (useUiStore().activeView !== 'messages') {
          for (const n of toToast) this._showToast(n)
        }
        // 新 surfaced 条目已触达用户（toast 或打开的面板列表）→ 上报已弹出
        this._reportDisplayed(fresh)
      } catch (e) {
        // 失败仅 console.error，不动 items；下次 tick 自动重试
        console.error('[notifications] refreshIncremental failed:', e)
      }
    },

    /** 单条已读（乐观更新 + 失败回滚）；双列表查找（用户 + 运维） */
    async markRead(id: number): Promise<void> {
      const item = this.items.find((n) => n.id === id)
        ?? this.opsItems.find((n) => n.id === id)
      if (!item || item.status === 'read') return
      const prevStatus = item.status
      const prevReadAt = item.read_at
      // 乐观
      item.status = 'read'
      item.read_at = new Date().toISOString()
      // 关 toast（如有）
      const handle = this._toasts.get(id)
      handle?.close?.()
      this._toasts.delete(id)
      try {
        await markReadApi(id)
      } catch (e) {
        // 回滚
        item.status = prevStatus
        item.read_at = prevReadAt
        console.error('[notifications] markRead failed:', e)
      }
    },

    /**
     * 批量已读（v2 改造：仅 info/success 生效）。
     * 严重消息（warning/error/critical）不被批量清除，必须用户手动 DELETE。
     */
    async markAllRead(): Promise<void> {
      // 仅对普通级别做乐观更新（与后端 WHERE severity IN ('info','success') 一致）
      const targets = this.items.filter(
        (n) => n.status === 'unread' && NORMAL_SEVERITIES.has(n.severity),
      )
      if (!targets.length) return
      const snapshot = targets.map((n) => ({ id: n.id, status: n.status, read_at: n.read_at }))
      // 乐观
      const nowIso = new Date().toISOString()
      targets.forEach((n) => {
        n.status = 'read'
        n.read_at = nowIso
      })
      // 关闭已弹出的普通 toast（严重的不动）
      for (const id of targets.map((n) => n.id)) {
        const h = this._toasts.get(id)
        h?.close?.()
        this._toasts.delete(id)
      }
      try {
        await markAllReadApi()
      } catch (e) {
        // 回滚
        snapshot.forEach((p) => {
          const item = this.items.find((n) => n.id === p.id)
          if (item) {
            item.status = p.status as NotificationItem['status']
            item.read_at = p.read_at
          }
        })
        console.error('[notifications] markAllRead failed:', e)
      }
    },

    /**
     * 单条硬删除（v2 新增）：严重消息的唯一清除途径。
     * 乐观从所属列表（用户 / 运维双列表查找）移除；失败回滚（让用户重试）。
     */
    async deleteOne(id: number): Promise<void> {
      let list = this.items
      let idx = this.items.findIndex((n) => n.id === id)
      if (idx < 0) {
        list = this.opsItems
        idx = this.opsItems.findIndex((n) => n.id === id)
      }
      if (idx < 0) return
      const snapshot = list[idx]
      // 乐观
      list.splice(idx, 1)
      this._seenIds.delete(id)
      // 关闭对应 toast（如有）
      const handle = this._toasts.get(id)
      handle?.close?.()
      this._toasts.delete(id)
      try {
        await deleteNotificationApi(id)
      } catch (e) {
        // 回滚：把行插回原位
        list.splice(idx, 0, snapshot)
        this._seenIds.add(id)
        console.error('[notifications] deleteOne failed:', e)
      }
    },

    // ============ 私有 ============
    /** SSE hello 后首屏序：先全量 refresh 重建 items/_seenIds，再登录 catch-up。 */
    async _afterHello(): Promise<void> {
      await this.refresh()
      if (!this._catchupDone) {
        this._catchupDone = true
        await this._popPending(true)
      }
    },

    /**
     * 登录 catch-up：拉取待弹出集合并弹 toast（displayed_at 真相源）。
     *
     * - includeSevere=true：含 SEVERE 弹过但未人工处理（unread）的重弹；NORMAL 弹过
     *   的后端已过滤（永不重弹）
     * - limit 5：积压更多时只弹最近几条，其余靠消息中心徽章（防 toast 轰炸）
     * - 失败仅 warn：在线增量通道（SSE + refreshIncremental）仍会兜底新消息
     */
    async _popPending(includeSevere: boolean): Promise<void> {
      try {
        const rows = await getPendingPopupsApi({
          include_severe_undismissed: includeSevere,
          limit: 5,
        })
        if (!rows.length) return
        // API 返回 id DESC；reverse 后按时间正序（旧→新）弹，符合阅读直觉
        const panelOpen = useUiStore().activeView === 'messages'
        for (const n of rows.slice().reverse()) {
          // _seenIds 仅用于插入去重（refresh/SSE 已进过列表的不重复插）。
          // 弹 toast 绝不能被它拦截：_afterHello 先 refresh（最近 50 条全进
          // _seenIds，含 SEVERE unread 那条），catch-up 拉回的正是「已在列表
          // 但需重弹」的条目——后端已按 displayed_at/SEVERE+unread 过滤，
          // 这里见到的每一条都该弹
          if (!this._seenIds.has(n.id)) {
            this._seenIds.add(n.id)
            this.items.unshift(n)
          }
          if (!panelOpen) this._showToast(n)
        }
        // 全量上报（含 SSE 已推过但 displayed 未落库的子集，后端幂等；
        // SEVERE 重弹条目 displayed_at 已非空，UPDATE 不命中零副作用）
        this._reportDisplayed(rows)
      } catch (e) {
        console.warn('[notifications] popPending failed:', e)
      }
    },

    /**
     * 批量上报已弹出（fire-and-forget）：乐观置本地 displayed_at + POST /displayed。
     * 失败仅 warn 不重试——本地标记保证本会话不重弹，后端未落库则下次登录幂等重弹
     * （幂等重弹优于漏弹）。
     */
    _reportDisplayed(items: NotificationItem[]): void {
      if (!items.length) return
      const nowIso = new Date().toISOString()
      for (const n of items) n.displayed_at = n.displayed_at ?? nowIso
      void markDisplayedApi(items.map((n) => n.id)).catch((e) => {
        console.warn('[notifications] markDisplayed failed (re-pop next login):', e)
      })
    },

    /** SSE 推送到达：去重 + 按 category 路由双列表 + 高亮 + 可选 toast */
    _onPush(n: NotificationItem): void {
      if (this._seenIds.has(n.id)) return
      this._seenIds.add(n.id)
      // 运维消息：只进运维列表 + 高亮；不弹 toast / 不上报 displayed
      //（运维永不走弹出协议，displayed_at 恒 NULL 保持语义干净）
      if (n.category === 'ops') {
        this.opsItems.unshift(n)
        this._highlight(n.id)
        return
      }
      this.items.unshift(n)
      this._highlight(n.id)
      // 面板关闭时才弹 toast
      if (useUiStore().activeView !== 'messages') {
        this._showToast(n)
      }
      // 上报已弹出（面板打开时列表可见，同样视为已触达）
      this._reportDisplayed([n])
    },

    _highlight(id: number): void {
      this.latestId = id
      if (this._highlightTimer) clearTimeout(this._highlightTimer)
      this._highlightTimer = setTimeout(() => {
        this.latestId = null
        this._highlightTimer = null
      }, HIGHLIGHT_DURATION_MS)
    },

    _showToast(n: NotificationItem): void {
      // 运维消息永不弹 toast（单点拦截：SSE / catch-up / 增量全部路径的唯一漏斗，
      // 与「运维消息不污染用户消息」决策配套——运维只进消息中心运维 tab）
      if (n.category === 'ops') return
      // 会话级幂等：POST 201 即显（_onPush）后 _reportDisplayed 是 fire-and-forget，
      // 若登录 catch-up 的后端查询跑在上报落库之前，同一条会被 pending 拉回——
      // 后端 displayed_at 有毫秒级时延，本会话内以内存集合为准不二弹
      if (this._toastedIds.has(n.id)) return
      this._toastedIds.add(n.id)
      // v2 分级：普通（info/success）1s 自动淡出；严重（warning/error/critical）手动关闭 + onClose 标记已读
      const isSevere = !NORMAL_SEVERITIES.has(n.severity)
      const duration = isSevere ? SEVERE_DURATION_MS : NORMAL_DURATION_MS
      const handle = ElNotification({
        title: n.title,
        message: n.body ?? '',
        type: SEVERITY_TO_EP_TYPE[n.severity],
        position: 'top-right',
        duration,
        customClass: `ba-v3-notif ba-v3-notif-${n.severity}`,
        showClose: true,
        onClose: () => {
          // 严重消息手动关闭 → markRead（DB 标记已读，避免 unread 徽章永远不归零）。
          // 登出路径 _closeAllToasts(true) 抑制：自动关闭≠人工处理，保持 unread
          // 让下次登录 catch-up 重新弹出
          if (isSevere && !this._suppressCloseMarkRead) {
            void this.markRead(n.id)
          }
          this._toasts.delete(n.id)
        },
      })
      this._toasts.set(n.id, handle)
    },

    _closeAllToasts(suppressMarkRead = false): void {
      // suppressMarkRead：登出关全部 toast 时不触发 onClose markRead（token 已失效）。
      // 标志在 connect() 复位；期间用户手动点开新 toast 的关闭不受影响（登出态不会再弹）
      if (suppressMarkRead) this._suppressCloseMarkRead = true
      this._toasts.forEach((h) => {
        try {
          h.close?.()
        } catch {
          // ignore
        }
      })
      this._toasts.clear()
    },

    /**
     * 周期补漏 loop（永远跑，频率分档）：
     * - connected=true → 60s 兜底（SSE 是主通道，60s 是「最终一致」补漏）
     * - connected=false → 15s 积极恢复（对抗 SSE 长时间断连）
     *
     * 用 setTimeout 递归而非 setInterval：每 tick 完成后按当前 connected 状态决定下次延迟，
     * 这样 SSE 状态切换时无需手动重排定时器。
     */
    _startRefreshLoop(): void {
      if (this._pollTimer) return
      const tick = async () => {
        try {
          await this.refreshIncremental()
        } finally {
          // 重排下次：按 connected 状态分档
          const delay = this.connected ? 60_000 : 15_000
          this._pollTimer = setTimeout(tick, delay)
        }
      }
      this._pollTimer = setTimeout(tick, this.connected ? 60_000 : 15_000)
    },

    _stopRefreshLoop(): void {
      if (this._pollTimer) {
        clearTimeout(this._pollTimer)
        this._pollTimer = null
      }
    },
  },
})
