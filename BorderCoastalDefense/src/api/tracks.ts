// 增量航迹模拟器：1Hz 剧本状态机 → POST /api/v3/tracks/publish
//
// 推送契约 UpstreamEventStream（表1-1~1-4）：{batch_timestamp, targets[]}，
// 目标增量含 timestamp(int UTC 秒)/name/type/iff/rcs/position{x,y,lon,lat,alt}/
// motion{speed m/s, heading 0-360}/domain。旧 flag/anomaly_tags 打标废除——
// 几何与运动判定全在 operator，模拟器只推原始数据。
//
// 坐标系（与 backend tracks/scenario.py 同基准）：原点=指挥所 (121.62, 31.20)，
// x 东 y 北，单位 km；核心禁区=原点圆 r10km，外围警戒带 baseline y=6km 宽 5km。
// 剧本（几何真演，判定在 operator）：
// - T-09 我方巡逻艇（friendly）：西侧警戒带内 (−12, 6) 绕圈 8kn（P2 背景）
// - T-17 主线导弹快艇：东南 (9.5, −5) 起步 12kn@300°；t≥40 加速 40kn 高速
//   突防且 iff 切 hostile（旧 black 语义）→ 约 75s 越核心禁区（P0）
// - T-21 副线渔船（unknown）：东侧警戒带内 (12, 7) 小圈徘徊 5kn（侦察倾向）；
//   t∈[30,45) rcs 0.8→0.05（关闭合作应答器，演示隐身衰减）
//
// token 每秒现取（silentAuth 旋转刷新，不缓存）；页面隐藏时剧本暂停
// （tick 不推进，防后端 Registry 时间窗空洞）。
import { reactive, readonly } from 'vue'
import { apiRequest } from './http'

export type Iff = 'friendly' | 'hostile' | 'unknown'

export interface UpstreamTargetIncrement {
  timestamp: number
  target_id: string
  name: string
  type: string
  iff: Iff
  rcs: number
  position: { x: number; y: number; lon: number; lat: number; alt: number }
  motion: { speed: number; heading: number }
  domain: 'air' | 'vessel'
}

export interface UpstreamEventStream {
  batch_timestamp: number
  targets: UpstreamTargetIncrement[]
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

// 经纬度换算基准（backend app/agent/tracks/scenario.py ORIGIN_LON/LAT）
const ORIGIN_LON = 121.62
const ORIGIN_LAT = 31.2
const M_PER_DEG = 111_320
const COS_LAT = Math.cos((ORIGIN_LAT * Math.PI) / 180)
// 1 kn ≈ 0.5144 m/s（演示精度足够，不做椭球修正）
const KN_MS = 0.5144

function round(v: number, digits: number): number {
  const f = 10 ** digits
  return Math.round(v * f) / f
}

/** 笛卡尔 km → 经纬度（x 东 y 北，原点=指挥所） */
function toLonLat(x: number, y: number): { lon: number; lat: number } {
  return {
    lon: ORIGIN_LON + (x * 1000) / (M_PER_DEG * COS_LAT),
    lat: ORIGIN_LAT + (y * 1000) / M_PER_DEG,
  }
}

/** 笛卡尔积分：speedMs m/s 沿 heading（0=北顺时针）推进 1s，单位 km */
function advance(x: number, y: number, speedMs: number, headingDeg: number): { x: number; y: number } {
  const rad = (headingDeg * Math.PI) / 180
  const dx = (speedMs * Math.sin(rad)) / 1000
  const dy = (speedMs * Math.cos(rad)) / 1000
  return { x: x + dx, y: y + dy }
}

/** 单目标剧本状态（笛卡尔位置自持，随 tick 积分推进） */
interface ScriptTarget {
  id: string
  name: string
  type: string
  domain: 'air' | 'vessel'
  x: number
  y: number
  alt: number
  /** 该 tick 的运动/敌我/雷达截面参数（返回 null = 本秒不发点） */
  step: (t: number) => { sogKn: number; heading: number; iff: Iff; rcs: number } | null
}

function makeTargets(): ScriptTarget[] {
  return [
    // T-09 我方巡逻艇：警戒带内绕圈（cog 匀速旋转）
    {
      id: 'T-09',
      name: '海巡巡逻艇',
      type: 'patrol',
      domain: 'vessel',
      x: -12,
      y: 6,
      alt: 0,
      step: () => ({ sogKn: 8, heading: (simState.tick * 4) % 360, iff: 'friendly', rcs: 5.5 }),
    },
    // T-17 主线：东南起步 → t≥40 高速突防 + iff 切 hostile → ~75s 越核心禁区
    {
      id: 'T-17',
      name: '不明导弹快艇',
      type: 'missile_boat',
      domain: 'vessel',
      x: 9.5,
      y: -5,
      alt: 0,
      step: (t) => {
        const surge = t >= 40
        return {
          sogKn: surge ? 40 : 12,
          heading: 300,
          iff: surge ? 'hostile' : 'unknown',
          rcs: 0.4,
        }
      },
    },
    // T-21 副线渔船：警戒带内小圈徘徊；30-45s 关应答器（rcs 调小演示隐身衰减）
    {
      id: 'T-21',
      name: '近海渔船',
      type: 'fishing',
      domain: 'vessel',
      x: 12,
      y: 7,
      alt: 0,
      step: (t) => ({
        sogKn: 5,
        heading: (simState.tick * 6) % 360,
        iff: 'unknown',
        rcs: t >= 30 && t < 45 ? 0.05 : 0.8,
      }),
    },
  ]
}

let targets: ScriptTarget[] = []

async function publishOnce(): Promise<void> {
  const token = getToken?.()
  if (!token) return // 登录间隙：跳过本秒（剧本时间不推进，见 tick 位置）

  const pts: UpstreamTargetIncrement[] = []
  const ts = Math.floor(Date.now() / 1000) // int UTC 秒（后端 TTL 与 time.time() 同基）
  for (const t of targets) {
    const step = t.step(simState.tick)
    if (!step) continue
    const pos = advance(t.x, t.y, step.sogKn * KN_MS, step.heading)
    t.x = pos.x
    t.y = pos.y
    const ll = toLonLat(t.x, t.y)
    pts.push({
      timestamp: ts,
      target_id: t.id,
      name: t.name,
      type: t.type,
      iff: step.iff,
      rcs: step.rcs,
      position: {
        x: round(t.x, 3),
        y: round(t.y, 3),
        lon: round(ll.lon, 6),
        lat: round(ll.lat, 6),
        alt: t.alt,
      },
      motion: { speed: round(step.sogKn * KN_MS, 2), heading: step.heading },
      domain: t.domain,
    })
  }
  if (!pts.length) return

  const stream: UpstreamEventStream = { batch_timestamp: ts, targets: pts }
  try {
    await apiRequest<{ accepted: number }>('/api/v3/tracks/publish', {
      method: 'POST',
      body: stream,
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
