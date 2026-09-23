// 认证上下文（依赖倒置层）：打断 auth store ↔ http client 的循环依赖
//
// 背景：core/http/{client,sse}.ts 需要 token / threadId / 401 处理，
// 而这些状态在 auth store（modules/auth）里。core 禁止 import modules，
// 所以改为「注册制」：app 装配期把 auth store 适配器注册进来，http 层逐次调用。
//
// 非响应式函数接口是有意的：拦截器只需要当前值快照，不需要 Vue 响应性。
// 未注册时返回 noop 兜底（单测 / 库早加载阶段安全：token=null、threadId=''）。

export interface AuthContext {
  /** 当前 access token；未登录返回 null（http 层据此跳过 Bearer 注入） */
  getAccessToken(): string | null
  /** 多轮会话标识（= user_id 字符串）；未登录返回 ''，chat 模块入口兜底抛错 */
  getThreadId(): string
  /** 是否处于登录态 */
  isAuthed(): boolean
  /** 401 统一处理：设全局错误消息 + 清 token（UI 响应式切回登录页） */
  onUnauthorized(message?: string): void
}

const _noopContext: AuthContext = {
  getAccessToken: () => null,
  getThreadId: () => '',
  isAuthed: () => false,
  onUnauthorized: () => {},
}

let _ctx: AuthContext | null = null

/** app 装配期注册一次（见 app/bootstrap.ts；重复注册以后者为准，便于测试重置） */
export function setAuthContext(ctx: AuthContext): void {
  _ctx = ctx
}

/** 取当前认证上下文；未注册返回 noop 实现 */
export function getAuthContext(): AuthContext {
  return _ctx ?? _noopContext
}
