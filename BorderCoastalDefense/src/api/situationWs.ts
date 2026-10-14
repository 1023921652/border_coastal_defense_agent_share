// 研判卡片 WS 客户端：/api/v3/situation/stream?token=
//
// 生命周期：connect() 后自维护重连（5s），token 每次连接现取（silentAuth
// 旋转刷新后旧 token 会过期——绝不缓存 URL）。宿主销毁只发生在整页刷新，
// close() 仅供停用模拟时主动断开。
//
// 保活：服务端 15s 下行 {"type":"ping"}；前端 30s 上行 ping（部分代理对
// 上行空闲断连更敏感），服务端 receive 循环读取后丢弃。
//
// 业务上行：sendCoaRequest(situationId, suggestion, constraints)——确认对话框
// 下发后激活后端方案生成智能体（结果经 coa_result 帧回流 onCoaResult）。
// suggestion 为值班员人工填入的处置指令、constraints 为人工处置约束（均可
// 编辑、可留空），空串也带字段——协议保持单一形态。
import type { CoaResult, SituationCard } from '../store/situation'

export type WsPhase = 'connecting' | 'open' | 'reconnecting'

export interface SituationStreamHandle {
  close(): void
  /** 上行方案生成请求（suggestion/constraints 可留空）；WS 未连接返 false（caller 提示重试） */
  sendCoaRequest(situationId: string, suggestion?: string, constraints?: string): boolean
}

const RECONNECT_DELAY_MS = 5_000
const TOKEN_WAIT_MS = 2_000
const PING_INTERVAL_MS = 30_000

export function connectSituationStream(
  getToken: () => string | null,
  onCard: (card: SituationCard) => void,
  onPhase: (phase: WsPhase) => void,
  onCoaResult: (payload: CoaResult) => void,
): SituationStreamHandle {
  let closed = false
  let ws: WebSocket | null = null
  let reconnectTimer: number | undefined
  let pingTimer: number | undefined

  function scheduleReconnect(delay: number): void {
    if (closed) return
    onPhase('reconnecting')
    reconnectTimer = window.setTimeout(connect, delay)
  }

  function stopPing(): void {
    if (pingTimer !== undefined) {
      window.clearInterval(pingTimer)
      pingTimer = undefined
    }
  }

  function connect(): void {
    if (closed) return
    const token = getToken()
    if (!token) {
      // silentAuth 尚未登录/刷新间隙：短暂等待后重试
      scheduleReconnect(TOKEN_WAIT_MS)
      return
    }
    onPhase('connecting')
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const url = `${proto}://${window.location.host}/api/v3/situation/stream?token=${encodeURIComponent(token)}`
    try {
      ws = new WebSocket(url)
    } catch {
      scheduleReconnect(RECONNECT_DELAY_MS)
      return
    }

    ws.onopen = () => {
      onPhase('open')
      stopPing()
      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send('{"type":"ping"}')
        }
      }, PING_INTERVAL_MS)
    }

    ws.onmessage = (ev) => {
      let msg: { type?: string; data?: SituationCard } & Partial<CoaResult>
      try {
        msg = JSON.parse(String(ev.data))
      } catch {
        return
      }
      if (msg?.type === 'card' && msg.data) onCard(msg.data)
      else if (msg?.type === 'coa_result' && msg.situation_id) {
        // 后端透传的完整方案帧（md 成功 / error 失败，card 为关联态势摘要）
        onCoaResult(msg as CoaResult)
      }
      // hello / coa_ack / ping 忽略
    }

    ws.onclose = () => {
      stopPing()
      ws = null
      scheduleReconnect(RECONNECT_DELAY_MS)
    }

    ws.onerror = () => {
      // onclose 必然跟随，重连逻辑集中在 onclose
    }
  }

  connect()

  return {
    close() {
      closed = true
      stopPing()
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
      if (ws) {
        // 摘掉 onclose 防止触发重连
        ws.onclose = null
        ws.close()
        ws = null
      }
    },
    sendCoaRequest(situationId: string, suggestion = '', constraints = ''): boolean {
      if (!ws || ws.readyState !== WebSocket.OPEN) return false
      ws.send(JSON.stringify({
        type: 'coa_request',
        situation_id: situationId,
        suggestion,
        constraints,
      }))
      return true
    },
  }
}
