// 检索纯函数测试：本地打分 / 组内归一化 / 片段构建（转义+高亮）/ 合并排序
import { describe, it, expect } from 'vitest'
import {
  buildDocHit,
  countOccurrences,
  escapeHtml,
  escapeRegExp,
  mergeAndSort,
  normalizeScores,
  stripMarkTags,
} from '@/modules/chat/history/searchUtils'
import type { MineruSearchHit, UnifiedItem } from '@/modules/chat/history/types'

describe('escapeHtml / escapeRegExp / stripMarkTags', () => {
  it('escapeHtml 转义五类危险字符', () => {
    expect(escapeHtml(`<script>alert("x"&&'y')</script>`)).toBe(
      '&lt;script&gt;alert(&quot;x&quot;&amp;&amp;&#39;y&#39;)&lt;/script&gt;',
    )
  })

  it('escapeRegExp 转义正则特殊字符', () => {
    expect(new RegExp(escapeRegExp('a.b(')).test('a.b(')).toBe(true)
    expect(new RegExp(escapeRegExp('a.b(')).test('axb(')).toBe(false)
  })

  it('stripMarkTags 去掉后端注入的 mark 标签（保留内部文本）', () => {
    expect(stripMarkTags('前<mark class="x">关键</mark>后')).toBe('前关键后')
    expect(stripMarkTags('无标签')).toBe('无标签')
  })
})

describe('countOccurrences（chat 本地打分）', () => {
  it('大小写不敏感计数', () => {
    expect(countOccurrences('Abc abc ABC', 'abc')).toBe(3)
  })

  it('零次 / 空关键词', () => {
    expect(countOccurrences('xyz', 'abc')).toBe(0)
    expect(countOccurrences('abc', '')).toBe(0)
  })

  it('不重叠计数：连续命中按步进跳过', () => {
    expect(countOccurrences('aaaa', 'aa')).toBe(2)
  })
})

describe('normalizeScores（组内 min-max 归一化）', () => {
  it('常规：收敛到 [0,1] 且保序', () => {
    expect(normalizeScores([0.2, 0.5, 0.9])).toEqual([0, (0.5 - 0.2) / (0.9 - 0.2), 1])
  })

  it('跨量纲输入各自正确收敛（BM25 无界分数）', () => {
    expect(normalizeScores([3, 15, 27])).toEqual([0, 0.5, 1])
  })

  it('防除零：单条 / 全同分 → 全 1（并列最优不惩罚）', () => {
    expect(normalizeScores([7])).toEqual([1])
    expect(normalizeScores([4, 4, 4])).toEqual([1, 1, 1])
  })

  it('空数组 → 空数组', () => {
    expect(normalizeScores([])).toEqual([])
  })
})

