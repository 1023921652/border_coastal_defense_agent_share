// embed 模式 postMessage 通道（宿主页 ↔ 助手 SDK）
// 协议：
//   宿主 → 助手：open / close / send / setTenant / setToken
//   助手 → 宿主：ready / messageReceived / error / panelToggled
// setToken payload 兼容两种格式：
//   - 旧版 string：仅 access token（不含 refresh，过期需宿主重发）
//   - 新版 TokenOut：完整 token 包（含 refresh，可本地续期）
import { useSettingsStore } from '@/core/stores/settings'
import { useChatStore } from '@/modules/chat/store'
import { useAuthStore } from '@/modules/auth/store'
import { useUiStore } from '@/core/stores/ui'
import type { TokenOut } from '@/modules/auth'

const HOST_SOURCE = 'host'
const ASSISTANT_SOURCE = 'assistant'

type HostMessage =
  | { source: typeof HOST_SOURCE; type: 'open' }
  | { source: typeof HOST_SOURCE; type: 'close' }
  | { source: typeof HOST_SOURCE; type: 'send'; payload: string }
  | { source: typeof HOST_SOURCE; type: 'setTenant'; payload: string }
  | { source: typeof HOST_SOURCE; type: 'setToken'; payload: string | TokenOut }

type AssistantEvent =
  | { source: typeof ASSISTANT_SOURCE; type: 'ready' }
  | { source: typeof ASSISTANT_SOURCE; type: 'panelToggled'; payload: boolean }
  | { source: typeof ASSISTANT_SOURCE; type: 'messageReceived'; payload: string }
  | { source: typeof ASSISTANT_SOURCE; type: 'error'; payload: string }

let _installed = false

export function installEmbedChannel(): void {
  if (_installed) return
  _installed = true

  window.addEventListener('message', async (e: MessageEvent) => {
    const data = e.data as HostMessage
    if (!data || data.source !== HOST_SOURCE) return

    const settings = useSettingsStore()
    const chat = useChatStore()
    const auth = useAuthStore()
    const ui = useUiStore()

    switch (data.type) {
      case 'open':
        settings.setPanelOpen(true)
        break
      case 'close':
        settings.setPanelOpen(false)
        break
      case 'send':
        // 宿主推消息时切回 chat 视图，确保用户看到流式响应
        ui.setView('chat')
        await chat.sendStream(data.payload)
        break
      case 'setTenant':
        settings.setTenant(data.payload)
        break
      case 'setToken':
        if (typeof data.payload === 'string') {
          // 旧版兼容：宿主只给 access token，无 refresh；expires_in 用 access 默认 1800s
          auth.applyTokens({
            access_token: data.payload,
            refresh_token: '',
            token_type: 'Bearer',
            expires_in: 1800,
            roles: [],
            scopes: [],
          })
        } else {
          // 新版：完整 TokenOut
          auth.applyTokens(data.payload)
        }
        // 持久化 token 字段到 settings（兼容旧逻辑，部分代码仍读 settings.token）
        settings.setToken(typeof data.payload === 'string' ? data.payload : data.payload.access_token)
        // 登录成功后初始化聊天持久化（首次 setToken 场景）
        if (auth.isAuthed) {
          // JWT payload 不含 username / enterprise_name，需拉 /me 补全（与 SPA 刷新路径一致）
          await auth.fetchMe()
          await chat.initPersistence()
        }
        break
    }
  })

  // 通知宿主：助手已就绪
  postToHost({ source: ASSISTANT_SOURCE, type: 'ready' })
}

export function postToHost(evt: AssistantEvent): void {
  // embed 模式下 window.parent 才有意义；SPA 模式下 = window（postMessage 给自己无害）
  try {
    window.parent?.postMessage(evt, '*')
  } catch {
    // cross-origin blocked：忽略
  }
}
