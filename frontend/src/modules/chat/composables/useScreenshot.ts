// 截图：动态 import html2canvas（不在主 bundle，按需加载）
// 14 个关键词触发截图后追加到输入栏（v3 行为）
const SCREENSHOT_KEYWORDS = [
  '截图', '截屏', '屏幕', '当前画面', '保存当前',
  'screenshot', 'capture', 'screen', 'snapshot',
  '快照', '当前界面', '界面截图', '现在画面', '抓图',
]

export function shouldTriggerScreenshot(text: string): boolean {
  const lower = text.toLowerCase()
  return SCREENSHOT_KEYWORDS.some((k) => lower.includes(k.toLowerCase()))
}

export async function captureVisibleViewport(): Promise<string | null> {
  // html2canvas 不支持跨域；embed 模式下宿主页不能截，只能截 panel
  try {
    const { default: html2canvas } = await import('html2canvas')
    const target = document.querySelector('.ba-v3-panel') as HTMLElement | null
    if (!target) return null
    const canvas = await html2canvas(target, {
      // 画布兜底底色跟随主题 page.bg（浅色主题截图边缘不再出现深色带）；
      // 读取失败 / 非 #hex 时回退深色（html2canvas 的 backgroundColor 必须能解析）
      backgroundColor: resolvePageBg(),
      logging: false,
      useCORS: true,
      scale: window.devicePixelRatio || 1,
    })
    // data:image/jpeg;base64,xxxx
    return canvas.toDataURL('image/jpeg', 0.85)
  } catch (e) {
    console.warn('[screenshot] html2canvas failed:', e)
    return null
  }
}

function resolvePageBg(): string {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue('--ba-page-bg').trim()
    return /^#[0-9a-f]{6}$/i.test(v) ? v : '#0f172a'
  } catch {
    return '#0f172a'
  }
}
