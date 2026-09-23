// 增强通知实现：注册进 core/notify 网关
//
// 完整通知链：登录态 POST /v1/notifications 落库（service.abroadcast
// → DB INSERT + Redis PUBLISH）→ 201 返回完整对象立即喂 store._onPush 本地显示
// （零延迟，不依赖 SSE 回推）；SSE 后续推回同 id 时 store._seenIds 自动去重（双弹免疫）；
// refreshIncremental 周期兜底。未登录 / POST 失败 → 本地 ElNotification 浮窗
// （不丢用户反馈，不阻塞业务）。eid/uid 由后端 ctx 注入（客户端无法伪造）。
//
// 由本模块 bootstrap.ts::installNotifications 在装配期注册；
// core/notify 的默认实现是纯本地浮窗（不落库），两者职责分层见 core/notify.ts 头注释。
import { getAuthContext } from '@/core/auth-context'
import {
  type NotifyMethod,
  type NotifyOptions,
  type Notifier,
  DEFAULT_TITLE,
  NORMAL_DURATION_MS,
  SEVERE_DURATION_MS,
  SEVERE_METHODS,
  popLocal,
} from '@/core/notify'
import { createNotification } from './api'
import { useNotificationsStore } from './store'
import type { ClientNotificationCategory, NotificationSeverity } from './types'

function notify(method: NotifyMethod, message: string, opts: NotifyOptions = {}): void {
  const title = opts.title || DEFAULT_TITLE[method]
  const localDuration = SEVERE_METHODS.has(method) ? SEVERE_DURATION_MS : NORMAL_DURATION_MS
  // 客户端白名单类型（不含 ops——运维消息仅后端内部广播）
  const category: ClientNotificationCategory = opts.category || 'system'
  const code = opts.code || `${category}.unknown`
  // 防呆：调用方漏传 code 会落库 *.unknown，消息中心标签裸显——DEV 即时暴露
  if (!opts.code && import.meta.env.DEV) {
    console.warn(`[notify] 调用方未提供业务码，落库为 ${code}：`, message)
  }

  // 未登录（LoginView 失败提示等）→ 跳过 POST，直接本地浮窗（duration 按 severity）
  if (!getAuthContext().getAccessToken()) {
    popLocal(method, title, message, localDuration)
    return
  }

  void createNotification({
    category,
    severity: method as NotificationSeverity,
    code,
    title,
    body: message,
    related_type: opts.relatedType ?? null,
    related_id: opts.relatedId ?? null,
  })
    .then((created) => {
      // ✅ 立即本地插入 + 按 activeView 决定弹 toast（零延迟）
      // SSE 后续推回同 id 时 _seenIds 自动去重；refreshIncremental 兜底也走同一路径
      useNotificationsStore()._onPush(created)
    })
    .catch((e) => {
      // POST 失败兜底：仍显示本地浮窗（不丢用户反馈）
      console.warn('[notify] persist failed, fallback to local toast:', e)
      popLocal(method, title, message, localDuration)
    })
}

export const enhancedNotifier: Notifier = {
  info: (msg, opts) => notify('info', msg, opts),
  success: (msg, opts) => notify('success', msg, opts),
  warning: (msg, opts) => notify('warning', msg, opts),
  error: (msg, opts) => notify('error', msg, opts),
  critical: (msg, opts) => notify('critical', msg, opts),
}
