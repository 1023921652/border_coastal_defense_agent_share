// 统一消息通知网关（core 跨切面，零 modules 依赖）
//
// 职责分层：
// - core/notify.ts：Notifier 接口 + useNotify() 入口 + registerNotifier 注册制 + 分级常量
// - 默认实现 = 纯本地 ElNotification 浮窗（不落库、不依赖 Pinia store——单测 / 库早加载安全）
// - modules/notifications/notify-impl.ts：增强实现（POST /v1/notifications 落库 +
//   store._onPush 立即显示 + SSE 去重），由其 bootstrap 在装配期注册替换
//
// 使用：
//   import { useNotify } from '@/core/notify'
//   const notify = useNotify()
//   notify.success('已删除', { category: 'workspace', code: 'workspace.document.deleted' })
import { ElNotification } from 'element-plus'

export type NotifyMethod = 'info' | 'success' | 'warning' | 'error' | 'critical'

export interface NotifyOptions {
  /**
   * 5 类分类：auth / workspace / chat / document / system；默认 system。
   * （本地副本，与 modules/notifications/types.ts 的 NotificationCategory 保持同步——
   *   core 禁止 import modules，只能复制联合类型）
   */
  category?: 'auth' | 'workspace' | 'chat' | 'document' | 'system'
  /** 业务码：形如 `workspace.document.deleted`；不传则按 category 兜底 */
  code?: string
  /** 标题；不传则按 severity 推导默认值 */
  title?: string
  /** 关联资源类型（如 `document` / `folder`）；可选 */
  relatedType?: string
  /** 关联资源 id；可选 */
  relatedId?: number
}

export interface Notifier {
  info(msg: string, opts?: NotifyOptions): void
  success(msg: string, opts?: NotifyOptions): void
  warning(msg: string, opts?: NotifyOptions): void
  error(msg: string, opts?: NotifyOptions): void
  critical(msg: string, opts?: NotifyOptions): void
}

// 严重级别（手动关闭 + 不被「全部已读」批量清除）
export const SEVERE_METHODS: ReadonlySet<NotifyMethod> = new Set(['warning', 'error', 'critical'])

// EP notification type 映射（critical → error 视觉，customClass 区分脉冲红）
export const EP_TYPE: Record<NotifyMethod, 'success' | 'info' | 'warning' | 'error'> = {
  success: 'success',
  info: 'info',
  warning: 'warning',
  error: 'error',
  critical: 'error',
}

export const DEFAULT_TITLE: Record<NotifyMethod, string> = {
  info: '提示',
  success: '操作成功',
  warning: '请注意',
  error: '操作失败',
  critical: '严重错误',
}

// 普通消息本地浮窗 1s 淡出；严重消息手动关闭（与 store._showToast 分级一致）
export const NORMAL_DURATION_MS = 1000
export const SEVERE_DURATION_MS = 0

/** 本地浮窗（默认实现全量路径；增强实现的未登录/POST 失败兜底也复用） */
export function popLocal(method: NotifyMethod, title: string, message: string, duration: number): void {
  ElNotification({
    title,
    message,
    type: EP_TYPE[method],
    position: 'top-right',
    duration,
    customClass: `ba-v3-notif ba-v3-notif-${method}`,
    showClose: true,
  })
}

/** 默认实现：纯本地浮窗（无 Pinia / 无网络依赖，任何时机调用安全） */
function _defaultNotify(method: NotifyMethod, message: string, opts: NotifyOptions = {}): void {
  const title = opts.title || DEFAULT_TITLE[method]
  const duration = SEVERE_METHODS.has(method) ? SEVERE_DURATION_MS : NORMAL_DURATION_MS
  popLocal(method, title, message, duration)
}

const _defaultNotifier: Notifier = {
  info: (msg, opts) => _defaultNotify('info', msg, opts),
  success: (msg, opts) => _defaultNotify('success', msg, opts),
  warning: (msg, opts) => _defaultNotify('warning', msg, opts),
  error: (msg, opts) => _defaultNotify('error', msg, opts),
  critical: (msg, opts) => _defaultNotify('critical', msg, opts),
}

let _impl: Notifier = _defaultNotifier

/** notifications 模块装配期替换实现（增强 / 测试替身） */
export function registerNotifier(impl: Notifier): void {
  _impl = impl
}

/** 恢复默认实现（测试重置用） */
export function resetNotifier(): void {
  _impl = _defaultNotifier
}

/**
 * useNotify：统一消息通知入口，消费方只 import 这一个函数。
 * 返回的 Notifier 委托当前注册实现。
 */
export function useNotify(): Notifier {
  return _impl
}
