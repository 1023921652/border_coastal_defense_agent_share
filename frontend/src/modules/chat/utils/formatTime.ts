/**
 * 微信风格聊天时间分隔符格式化（纯函数，无副作用）。
 *
 * 显示规则：
 * - 与「上一条已显示分隔符的消息」间隔 < 5 分钟 → 不显示（返回 null）
 * - 今天 → HH:mm
 * - 昨天 → 昨天 HH:mm
 * - 本周（前天到 6 天前） → 周X HH:mm
 * - 7 天前及更早 → YYYY/MM/DD HH:mm
 *
 * 时区：本地时区（项目约定：本地即北京时间，无需 UTC 转换）
 */

const FIVE_MIN = 5 * 60 * 1000
const DAY = 24 * 60 * 60 * 1000
const WEEK_LABEL = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n)
}

function startOfDay(ts: number): number {
  const d = new Date(ts)
  d.setHours(0, 0, 0, 0)
  return d.getTime()
}

function formatHHmm(ts: number): string {
  const d = new Date(ts)
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

function formatYMDHM(ts: number): string {
  const d = new Date(ts)
  return `${d.getFullYear()}/${pad2(d.getMonth() + 1)}/${pad2(d.getDate())} ${formatHHmm(ts)}`
}

/**
 * 决定是否在 currentTs 处插入时间分隔符。
 *
 * @param currentTs 当前消息时间戳（unix ms）
 * @param prevShownTs 上一条**已显示分隔符**的消息时间戳；首条或 prev 为非法时传 undefined
 * @returns 分隔符文本；null 表示不显示
 *
 * 异常处理：
 * - currentTs 非法（undefined / NaN / <=0）→ 返 null（防御后端异常数据 / optimistic 消息缺 ts）
 * - prevShownTs 非法 → 当作"首条"处理，正常显示
 */
export function shouldShowTimeSeparator(
  currentTs: number | undefined,
  prevShownTs: number | undefined,
): string | null {
  // 1. 校验当前 ts
  if (currentTs === undefined || !Number.isFinite(currentTs) || currentTs <= 0) {
    return null
  }

  // 2. 间隔判定：< 5 分钟不显示（仅当 prevShownTs 合法时）
  if (
    prevShownTs !== undefined &&
    Number.isFinite(prevShownTs) &&
    prevShownTs > 0 &&
    currentTs - prevShownTs < FIVE_MIN
  ) {
    return null
  }

  // 3. 日期分类（基于当前消息本地日期 vs 今天本地日期）
  const todayStart = startOfDay(Date.now())
  const yesterdayStart = todayStart - DAY
  const weekAgoStart = todayStart - 6 * DAY // 含今天在内的过去 7 天起点

  if (currentTs >= todayStart) {
    return formatHHmm(currentTs)
  }
  if (currentTs >= yesterdayStart) {
    return `昨天 ${formatHHmm(currentTs)}`
  }
  if (currentTs >= weekAgoStart) {
    return `${WEEK_LABEL[new Date(currentTs).getDay()]} ${formatHHmm(currentTs)}`
  }
  return formatYMDHM(currentTs)
}
