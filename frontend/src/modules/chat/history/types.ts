// 检索子模块类型：统一三来源（聊天记录 / 全文 / 语义）结果模型 + mineru 响应最小集。
// 注：mineru 端点类型在此自建而非复用 knowledge 域——chat/history 与 knowledge 是
// 跨树兄弟模块（架构测试禁止 import），HTTP 契约重复声明换取模块边界完整。
import type { SearchResultItem } from '@/modules/chat/types'

/** 搜索来源 key（与复选框一一对应） */
export type SourceKey = 'chat' | 'fulltext' | 'semantic'

/** POST /v1/mineru_rag/search(/fulltext) 响应条目（前端消费的最小字段集） */
export interface MineruSearchHit {
  document_id: number
  document_title: string
  document_score: number
  chapters: Array<{
    chapter_id: number
    chapter_title: string
    chapter_text: string
  }>
  sentence_hits: Array<{
    chapter_id: number
    chunk_text: string
    score: number
  }>
}

/** GET /v1/mineru_rag/documents/{id}/markdown 响应 */
export interface DocumentMarkdown {
  document_id: number
  document_title: string
  markdown: string // 空字符串 = 无 chapter 可下载
  chapter_count: number
}

/** 文档命中（「检索内容」行为可直接 v-html 的 HTML：章节 chapter_text 截窗/完整两份） */
export interface DocHit {
  documentId: number
  documentTitle: string
  /** 收起态：命中章节正文截窗口径（~120 字符 + 省略号）；无可用文本时为 ''（模板渲染占位） */
  searchContent: string
  /** 展开态：完整 chapter_text（与 searchContent 同源不截窗） */
  fullContent: string
}

/**
 * 统一结果条目（discriminated union）：
 * - score：组内 min-max 归一化分（**仅作跨来源合并排序标尺**，不用于展示——
 *   min-max 会把组内最高分强制变 1.00、最低分强制变 0.00，展示具有误导性）
 * - rawScore：界面展示值（doc=后端 document_score：语义 COSINE 0~1 / 全文 BM25 无界；
 *   chat=关键词命中次数整数）
 */
export type UnifiedItem =
  | { source: 'chat'; score: number; rawScore: number; item: SearchResultItem }
  | { source: 'fulltext' | 'semantic'; score: number; rawScore: number; doc: DocHit }
