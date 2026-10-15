// 态势研判卡片 store：模块级 reactive 单例（项目无 pinia，仿 integration.ts 惯例）
//
// 三通道语义（与 backend 每轮必推 + 智能体分级对齐）：
// - P0（重大威胁）→ activeCard 中央警报卡（红色，人工关闭，不自动消失）+ 进研判流水
// - P1（一般异常）→ activeCard 黄色提示卡（与 P0 同规格大卡，人工关闭，不自动消失）+ 进研判流水
// - P2（常态巡拭）→ 只归并 latestByTarget + 进研判流水（中央卡不动，值班员不被打扰）
// 中央单卡槽：同一时间只显示一张卡，最新非 P2 卡替换显示（P0 降级 P1 时
// 自然替换为 P1 卡、内容最新化）；P2 永不占据中央卡
import { reactive, readonly } from 'vue'

// ==== 卡片契约（backend app/agent/subagent/maritime/assembly.py）====

export type ThreatLevel = 'low' | 'moderate' | 'high' | 'severe'
export type Iff = 'friendly' | 'hostile' | 'unknown'
export type Priority = 'P0' | 'P1' | 'P2'

export interface CardTarget {
  tid: string
  name?: string
  type?: string
  type_label?: string
  iff: Iff
  intent_label: string
  intent_confidence: number
  /** 威胁指数 0-1（旧 threat_score 0-100 已废） */
  threat_index: number
  threat_level: ThreatLevel
  threat_level_label: string
  position: { x: number | null; y: number | null; lon: number; lat: number; speed: number; heading: number } | null
  domain?: string
  status?: string
}

export interface SituationCard {
  /** 态势 id（1~999 纯数字）：处置方案下发/对话引用的业务键 */
  situation_id: string
  priority: Priority
  reason: string
  headline: string
  generated_at: string
  targets: CardTarget[]
  synthesis: {
    global_threat_level: string
    global_level_label: string
    text: string
    main_attack_text: string
    priority_order: string[]
  }
  degraded_targets?: string[]
}

// ==== 方案帧契约（backend coa_agent/service.py 的 coa_result）====

/** 方案卡中的关联态势目标摘要（CardTarget 核心展示子集） */
export interface CoaCardTarget {
  tid: string
  name?: string
  iff: Iff
  intent_label: string
  threat_index: number
  threat_level_label: string
}

/** coa_result 帧（md 成功 / error 失败；card 为后端从 MySQL 组装的关联态势摘要） */
export interface CoaResult {
  situation_id: string
  md?: string
  error?: string
  card?: {
    priority: Priority
    headline: string
    reason: string
    generated_at: string
    targets: CoaCardTarget[]
  }
}

/** 各态势的方案按钮状态（P0 卡/流水条目按钮文案与数据依据；done 时缓存方案供「显示处置方案」回看） */
export interface CoaStatus {
  status: 'generating' | 'done' | 'error'
  error?: string
  /** done 时的方案正文（本次会话内存态——刷新后流水清空，语义一致） */
  md?: string
  /** done 时的关联态势摘要（方案卡回显） */
  card?: CoaResult['card']
}

export interface TargetSnapshot {
  tid: string
  name?: string
  iff: Iff
  intent_label: string
  threat_index: number
  threat_level: ThreatLevel
  threat_level_label: string
  position: CardTarget['position']
  degraded: boolean
  /** 最近一次收到该目标研判的时间（HH:MM:SS） */
  updated_at: string
}

