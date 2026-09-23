// 通知域协议类型（与后端 app.chat.notifications.routes.py 一一对应）
export type NotificationSeverity = 'info' | 'success' | 'warning' | 'error' | 'critical'
export type NotificationCategory = 'auth' | 'workspace' | 'chat' | 'document' | 'system' | 'ops'
/**
 * 客户端可发起的 category（POST /v1/notifications 白名单）。
 * 后端 NotificationClientCreate 刻意不含 'ops'——运维消息仅后端内部广播
 * （基础设施异常 + 500），防客户端伪造污染运维 tab。
 */
export type ClientNotificationCategory = Exclude<NotificationCategory, 'ops'>
export type NotificationStatus = 'unread' | 'read' | 'archived'

export interface NotificationItem {
  id: number
  category: NotificationCategory
  severity: NotificationSeverity
  code: string
  title: string
  body: string | null
  related_type: string | null
  related_id: number | null
  status: NotificationStatus
  created_at: string  // ISO 8601 with +08:00（BjDatetime 序列化）
  read_at: string | null
  /** 首次 toast 弹出时间（后端真相源）；NULL=从未弹出过 */
  displayed_at: string | null
}

export interface ListParams {
  only_unread?: boolean
  category?: NotificationCategory
  severity?: NotificationSeverity
  limit?: number
  before_id?: number
  /** 增量拉取游标：仅返回 id > since_id 的条目；与 before_id 不共存 */
  since_id?: number
}

export interface ListResult {
  items: NotificationItem[]
  has_more: boolean
  next_before_id: number | null
}

/** 待弹出集合查询参数（GET /v1/notifications/pending-popups） */
export interface PendingPopupsParams {
  /**
   * 追加 SEVERE（warning/error/critical）弹过但未人工处理（unread）的条目。
   * 登录 catch-up 传 true（严重消息人工未关闭 → 重新弹出）；在线增量不传。
   */
  include_severe_undismissed?: boolean
  /** 单次上限（后端 clamp [1,20]，默认 5）——防积压场景 toast 轰炸 */
  limit?: number
}

/**
 * 客户端发起一个通知（v2 全量持久化）。
 *
 * - eid/uid 由后端 ctx 注入（不可伪造）
 * - 所有 severity 都落 MySQL；warning+ 走 SSE 推回 + 需手动关闭
 * - 限流 rate_limit_notif_create_per_min（默认 60/min）
 */
export interface CreateNotificationBody {
  category: ClientNotificationCategory
  severity: NotificationSeverity
  code: string
  title: string
  body?: string | null
  related_type?: string | null
  related_id?: number | null
}
