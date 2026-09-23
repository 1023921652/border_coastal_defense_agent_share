// SDK 加载器：动态注入 vue.global.prod.js → SDK UMD → 主 CSS → 宿主 override 样式
//
// 时序要点（依据 frontend/src/app/embed.ts 实际实现）：
// - UMD js 注入只定义 DefenseAssistant 类，无副作用；宿主 new 时构造内同步
//   installEmbedChannel() 并发出 {source:'assistant',type:'ready'}
// - window.postMessage 异步派发 → 只要监听在 new 之前注册即可收到 ready
// - bootstrapApp 的 tryAutoLogin 读 localStorage['v3_refresh_token']——integration
//   负责在调用本加载器之前删除该 key（宿主独占 token 生命周期）
//
// 单例纪律：SDK 内部存在模块级共享单例（axios 实例 / auth-context / channel
// _installed 守卫），二次 new 会互踩 —— 全页只允许构造一次；失败恢复一律
// 整页刷新（location.reload），禁止运行期 destroy + 重建。

import { readonly, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { config } from '../config'
import overrideCss from '../styles/sdk-override.css?raw'
import type { AssistantInstance, AssistantSdkCtor } from '../types/global'

export type SdkPhase = 'idle' | 'loading' | 'ready' | 'failed'

export interface SdkHandle {
  instance: AssistantInstance
  open(): void
  close(): void
}

export interface LoadSdkOptions {
  /** SDK 静态产物基址（默认 '/assistant/'，即 sync 脚本的输出目录） */
  baseUrl?: string
  /** ready 等待超时毫秒数（默认吃 config） */
  readyTimeoutMs?: number
}

const DEFAULT_BASE_URL = '/assistant/'
const SCRIPT_TIMEOUT_MS = 20_000

const phase = ref<SdkPhase>('idle')
let handle: SdkHandle | null = null
let loading: Promise<SdkHandle> | null = null

export function useSdkPhase() {
  return readonly(phase)
}

/** 单例幂等：ready 后直接复用；加载中共享同一 Promise；失败不缓存（刷新后重来） */
export function loadAssistantSdk(opts: LoadSdkOptions = {}): Promise<SdkHandle> {
  if (handle) return Promise.resolve(handle)
  if (loading) return loading
  phase.value = 'loading'
  loading = run(opts)
    .then((h) => {
      handle = h
      phase.value = 'ready'
      return h
    })
    .catch((e) => {
      loading = null
      phase.value = 'failed'
      throw e
    })
  return loading
}

function joinUrl(base: string, path: string): string {
  return `${base.replace(/\/+$/, '')}/${path}`
}

function injectScript(id: string, src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    if (document.getElementById(id)) return resolve()
    const s = document.createElement('script')
    s.id = id
    s.src = src
    s.async = false
    function onLoad() {
      cleanup()
      resolve()
    }
    function onError() {
      cleanup()
      s.remove()
      reject(new Error(`脚本加载失败：${src}`))
    }
    function onTimeout() {
      cleanup()
      s.remove()
      reject(new Error(`脚本加载超时（${SCRIPT_TIMEOUT_MS}ms）：${src}`))
    }
    function cleanup() {
      clearTimeout(timer)
      s.removeEventListener('load', onLoad)
      s.removeEventListener('error', onError)
    }
    const timer = window.setTimeout(onTimeout, SCRIPT_TIMEOUT_MS)
    s.addEventListener('load', onLoad)
    s.addEventListener('error', onError)
    document.head.appendChild(s)
  })
}

function injectStylesheet(id: string, href: string): Promise<void> {
  return new Promise((resolve, reject) => {
    if (document.getElementById(id)) return resolve()
    const link = document.createElement('link')
    link.id = id
    link.rel = 'stylesheet'
    link.href = href
    link.addEventListener('load', () => resolve())
    link.addEventListener('error', () => {
      link.remove()
      reject(new Error(`样式加载失败：${href}`))
    })
    document.head.appendChild(link)
  })
}

/** SDK 主 CSS 之后注入宿主还原层（同特异性，后加载者赢）；幂等 */
function injectOverrideStyle(): void {
  if (document.getElementById('bcd-sdk-override')) return
  const style = document.createElement('style')
  style.id = 'bcd-sdk-override'
  style.textContent = overrideCss
  document.head.appendChild(style)
}

