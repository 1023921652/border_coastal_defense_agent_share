// Blob 下载辅助：把后端返回的二进制流保存为本地文件
// 用途：工作空间导出 zip / 单文档下载 / 图片下载

/**
 * 把 Blob 保存为本地文件。
 * 用 <a> 标签触发下载，避免 window.open 被浏览器拦截。
 *
 * @param blob 二进制数据
 * @param filename 保存的文件名（含扩展名）
 */
export function saveBlobAs(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.rel = 'noopener'
    // 不 append 到 DOM 也能触发下载，但加 click 后兼容性更好
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
  } finally {
    // 延迟释放，避免某些浏览器在 click 后立即 revoke 导致下载失败
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}

/**
 * 从 Content-Disposition header 解析文件名（支持 RFC 5987 UTF-8 编码）。
 *
 * 例：
 *   attachment; filename="export.zip"
 *   attachment; filename*=UTF-8''%E5%AF%BC%E5%87%BA.zip
 */
export function parseFilenameFromHeader(disposition: string | undefined): string | null {
  if (!disposition) return null
  // 优先 filename*=UTF-8''<pct-encoded>
  const star = /filename\*=([^;]+)/i.exec(disposition)
  if (star) {
    const raw = star[1].trim().replace(/^UTF-8''/i, '')
    try {
      return decodeURIComponent(raw)
    } catch {
      return raw
    }
  }
  // fallback: filename="xxx"
  const plain = /filename="?([^";]+)"?/i.exec(disposition)
  return plain ? plain[1].trim() : null
}
