// 通知系统 REST 端点（SSE 流式端点见本模块 stream.ts）
import { getClient } from '@/core/http/client'
import type {
  CreateNotificationBody,
  ListParams,
  ListResult,
  NotificationItem,
  PendingPopupsParams,
} from './types'

/**
 * 列表（游标分页）。
 * - before_id：向后翻页（加载更多历史），id < before_id
 * - since_id：向前增量（周期补漏），id > since_id；与 before_id 不共存
 * 首次（无 items）两者都不传，拉最新 limit 条。
 */
export async function listNotifications(params: ListParams = {}): Promise<ListResult> {
  const client = getClient()
  const query: Record<string, string | number | boolean> = {}
  if (params.only_unread) query.only_unread = true
  if (params.category) query.category = params.category
  if (params.severity) query.severity = params.severity
  if (params.limit != null) query.limit = params.limit
  if (params.before_id != null) query.before_id = params.before_id
  if (params.since_id != null) query.since_id = params.since_id
  const resp = await client.get<ListResult>('/v1/notifications', { params: query })
  return resp.data
}

/** 未读计数（徽章用，轻量）。 */
export async function getUnreadCount(): Promise<number> {
  const client = getClient()
  const resp = await client.get<{ unread: number }>('/v1/notifications/unread-count')
  return resp.data.unread
}

/** 单条已读。跨租户/不存在返 404，调用方按需处理。 */
export async function markRead(id: number): Promise<void> {
  const client = getClient()
  await client.post(`/v1/notifications/${id}/read`, null, {
    // 204 No Content：axios 默认会把 body 设为 ''，validateStatus 默认接受 2xx
    validateStatus: (s) => (s >= 200 && s < 300) || s === 204,
  })
}

/** 批量已读当前用户全部未读。返回受影响行数。 */
export async function markAllRead(): Promise<number> {
  const client = getClient()
  const resp = await client.post<{ updated: number }>('/v1/notifications/read-all')
  return resp.data.updated
}

export async function createNotification(body: CreateNotificationBody): Promise<NotificationItem> {
  const client = getClient()
  const resp = await client.post<NotificationItem>('/v1/notifications', body)
  return resp.data
}

/**
 * 待弹出集合（toast 防重弹真相源：后端 displayed_at IS NULL）。
 * 返回 id DESC（新→旧），调用方自行决定弹出顺序。
 */
export async function getPendingPopups(
  params: PendingPopupsParams = {},
): Promise<NotificationItem[]> {
  const client = getClient()
  const query: Record<string, string | number | boolean> = {}
  if (params.include_severe_undismissed) query.include_severe_undismissed = true
  if (params.limit != null) query.limit = params.limit
  const resp = await client.get<{ items: NotificationItem[] }>(
    '/v1/notifications/pending-popups',
    { params: query },
  )
  return resp.data.items
}

/**
 * 批量上报「已弹出」（toast 展示后落库 displayed_at）。
 * 幂等（重报返 0）；单次上限 200 条。返回本次实际标记数。
 */
export async function markDisplayed(ids: number[]): Promise<number> {
  const client = getClient()
  const resp = await client.post<{ marked: number }>(
    '/v1/notifications/displayed',
    { ids },
  )
  return resp.data.marked
}

/**
 * 单条硬删除（严重消息的唯一清除途径）。
 * 跨租户/不存在返 404，调用方按需处理。
 */
export async function deleteNotification(id: number): Promise<void> {
  const client = getClient()
  await client.delete(`/v1/notifications/${id}`, {
    validateStatus: (s) => (s >= 200 && s < 300) || s === 204,
  })
}
