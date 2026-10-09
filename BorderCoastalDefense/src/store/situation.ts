// 态势研判卡片 store：模块级 reactive 单例（项目无 pinia，仿 integration.ts 惯例）
//
// 三通道语义（与 backend 推送门禁对齐）：
// - P0（重大突变）→ activeAlarm 中央警报卡 + 进研判流水
// - P1（一般变化）→ 进研判流水（右侧看板平滑更新，不弹窗）
// - P2（30s 心跳）→ 只归并 latestByTarget（表格/地图静默刷新，值班员点击才展开）
import { reactive, readonly } from 'vue'

// ==== 卡片契约（backend app/agent/subagent/maritime/assembly.py）====

export type ThreatLevel = 'low' | 'medium' | 'high' | 'critical'
export type Flag = 'white' | 'black' | 'unknown'
export type Priority = 'P0' | 'P1' | 'P2'

export interface CardTarget {
  target_id: string
  flag: Flag
  intent: string
  intent_confidence: number
  threat_score: number
  threat_level: ThreatLevel
  anomaly_tags: string[]
  position: { lon: number; lat: number; sog: number; cog: number } | null
  status?: string
}

export interface SituationCard {
  priority: Priority
  reason: string
  headline: string
  generated_at: string
  targets: CardTarget[]
  synthesis: { global_index: number; text: string; focus_order: string[] }
  degraded_targets?: string[]
}

export interface TargetSnapshot {
  target_id: string
  flag: Flag
  intent: string
  threat_score: number
  threat_level: ThreatLevel
  anomaly_tags: string[]
  position: CardTarget['position']
  degraded: boolean
  /** 最近一次收到该目标研判的时间（HH:MM:SS） */
  updated_at: string
}

interface SituationState {
  /** WS 通道状态 */
  ws: 'connecting' | 'open' | 'reconnecting'
  /** 研判流水（P0/P1 进流水，最新在前，上限 30 条） */
  cards: SituationCard[]
  /** 按目标归并的最新研判（P0/P1/P2 全部更新——P2 静默刷新的数据面） */
  latestByTarget: Record<string, TargetSnapshot>
  /** 当前 P0 警报（10s 自动收起，新 P0 顶替旧的） */
  activeAlarm: SituationCard | null
  /** 累计收卡数 */
  totalCards: number
  /** 最近一张卡时间 */
  lastCardAt: string
}

const ALARM_AUTO_DISMISS_MS = 10_000
const MAX_CARDS = 30

const state = reactive<SituationState>({
  ws: 'connecting',
  cards: [],
  latestByTarget: {},
  activeAlarm: null,
  totalCards: 0,
  lastCardAt: '',
})

let alarmTimer: number | undefined

function hhmmss(iso: string): string {
  // 后端 generated_at 是北京时区 ISO（+08:00），直接取时刻段即可
  const m = /T(\d{2}:\d{2}:\d{2})/.exec(iso)
  return m ? m[1] : iso
}

function applyCard(card: SituationCard): void {
  state.totalCards += 1
  state.lastCardAt = hhmmss(card.generated_at)

  // 目标归并（所有优先级都更新数据面——P2 静默刷新的实质）
  for (const t of card.targets ?? []) {
    state.latestByTarget[t.target_id] = {
      target_id: t.target_id,
      flag: t.flag,
      intent: t.intent,
      threat_score: t.threat_score,
      threat_level: t.threat_level,
      anomaly_tags: t.anomaly_tags ?? [],
      position: t.position,
      degraded: t.status !== undefined && t.status !== 'ok',
      updated_at: state.lastCardAt,
    }
  }

  if (card.priority === 'P0') {
    state.activeAlarm = card
    if (alarmTimer !== undefined) window.clearTimeout(alarmTimer)
    alarmTimer = window.setTimeout(() => {
      state.activeAlarm = null
      alarmTimer = undefined
    }, ALARM_AUTO_DISMISS_MS)
  }

  if (card.priority === 'P0' || card.priority === 'P1') {
    state.cards.unshift(card)
    if (state.cards.length > MAX_CARDS) state.cards.length = MAX_CARDS
  }
}

function clearAlarm(): void {
  state.activeAlarm = null
  if (alarmTimer !== undefined) {
    window.clearTimeout(alarmTimer)
    alarmTimer = undefined
  }
}

function setWs(phase: SituationState['ws']): void {
  state.ws = phase
}

export function useSituationStore() {
  return {
    state: readonly(state),
    applyCard,
    clearAlarm,
    setWs,
  }
}
