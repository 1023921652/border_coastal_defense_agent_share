// 聊天记录多选导出：消息集合 → 自包含 markdown 文档（图片 base64 内联）
import type { ChatMessage } from '@/modules/chat/types'

/** 消息稳定 key（与 MessageList 渲染 key 同源：id 优先，uuid 兜底；都无返回 ''
 * ——空 key 视为不可选，防多条碰撞） */
export function messageKeyOf(m: ChatMessage): string {
  return String(m.id ?? m.message_uuid ?? '')
}

/** ts(ms) → 'YYYY-MM-DD HH:mm:ss' 本地时间；无 ts 返回 '' */
export function formatTs(ts?: number): string {
  if (!ts) return ''
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** Blob → data URL（FileReader，图片内联导出用） */
export function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result))
    r.onerror = () => reject(r.error ?? new Error('blobToDataUrl failed'))
    r.readAsDataURL(blob)
  })
}

const ROLE_LABEL: Record<string, string> = { user: '我', assistant: '助手' }

/**
 * 选中消息（按传入顺序）→ md 全文。
 *
 * 每条一个块：'[时间] **我：**' 头行 + 正文（assistant 正文本就是 markdown 源码，
 * 原样嵌入）+ 图片行；块间空行。resolveImage 注入（依赖倒置，测试可 mock）：
 * url → data URL；返回 null = 该图降级 '[图片导出失败]' 占位，不中断整体导出。
 */
export async function buildChatMarkdown(
  messages: ChatMessage[],
  resolveImage: (url: string) => Promise<string | null>,
): Promise<string> {
  const blocks: string[] = []
  for (const m of messages) {
    const label = ROLE_LABEL[m.role] ?? m.role
    const ts = formatTs(m.ts)
    const lines = [ts ? `[${ts}] **${label}：**` : `**${label}：**`]
    const body = (m.content ?? '').trim()
    if (body) lines.push(body)
    for (const url of m.images ?? []) {
      const dataUrl = await resolveImage(url)
      lines.push(dataUrl ? `![图片](${dataUrl})` : '[图片导出失败]')
    }
    blocks.push(lines.join('\n'))
  }
  return blocks.join('\n\n') + '\n'
}

/** → '聊天记录-20260819-140505.md' */
export function exportMdFileName(now: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `聊天记录-${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}.md`
}
