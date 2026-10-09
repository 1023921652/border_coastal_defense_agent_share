// 增量航迹模拟器：1Hz 剧本状态机 → POST /api/v3/tracks/publish
//
// 剧本（与 backend Gate 五条件对齐，触发链演示）：
// - T-09 白名单巡逻（背景噪声，全程正常）
// - T-17 主线：正常过境(unknown) → 40s 名单突变 black+speed_surge
//   → 55s 转向 sharp_turn → 70s 越核心禁区 geo_violation（P0 三连）
// - T-21 副线：正常 → 30-45s 关AIS静默 ais_off（位置冻结）→ 45s 恢复
//   track_resumed（P1 运动突变）
//
// token 每秒现取（silentAuth 旋转刷新，不缓存）；页面隐藏时剧本暂停
// （tick 不推进，防后端 Registry 时间窗空洞）。
import { reactive, readonly } from 'vue'
import { apiRequest } from './http'

export interface TrackPoint {
  target_id: string
  lon: number
  lat: number
  sog: number
  cog: number
  ts: string
  flag: 'white' | 'black' | 'unknown'
  anomaly_tags: string[]
}

export interface SimulatorState {
  running: boolean
  tick: number
  sent: number
  failed: number
}

const simState = reactive<SimulatorState>({ running: false, tick: 0, sent: 0, failed: 0 })

let timer: number | undefined
let getToken: (() => string | null) | null = null

// 经纬度积分：1 kn ≈ 0.5144 m/s（演示精度足够，不做椭球修正）
const KN_MS = 0.5144
const M_PER_DEG = 111_320

function advance(lon: number, lat: number, sog: number, cogDeg: number): { lon: number; lat: number } {
  const rad = (cogDeg * Math.PI) / 180
  const d = sog * KN_MS // 每秒位移（米）
  const dLat = (d * Math.cos(rad)) / M_PER_DEG
  const dLon = (d * Math.sin(rad)) / (M_PER_DEG * Math.cos((lat * Math.PI) / 180))
  return { lon: lon + dLon, lat: lat + dLat }
}

function round5(v: number): number {
  return Math.round(v * 100_000) / 100_000
}

/** 单目标剧本状态（位置自持，随 tick 积分推进） */
interface ScriptTarget {
  id: string
  lon: number
  lat: number
  /** 该 tick 的运动参数与定性（返回 null = 本秒不发点） */
  step: (t: number) => { sog: number; cog: number; flag: TrackPoint['flag']; tags: string[] } | null
}

function makeTargets(): ScriptTarget[] {
  return [
    // T-09 白名单巡逻：绕圈（cog 匀速旋转）
    {
      id: 'T-09',
      lon: 121.55,
      lat: 31.15,
      step: () => ({ sog: 8, cog: (simState.tick * 4) % 360, flag: 'white', tags: [] }),
    },
    // T-17 主线
    {
      id: 'T-17',
      lon: 121.6,
      lat: 31.24,
      step: (t) => {
        const tags: string[] = []
        if (t >= 70) tags.push('geo_violation', 'sharp_turn', 'speed_surge')
        else if (t >= 55) tags.push('sharp_turn', 'speed_surge')
        else if (t >= 40) tags.push('speed_surge')
        const flag: TrackPoint['flag'] = t >= 40 ? 'black' : 'unknown'
        const sog = t >= 40 ? 18.5 : 14
        const cog = t >= 55 ? (t >= 70 ? 230 : 250) : 295
        return { sog, cog, flag, tags }
      },
    },
    // T-21 关AIS 副线
    {
      id: 'T-21',
      lon: 121.56,
      lat: 31.18,
      step: (t) => {
        if (t >= 30 && t < 45) return null // 关AIS：本秒不发点（真静默）
        const tags = t >= 45 && t < 46 ? ['track_resumed'] : []
        return { sog: t >= 45 ? 12 : 10, cog: 90, flag: 'unknown', tags }
      },
    },
  ]
}

let targets: ScriptTarget[] = []

function bjIsoNow(): string {
  // 与后端契约一致：北京时区 ISO 秒级（宿主部署于东八区，直接本地时间）
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}+08:00`
}

async function publishOnce(): Promise<void> {
  const token = getToken?.()
  if (!token) return // 登录间隙：跳过本秒（剧本时间不推进，见 tick 位置）

  const pts: TrackPoint[] = []
  for (const t of targets) {
    const step = t.step(simState.tick)
    if (!step) continue // T-21 关AIS 静默期
    const pos = advance(t.lon, t.lat, step.sog, step.cog)
    t.lon = pos.lon
    t.lat = pos.lat
    pts.push({
      target_id: t.id,
      lon: round5(t.lon),
      lat: round5(t.lat),
      sog: step.sog,
      cog: step.cog,
      ts: bjIsoNow(),
      flag: step.flag,
      anomaly_tags: step.tags,
    })
  }
  if (!pts.length) return

  try {
    await apiRequest<{ accepted: number }>('/api/v3/tracks/publish', {
      method: 'POST',
      body: pts,
      token,
      timeoutMs: 5_000,
    })
    simState.sent += pts.length
  } catch (e) {
    simState.failed += 1
    console.warn('[tracks-sim] 发布失败（下一秒重试）', e)
  }
  simState.tick += 1
}

export function startSimulator(tokenGetter: () => string | null): void {
  if (simState.running) return
  getToken = tokenGetter
  targets = makeTargets()
  simState.running = true
  simState.tick = 0
  simState.sent = 0
  simState.failed = 0
  void publishOnce()
  timer = window.setInterval(() => {
    if (document.hidden) return // 页面隐藏：剧本暂停（不推进 tick）
    void publishOnce()
  }, 1_000)
}

export function stopSimulator(): void {
  if (timer !== undefined) {
    window.clearInterval(timer)
    timer = undefined
  }
  simState.running = false
}

export function useSimulatorState() {
  return readonly(simState)
}
