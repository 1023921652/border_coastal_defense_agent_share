// 剪贴板工具：navigator.clipboard 主路径 + execCommand 兜底
//
// 主路径：navigator.clipboard.writeText（HTTPS / localhost / secure context）
// 兜底：临时 textarea + execCommand('copy')（兼容 embed 跨域 iframe / 旧浏览器 / 非 HTTPS）
//
// 设计原则：
// - 调用方只关心成功 / 失败（boolean），不关心降级路径
// - 主路径异常时静默走兜底，不打扰用户
// - 兜底 textarea 必须 off-screen + remove，不污染 DOM
// - execCommand 已 deprecated 但仍广泛可用，作为最后保障
/**
 * 复制文本到剪贴板。
 *
 * @param text 待复制内容
 * @returns 是否成功（两条路径都失败时返回 false，调用方应提示用户手动选择）
 */
export async function copyText(text: string): Promise<boolean> {
  // 主路径：navigator.clipboard（要求 secure context）
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 权限拒绝 / AbortError / SecurityError → 走兜底
    }
  }

  // 兜底：临时 textarea + execCommand（兼容 iframe / 旧浏览器）
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    // 放到屏幕外，避免视觉跳动；fixed 定位防止移动端键盘弹出
    ta.style.position = 'fixed'
    ta.style.top = '-9999px'
    ta.style.left = '0'
    ta.style.opacity = '0'
    // 防止 iOS Safari 自动缩放：font-size >= 16px
    ta.style.fontSize = '16px'
    document.body.appendChild(ta)
    // focus + select 必须双调（部分浏览器 focus 不展开 selection）
    ta.focus()
    ta.select()
    // iOS Safari 需要创建 Range 才能选中
    if (navigator.userAgent.match(/ipad|iphone/i)) {
      const range = document.createRange()
      range.selectNodeContents(ta)
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(range)
      ta.setSelectionRange(0, text.length)
    }
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}
