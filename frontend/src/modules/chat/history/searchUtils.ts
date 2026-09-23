// 检索结果处理纯函数：本地打分 / 组内归一化 / 片段构建（转义+高亮）/ 合并排序。
// 全部无副作用，单测见 test/modules/chat/history/searchUtils.test.ts。
import type { DocHit, MineruSearchHit, UnifiedItem } from './types'

/** HTML 转义（v-html 渲染 mineru 文本前的强制步骤，防 XSS） */
export function escapeHtml(s: string): string {
  return s
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}

/** regex 特殊字符转义（关键词进正则前包装） */
export function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** 去掉后端注入的 <mark> 标签（本地打分时避免标签文本干扰计数） */
export function stripMarkTags(s: string): string {
  return s.replace(/<\/?mark[^>]*>/gi, '')
}

/** 大小写不敏感子串计数（chat 本地打分：关键词命中数） */
export function countOccurrences(haystack: string, needle: string): number {
  if (!needle) return 0
  let count = 0
  let idx = haystack.toLowerCase().indexOf(needle.toLowerCase())
  while (idx !== -1) {
    count++
    idx = haystack.toLowerCase().indexOf(needle.toLowerCase(), idx + needle.length)
  }
  return count
}

/**
 * 组内 min-max 归一化到 [0,1]（跨量纲统一标尺）：
 * - 三来源原始分量纲不可比（dense ~[0,1] / BM25 无界 / 词频小整数），
 *   仅在同一来源返回集内归一，不跨组混原始分
 * - 防除零：长度 ≤1 或极差为 0 → 该组全部 1（并列最优，不因无法区分而惩罚）
 * - 单调保序：组内排序与原始分排序一致
 * - **仅用于 mergeAndSort 跨来源合并排序，不用于界面展示**——min-max 会把组内
 *   最高分强制变 1.00、最低分强制变 0.00（单条恒 1.00），展示用 rawScore 真实分
 */
export function normalizeScores(raw: number[]): number[] {
  if (raw.length === 0) return []
  if (raw.length === 1) return [1]
  const min = Math.min(...raw)
  const max = Math.max(...raw)
  if (max === min) return raw.map(() => 1)
  return raw.map((x) => (x - min) / (max - min))
}

/** 截窗半径：片段围绕首个关键词命中，前后各取 ~60 字符 */
const SNIPPET_RADIUS = 60

/** escapeHtml 后按关键词包 <mark>（关键词也需 escapeHtml 才能匹配已转义文本；空关键词仅转义） */
function highlightEscaped(text: string, keyword: string): string {
  const escaped = escapeHtml(text)
  const kw = keyword.trim()
  if (!kw) return escaped
  const escapedKw = escapeHtml(kw)
  const re = new RegExp(escapeRegExp(escapedKw), 'gi')
  return escaped.replace(re, (m) => `<mark>${m}</mark>`)
}

/**
 * 构建 doc 命中的「检索内容」（v-html 消费，chapter_text 截窗/完整两份）：
 * - 章节选择：sentence_hits 最高分 chunk 所属章节 → 无 hits/找不到回退 chapters[0]
 * - 展示文本只用该章节的 chapter_text（不用 chunk_text / chapter_title）
 * - 收起态 searchContent 超长围绕首个关键词命中截窗（~120 字符 + 省略号）；
 *   展开态 fullContent 为完整正文
 * - 后端可能注入 <mark>，先 stripMarkTags 剥离再自行高亮（防双高亮 / 标签文本化）；
 *   先 escapeHtml 再包 <mark>（关键词经 escapeRegExp + 转义后匹配），安全高亮
 */
export function buildDocHit(hit: MineruSearchHit, keyword: string): DocHit {
  const bestChunk =
    hit.sentence_hits.length > 0
      ? [...hit.sentence_hits].sort((a, b) => b.score - a.score)[0]
      : null
  // 章节选择：最高分 chunk 所属章节 → 找不到/无 hits 回退 chapters[0]
  const chapter =
    (bestChunk
      ? hit.chapters.find((c) => c.chapter_id === bestChunk.chapter_id)
      : undefined) ?? hit.chapters[0] ?? null

  const base = { documentId: hit.document_id, documentTitle: hit.document_title }

  // 完整正文 = 展开态
  const sourceText = stripMarkTags(chapter?.chapter_text ?? '')
  const fullContent = highlightEscaped(sourceText, keyword)

  // 收起态：超长围绕首个关键词命中截窗（未命中从头截），非全文补省略号
  let text = sourceText
  let prefix = ''
  let suffix = ''
  if (text.length > SNIPPET_RADIUS * 2 + Math.max(keyword.length, 1)) {
    const lower = text.toLowerCase()
    const kw = keyword.toLowerCase()
    const hitPos = kw ? lower.indexOf(kw) : -1
    const start =
      hitPos >= 0
        ? Math.max(0, hitPos - SNIPPET_RADIUS)
        : 0 // 未命中关键词：从头截
    const end = Math.min(text.length, start + SNIPPET_RADIUS * 2)
    text = text.slice(start, end)
    if (start > 0) prefix = '…'
    if (end < sourceText.length) suffix = '…'
  }

  return { ...base, searchContent: highlightEscaped(prefix + text + suffix, keyword), fullContent }
}

/**
 * 合并排序（显式全序键，decorate-sort-undecorate 保证确定性）：
 * 1. score（归一分）降序 —— 主序
 * 2. 同分：聊天记录优先于文档（可跳转交互的条目更靠前）
 * 3. 同分且均为聊天记录：created_at 新→旧（ISO 8601 字典序即时间序，空串排后）
 * 4. 其余并列：输入序（doc 输入序 = 后端返回序，后端已按相关性降序）
 *
 * 注：不用「仅 chat-chat 比时间 + 其余返回 0」的 comparator——那会破坏传递性
 * （chat 时间序 vs doc 输入序不可比），非传递 comparator 在排序算法下结果不确定。
 */
export function mergeAndSort(items: UnifiedItem[]): UnifiedItem[] {
  return items
    .map((it, idx) => ({ it, idx }))
    .sort((a, b) => {
      if (a.it.score !== b.it.score) return b.it.score - a.it.score
      if (a.it.source === 'chat' && b.it.source === 'chat') {
        const ta = a.it.item.created_at ?? ''
        const tb = b.it.item.created_at ?? ''
        if (ta !== tb) return tb < ta ? -1 : 1
        return a.idx - b.idx // 同分同时间：输入序
      }
      if (a.it.source === 'chat') return -1 // 同分：聊天记录优先（可跳转交互）
      if (b.it.source === 'chat') return 1
      return a.idx - b.idx // 双 doc 并列：输入序（= 后端返回序）
    })
    .map((x) => x.it)
}
