// 智能助手桥接：SDK 加载 × 静默认证 的唯一装配点（Home.vue onMounted 调 startup）
//
// 职责：
// 1. 抢在 SDK tryAutoLogin 之前删除其持久化凭证 key——宿主独占 token 生命周期，
//    否则两侧并发旋转 refresh_token 会互相作废（旋转式：旧 token 用一次即作废）
// 2. token 流订阅：登录/每次刷新成功 → postMessage setToken（完整 TokenOut，
//    SDK 内部 applyTokens + fetchMe + initPersistence），SDK 永远持有新鲜 access
// 3. 首帧补偿：登录完成早于 SDK channel install 时该消息会丢——SDK ready 后补发最新值
//
// 失败语义：任一环节失败只置状态（sdkPhase / authState），由 Home 降级横幅呈现；
// 主页永不因智能助手故障白屏。

import { computed, type ComputedRef, type Ref } from 'vue'
import { ElMessage } from 'element-plus'
import { config } from '../config'
import type { TokenOut } from '../auth/types'
import { createSilentAuth, type AuthState } from '../auth/silentAuth'
import { loadAssistantSdk, useSdkPhase, type SdkHandle, type SdkPhase } from './loader'

// 模块级单例：SDK 与认证状态机都要求全页唯一
const silentAuth = createSilentAuth()
let started = false
let lastToken: TokenOut | null = null
let sdkHandle: SdkHandle | null = null

function sendSetToken(t: TokenOut): void {
  window.postMessage({ source: 'host', type: 'setToken', payload: t }, '*')
}

async function startup(): Promise<void> {
  if (started) return
  started = true

  // ① 抢占 token 生命周期（须在 SDK 构造/tryAutoLogin 之前）
  try {
    localStorage.removeItem('v3_refresh_token')
  } catch {
    /* 隐私模式等 localStorage 不可用环境：SDK 自动登录同样不会生效，无害 */
  }

  // ② token 流订阅（先注册，保证登录首帧不漏）
  silentAuth.onToken((t) => {
    lastToken = t
    sendSetToken(t)
  })

  try {
    const [h] = await Promise.all([
      loadAssistantSdk({ readyTimeoutMs: config.sdkReadyTimeoutMs }),
      silentAuth.ensureAuthenticated(),
    ])
    sdkHandle = h
    // ③ 首帧补偿：SDK channel 此刻必然已 install，重发一次最新 token
    if (lastToken) sendSetToken(lastToken)
  } catch (e) {
    console.error('[assistant] 启动失败（主页不受影响）', e)
  }
}

export interface AssistantIntegration {
  sdkPhase: Readonly<Ref<SdkPhase>>
  authState: Readonly<Ref<AuthState>>
  /** 后端服务在线（登录中/已认证/刷新中均算；认证熔断时后端多半在线） */
  serviceOk: ComputedRef<boolean>
  /** SDK 已就绪（可打开面板） */
  assistantReady: ComputedRef<boolean>
  /** 幂等启动；内部自捕获一切异常 */
  startup(): Promise<void>
  /** 人工重试认证（认证熔断 / 后端离线时由降级横幅触发） */
  retryAuth(): void
  /** 打开助手面板（顶栏按钮入口；FAB 是另一入口） */
  openAssistant(): void
}

export function useAssistantIntegration(): AssistantIntegration {
  return {
    sdkPhase: useSdkPhase(),
    authState: silentAuth.state,
    serviceOk: computed(() => silentAuth.state.value !== 'backendDown' && silentAuth.state.value !== 'idle'),
    assistantReady: computed(() => useSdkPhase().value === 'ready'),
    startup,
    retryAuth: () => {
      void silentAuth.retry()
    },
    openAssistant: () => {
      if (sdkHandle) sdkHandle.open()
      else ElMessage({ message: '智能助手尚未就绪，请稍候', type: 'warning', duration: 3000 })
    },
  }
}

/** 供态势链（tracks 发布器 / situation WS）只读访问 token——
 *  生命周期仍归 silentAuth 独占，消费方每秒现取，禁止缓存字符串。 */
export function getSilentAuth(): ReturnType<typeof createSilentAuth> {
  return silentAuth
}