describe('buildDocHit（检索内容：chapter_text 截窗/完整双份）', () => {
  const baseHit: MineruSearchHit = {
    document_id: 42,
    document_title: '手册',
    document_score: 0.8,
    chapters: [
      { chapter_id: 1, chapter_title: '第一章', chapter_text: '第一章的普通正文内容' },
      { chapter_id: 2, chapter_title: '第二章', chapter_text: '第二章的普通正文内容' },
    ],
    sentence_hits: [],
  }

  it('长正文：searchContent 截窗 + 前后省略号，fullContent 完整含首尾', () => {
    const long = '甲'.repeat(200) + '雷达目标' + '乙'.repeat(200)
    const hit: MineruSearchHit = {
      ...baseHit,
      chapters: [{ chapter_id: 1, chapter_title: 'c', chapter_text: long }],
    }
    const built = buildDocHit(hit, '雷达')
    expect(built.searchContent.startsWith('…')).toBe(true)
    expect(built.searchContent.endsWith('…')).toBe(true)
    expect(built.searchContent).toContain('<mark>雷达</mark>')
    // 截窗长度受半径约束（60×2 + 关键词 + mark 标签开销）
    expect(built.searchContent.length).toBeLessThan(200)
    // 展开态：完整正文（不截窗、无省略号）
    expect(built.fullContent).toContain('甲'.repeat(200))
    expect(built.fullContent).toContain('乙'.repeat(200))
    expect(built.fullContent).toContain('<mark>雷达</mark>')
    expect(built.fullContent.length).toBeGreaterThan(400)
  })

  it('短正文：searchContent === fullContent（不截窗）', () => {
    const built = buildDocHit(baseHit, '普通')
    expect(built.searchContent).toBe(built.fullContent)
    expect(built.searchContent).toContain('<mark>普通</mark>')
  })

  it('sentence_hits 选章节：取最高分 chunk 所属章节的 chapter_text', () => {
    const hit: MineruSearchHit = {
      ...baseHit,
      sentence_hits: [
        { chapter_id: 2, chunk_text: '第二章的语义召回片段', score: 0.4 },
        { chapter_id: 1, chunk_text: '第一章的语义召回片段', score: 0.9 },
      ],
    }
    const built = buildDocHit(hit, '第一章')
    expect(built.searchContent).toBe('<mark>第一章</mark>的普通正文内容')
  })

  it('全空（chapters 与 sentence_hits 皆空）：两份均为 ""（模板渲染占位）', () => {
    const hit: MineruSearchHit = {
      ...baseHit,
      chapters: [],
      sentence_hits: [],
    }
    const built = buildDocHit(hit, '雷达')
    expect(built.searchContent).toBe('')
    expect(built.fullContent).toBe('')
  })

  it('XSS 防护：正文先转义再高亮，script 按文本展示（两份都覆盖）', () => {
    const hit: MineruSearchHit = {
      ...baseHit,
      chapters: [
        { chapter_id: 1, chapter_title: 'c', chapter_text: '<script>x</script>安全' },
      ],
    }
    const built = buildDocHit(hit, '安全')
    expect(built.searchContent).not.toContain('<script>')
    expect(built.searchContent).toContain('&lt;script&gt;')
    expect(built.fullContent).not.toContain('<script>')
    expect(built.fullContent).toContain('<mark>安全</mark>')
  })

  it('关键词含正则特殊字符时安全高亮', () => {
    const hit: MineruSearchHit = {
      ...baseHit,
      chapters: [
        { chapter_id: 1, chapter_title: 'c', chapter_text: '编号 a.b( 出现两次 a.b(' },
      ],
    }
    const built = buildDocHit(hit, 'a.b(')
    expect(built.searchContent.match(/<mark>a\.b\(<\/mark>/g)?.length).toBe(2)
    expect(built.fullContent.match(/<mark>a\.b\(<\/mark>/g)?.length).toBe(2)
  })

  it('空关键词：仅转义不高亮', () => {
    const built = buildDocHit(baseHit, '  ')
    expect(built.searchContent).not.toContain('<mark>')
    expect(built.fullContent).not.toContain('<mark>')
  })

  it('后端注入的 <mark> 先剥离再自行高亮（防双高亮）', () => {
    const hit: MineruSearchHit = {
      ...baseHit,
      chapters: [
        { chapter_id: 1, chapter_title: 'c', chapter_text: '第<mark>一</mark>章正文' },
      ],
    }
    // 未剥离会得到「第&lt;mark&gt;<mark>一</mark>&lt;/mark&gt;章正文」式嵌套脏 HTML
    expect(buildDocHit(hit, '一').fullContent).toBe('第<mark>一</mark>章正文')
  })

  it('documentId / documentTitle 透传', () => {
    const built = buildDocHit(baseHit, '普通')
    expect(built.documentId).toBe(42)
    expect(built.documentTitle).toBe('手册')
  })
})

describe('mergeAndSort（分数降序 + tie-break）', () => {
  const chatItem = (id: number, created: string, score: number): UnifiedItem => ({
    source: 'chat',
    score,
    rawScore: score,
    item: {
      thread_id: 't',
      thread_title: null,
      message_id: id,
      role: 'user',
      content_snippet: 's',
      created_at: created,
    },
  })
  const docItem = (docId: number, score: number, source: 'fulltext' | 'semantic' = 'fulltext'): UnifiedItem => ({
    source,
    score,
    rawScore: score,
    doc: {
      documentId: docId,
      documentTitle: `doc${docId}`,
      chapterTitle: null,
      snippet: 's',
    },
  })

  it('跨来源按归一分降序混合', () => {
    const sorted = mergeAndSort([chatItem(1, '2026-01-01', 0.2), docItem(2, 1), docItem(3, 0.5, 'semantic')])
    expect(sorted.map((x) => x.source)).toEqual(['fulltext', 'semantic', 'chat'])
  })

  it('同分 tie-break：chat 时间新→旧，doc 与混合保持输入序（稳定）', () => {
    const old = chatItem(1, '2026-01-01T00:00:00', 0.5)
    const newer = chatItem(2, '2026-06-01T00:00:00', 0.5)
    const doc1 = docItem(10, 0.5)
    const doc2 = docItem(20, 0.5)
    const sorted = mergeAndSort([old, doc1, doc2, newer])
    expect(sorted[0]).toBe(newer) // chat 最新最前
    expect(sorted.slice(1)).toEqual([old, doc1, doc2]) // 其余保持输入相对顺序
  })

  it('同一文档被全文+语义同时命中：两条独立条目并存', () => {
    const sorted = mergeAndSort([docItem(7, 0.3, 'fulltext'), docItem(7, 0.9, 'semantic')])
    expect(sorted).toHaveLength(2)
    expect(sorted.map((x) => x.source)).toEqual(['semantic', 'fulltext'])
  })
})