/** 监听助手 ready（必须在 new SDK 之前注册：ready 随构造同步 postMessage） */
function waitForReady(timeoutMs: number): Promise<void> {
  return new Promise((resolve, reject) => {
    function onMessage(e: MessageEvent) {
      const d = e.data as { source?: string; type?: string } | null
      if (d && typeof d === 'object' && d.source === 'assistant' && d.type === 'ready') {
        cleanup()
        resolve()
      }
    }
    function cleanup() {
      clearTimeout(timer)
      window.removeEventListener('message', onMessage)
    }
    const timer = window.setTimeout(() => {
      cleanup()
      reject(new Error(`等待 SDK ready 超时（${timeoutMs}ms）`))
    }, timeoutMs)
    window.addEventListener('message', onMessage)
  })
}

/** UMD 全局名双写解包：命名空间 { DefenseAssistant } 或构造函数本身 */
function unwrapCtor(): AssistantSdkCtor {
  const ns = window.DefenseAssistant
  const ctor = ns?.DefenseAssistant ?? (typeof ns === 'function' ? ns : undefined)
  if (!ctor) {
    throw new Error('window.DefenseAssistant 缺失或形态不符——SDK 产物异常，请重跑 npm run sync:assistant')
  }
  return ctor
}

function postHostCommand(type: string): void {
  // 直嵌形态 window.parent === window，宿主给自己 postMessage 即可进入 SDK channel
  window.postMessage({ source: 'host', type }, '*')
}

async function run(opts: LoadSdkOptions): Promise<SdkHandle> {
  const baseUrl = opts.baseUrl ?? DEFAULT_BASE_URL
  const readyTimeoutMs = opts.readyTimeoutMs ?? config.sdkReadyTimeoutMs

  // 0. process shim：SDK bundle 裸引用 process.env.NODE_ENV（vite lib 构建未替换），
  //    纯浏览器环境无此全局会当场 ReferenceError，UMD 全局名赋值中断
  if (!window.process) {
    window.process = { env: { NODE_ENV: 'production' } }
  }

  // 1. 全局 Vue（UMD 仅 external vue）
  if (!window.Vue) {
    await injectScript('bcd-sdk-vue', joinUrl(baseUrl, 'vue.global.prod.js'))
  }
  if (!window.Vue) throw new Error('vue.global.prod.js 已加载但 window.Vue 仍缺失')

  // 2. SDK UMD（此刻仅定义类，无副作用）
  await injectScript('bcd-sdk', joinUrl(baseUrl, 'defense-assistant.js'))

  // 3. 主 CSS（453KB：全量 EP + 主题 + SFC）。失败非致命——面板功能继续，仅样式缺失
  try {
    await injectStylesheet('bcd-sdk-css', joinUrl(baseUrl, 'defense-assistant.css'))
  } catch (e) {
    console.error('[assistant] SDK 主样式加载失败', e)
    ElMessage({
      message: '智能助手样式加载异常，面板显示可能受影响',
      type: 'warning',
      duration: 5000,
    })
  }
  // 还原层无论主 CSS 成败都注入（内容与 theme.css 一致，独立存在无害）
  injectOverrideStyle()

  // 4. 先注册 ready 监听，再构造（ready 随 new 同步发出）
  const ready = waitForReady(readyTimeoutMs)

  // 5. 构造（全页唯一一次）：apiUrl 传当前页 origin（非 '/'）——
  //    SDK 对 opts.apiUrl 做 truthy 判断，'' 被忽略落到 localStorage 旧值；
  //    而 '/' 会被 SDK 的 fetch/SSE/WS 裸拼成 //path（协议相对 URL）致请求必败，
  //    origin 对 axios（combineURLs 归一）/ fetch（直接拼接）/ WS（http→ws）三路皆正确
  const ctor = unwrapCtor()
  const instance = new ctor({
    apiUrl: window.location.origin,
    tenant: 'border-coastal-defense',
    primaryColor: '#2f7bff',
    mount: '#assistant-root',
  })

  await ready

  return {
    instance,
    open: () => {
      if (typeof instance.open === 'function') instance.open()
      else postHostCommand('open')
    },
    close: () => {
      if (typeof instance.close === 'function') instance.close()
      else postHostCommand('close')
    },
  }
}
