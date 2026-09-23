// 多选导出纯函数测试：key 生成 / 时间格式化 / markdown 构建（图片内联与降级）/ 文件名
import { describe, it, expect } from 'vitest'
import {
  messageKeyOf,
  formatTs,
  buildChatMarkdown,
  exportMdFileName,
} from '@/modules/chat/utils/exportMarkdown'
import type { ChatMessage } from '@/modules/chat/types'

describe('messageKeyOf', () => {
  it('id 优先（number → string）', () => {
    expect(messageKeyOf({ role: 'user', content: 'x', id: 42 } as ChatMessage)).toBe('42')
  })

  it('无 id 时用 message_uuid 兜底', () => {
    expect(messageKeyOf({ role: 'user', content: 'x', message_uuid: 'u-1' } as ChatMessage)).toBe('u-1')
  })

  it('都无 → 空串（视为不可选）', () => {
    expect(messageKeyOf({ role: 'user', content: 'x' } as ChatMessage)).toBe('')
  })
})

describe('formatTs', () => {
  it('固定时间戳 → YYYY-MM-DD HH:mm:ss（本地时区）', () => {
    const ts = new Date(2026, 7, 19, 14, 5, 9).getTime() // 2026-08-19 14:05:09
    expect(formatTs(ts)).toBe('2026-08-19 14:05:09')
  })

  it('undefined / 0 → 空串', () => {
    expect(formatTs(undefined)).toBe('')
    expect(formatTs(0)).toBe('')
  })
})

describe('buildChatMarkdown', () => {
  const noImage = async () => null

  it('user + assistant 两块以空行分隔，含时间与角色标签头行，按传入顺序', async () => {
    const md = await buildChatMarkdown(
      [
        { role: 'user', content: '你好', ts: new Date(2026, 7, 19, 10, 0, 0).getTime() },
        { role: 'assistant', content: '你好，有什么可以帮你？', ts: new Date(2026, 7, 19, 10, 0, 5).getTime() },
      ] as ChatMessage[],
      noImage,
    )
    const blocks = md.split('\n\n')
    expect(blocks).toHaveLength(2)
    expect(blocks[0].startsWith('[2026-08-19 10:00:00] **我：**\n你好')).toBe(true)
    expect(blocks[1].startsWith('[2026-08-19 10:00:05] **助手：**\n你好，有什么可以帮你？')).toBe(true)
    expect(md.endsWith('\n')).toBe(true)
  })

  it('无 ts 时头行不含时间括号', async () => {
    const md = await buildChatMarkdown([{ role: 'user', content: 'hi' } as ChatMessage], noImage)
    expect(md).toBe('**我：**\nhi\n')
  })

  it('图片：data: 直用 + asset:// 经 resolveImage 解析，正文后逐行输出', async () => {
    const dataUrl = 'data:image/png;base64,QUJD'
    const md = await buildChatMarkdown(
      [{ role: 'user', content: '看图', images: [dataUrl, 'asset://img-1'] } as ChatMessage],
      async (url) => (url === dataUrl ? dataUrl : 'data:image/png;base64,GBQ'),
    )
    expect(md).toContain('看图\n![图片](data:image/png;base64,QUJD)\n![图片](data:image/png;base64,GBQ)')
  })

  it('resolveImage 返 null → 该图降级 [图片导出失败] 占位，不影响其余内容', async () => {
    const md = await buildChatMarkdown(
      [
        { role: 'user', content: '前一条', ts: 1 } as ChatMessage,
        { role: 'user', content: '图', images: ['asset://gone'] } as ChatMessage,
      ],
      noImage,
    )
    const blocks = md.split('\n\n')
    expect(blocks[1]).toBe('**我：**\n图\n[图片导出失败]\n')
    expect(blocks[0]).toContain('前一条')
  })

  it('assistant markdown 正文（表格/代码块语法）原样嵌入不转义', async () => {
    const body = '| a | b |\n|---|---|\n| 1 | 2 |\n\n```py\nprint(1)\n```'
    const md = await buildChatMarkdown([{ role: 'assistant', content: body } as ChatMessage], noImage)
    expect(md).toBe(`**助手：**\n${body}\n`)
  })

  it('content 空白仅图片：头行后直接图片行', async () => {
    const md = await buildChatMarkdown(
      [{ role: 'user', content: '  ', images: ['data:image/gif;base64,R0l'] } as ChatMessage],
      noImage,
    )
    expect(md).toBe('**我：**\n[图片导出失败]\n')
  })
})

describe('exportMdFileName', () => {
  it('格式：聊天记录-YYYYMMDD-HHmmss.md', () => {
    expect(exportMdFileName(new Date(2026, 7, 19, 14, 5, 9))).toBe('聊天记录-20260819-140509.md')
  })

  it('正则匹配（任意时刻）', () => {
    expect(exportMdFileName()).toMatch(/^聊天记录-\d{8}-\d{6}\.md$/)
  })
})
