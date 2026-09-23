// 文件 → base64 + 大小校验
// 用于：图片上传 / 知识库文档上传 / 语音 WAV
const MAX_IMAGE_BYTES = 5 * 1024 * 1024  // 5MB
const MAX_DOC_BYTES = 50 * 1024 * 1024   // 50MB（与后端 MINERU_MAX_UPLOAD_BYTES 对齐）

export interface ReadFileResult {
  base64: string  // 不带 data: 前缀
  mime: string
  size: number
  name: string
}

export function readFileAsBase64(file: File): Promise<ReadFileResult> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = reader.result as string
      // data:image/jpeg;base64,xxxxx
      const m = result.match(/^data:([^;]+);base64,(.*)$/)
      if (!m) {
        reject(new Error('invalid data URL'))
        return
      }
      resolve({
        base64: m[2],
        mime: m[1],
        size: file.size,
        name: file.name,
      })
    }
    reader.onerror = () => reject(reader.error || new Error('read error'))
    reader.readAsDataURL(file)
  })
}

export function validateImage(file: File): Error | null {
  if (!file.type.startsWith('image/')) {
    return new Error('仅支持图片文件')
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return new Error(`图片过大：${(file.size / 1024 / 1024).toFixed(1)}MB > 5MB`)
  }
  return null
}

export function validateDocument(file: File): Error | null {
  const allowed = ['.pdf', '.docx', '.doc', '.txt', '.md']
  const ok = allowed.some((ext) => file.name.toLowerCase().endsWith(ext))
  if (!ok) {
    return new Error(`仅支持：${allowed.join(' / ')}`)
  }
  if (file.size > MAX_DOC_BYTES) {
    return new Error(`文档过大：${(file.size / 1024 / 1024).toFixed(1)}MB > 50MB`)
  }
  return null
}