interface SituationState {
  /** WS 通道状态 */
  ws: 'connecting' | 'open' | 'reconnecting'
  /** 研判流水（P0/P1/P2 全进，最新在前；P0/P1 上限 30 条、P2 单独限 10 条） */
  cards: SituationCard[]
  /** 按目标归并的最新研判（P0/P1/P2 全部更新——P2 静默刷新的数据面） */
  latestByTarget: Record<string, TargetSnapshot>
  /** 中央单卡槽：最新非 P2 卡（P0 红 / P1 黄，人工关闭；新非 P2 卡替换） */
  activeCard: SituationCard | null
  /** 各态势的方案生成状态（按 situation_id） */
  coaByUuid: Record<string, CoaStatus>
  /** 当前展示的处置方案卡（新方案顶替旧的；null=不显示） */
  activeCoa: CoaResult | null
  /** 流水回看的态势卡（快照引用，新点击顶替旧的；null=不显示） */
  inspectCard: SituationCard | null
  /** 累计收卡数 */
  totalCards: number
  /** 最近一张卡时间 */
  lastCardAt: string
}

const MAX_CARDS = 30
const MAX_P2_CARDS = 10

const state = reactive<SituationState>({
  ws: 'connecting',
  cards: [],
  latestByTarget: {},
  activeCard: null,
  coaByUuid: {},
  activeCoa: null,
  inspectCard: null,
  totalCards: 0,
  lastCardAt: '',
})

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
    state.latestByTarget[t.tid] = {
      tid: t.tid,
      name: t.name,
      iff: t.iff,
      intent_label: t.intent_label,
      threat_index: t.threat_index,
      threat_level: t.threat_level,
      threat_level_label: t.threat_level_label,
      position: t.position,
      degraded: t.status !== undefined && t.status !== 'ok',
      updated_at: state.lastCardAt,
    }
  }

  // 中央单卡槽：最新非 P2 卡替换显示（P0 降级 P1 时自然换肤、内容最新化）；
  // P2 静默——永不占据中央卡，值班员不被常态数据打扰
  if (card.priority !== 'P2') {
    state.activeCard = card
  }

  // 全优先级进流水（每轮必推的完整台账）
  state.cards.unshift(card)
  if (state.cards.length > MAX_CARDS) state.cards.length = MAX_CARDS
  // P2 单独限条：30s 一拍的常态心跳约 15 分钟就能挤掉全部历史态势，
  // P0/P1 独享 30 条上限，P2 只保留最近 10 条
  if (card.priority === 'P2') {
    let p2Seen = 0
    for (let i = state.cards.length - 1; i >= 0; i--) {
      if (state.cards[i].priority === 'P2' && ++p2Seen > MAX_P2_CARDS) {
        state.cards.splice(i, 1)
      }
    }
  }
}

function clearActiveCard(): void {
  state.activeCard = null
}

function setCoaGenerating(situationId: string): void {
  state.coaByUuid[situationId] = { status: 'generating' }
}

function setCoaResult(payload: CoaResult): void {
  // 方案到达：同时更新按钮状态与当前展示卡（新方案顶替旧的）；
  // done 时缓存 md+card——流水条目「显示处置方案」的回看数据源
  state.activeCoa = payload
  if (payload.error) {
    state.coaByUuid[payload.situation_id] = {
      status: 'error',
      error: payload.error,
    }
  } else {
    state.coaByUuid[payload.situation_id] = {
      status: 'done',
      md: payload.md,
      card: payload.card,
    }
  }
}

/** 凭缓存的方案数据回看（流水条目「显示处置方案」）；未生成过则忽略 */
function showCoa(situationId: string): void {
  const cached = state.coaByUuid[situationId]
  if (cached?.status === 'done') {
    state.activeCoa = {
      situation_id: situationId,
      md: cached.md,
      card: cached.card,
    }
  }
}

function clearCoa(): void {
  state.activeCoa = null
}

/** 流水条目回看：弹出该态势完整卡（独立于 activeCard 实时通道） */
function inspect(card: SituationCard): void {
  state.inspectCard = card
}

function clearInspect(): void {
  state.inspectCard = null
}

function setWs(phase: SituationState['ws']): void {
  state.ws = phase
}

export function useSituationStore() {
  return {
    state: readonly(state),
    applyCard,
    clearActiveCard,
    setCoaGenerating,
    setCoaResult,
    showCoa,
    clearCoa,
    inspect,
    clearInspect,
    setWs,
  }
}
