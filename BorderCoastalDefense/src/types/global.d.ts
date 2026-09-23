// UMD 产物全局声明：defense-assistant.js 以 exports:'named' 双写全局名 ——
// window.DefenseAssistant 可能是命名空间 { DefenseAssistant: Ctor } 也可能是 Ctor 本身，
// loader.ts 负责解包，这里只声明两种形态。

/** SDK 构造参数（embed 形态所需子集；完整参数由 SDK 自身定义） */
export interface AssistantSdkOptions {
  /** 后端地址；'/' 表示强制同源（truthy 语义，见 bootstrap 实现） */
  apiUrl?: string
  tenant?: string
  primaryColor?: string
  /** 挂载容器选择器；FAB 为 position:fixed，容器必须是 body 直系 */
  mount?: string | HTMLElement
}

/** SDK 实例（channel 指令为主通道，实例方法仅作兜底，均为可选） */
export interface AssistantInstance {
  open?: () => void
  close?: () => void
  destroy?: () => void
  [key: string]: unknown
}

export type AssistantSdkCtor = new (opts: AssistantSdkOptions) => AssistantInstance

declare global {
  interface Window {
    /** UMD external vue：SDK bundle 要求全局 Vue 存在（loader 先注入 vue.global.prod.js） */
    Vue: unknown
    /** SDK UMD 命名空间（named 双写形态） */
    DefenseAssistant?: AssistantSdkCtor & { DefenseAssistant?: AssistantSdkCtor }
    /** SDK bundle 内嵌依赖（element-plus 等）裸引用 process.env.NODE_ENV（vite lib
     *  构建不自动替换），纯浏览器无此全局会 ReferenceError——loader 注入 shim */
    process?: { env: Record<string, string | undefined> }
  }
}
