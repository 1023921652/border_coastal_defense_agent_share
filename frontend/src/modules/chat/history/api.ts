// 文档检索 API 客户端：/v1/mineru_rag/* 的检索 + markdown 下载三端点。
// 所有方法返 Promise；错误已由 client.ts 响应拦截器标准化为 ApiError。
// 限流：后端 mineru 检索按分钟限流，429 响应带 Retry-After（ApiError.retryAfter）。
import { getClient } from '@/core/http/client'
import type { DocumentMarkdown, MineruSearchHit } from './types'

/**
 * POST /v1/mineru_rag/search —— dense 语义父子检索。
 * query 由调用方保证非空（面板层已 trim + 长度校验）。
 */
export async function searchMineruSemantic(
  query: string,
  opts: { signal?: AbortSignal } = {},
): Promise<MineruSearchHit[]> {
  const { data } = await getClient().post<MineruSearchHit[]>(
    '/v1/mineru_rag/search',
    { query },
    { signal: opts.signal },
  )
  return data
}

/** POST /v1/mineru_rag/search/fulltext —— BM25 全文检索。 */
export async function searchMineruFulltext(
  query: string,
  opts: { signal?: AbortSignal } = {},
): Promise<MineruSearchHit[]> {
  const { data } = await getClient().post<MineruSearchHit[]>(
    '/v1/mineru_rag/search/fulltext',
    { query },
    { signal: opts.signal },
  )
  return data
}

/**
 * GET /v1/mineru_rag/documents/{id}/markdown —— 拉取整篇 markdown（JSON 响应）。
 * 跨租户 404 / Milvus 不可达 503 / 空文档 markdown=""，均经 ApiError 标准化上抛。
 */
export async function fetchDocumentMarkdown(
  documentId: number,
  opts: { signal?: AbortSignal } = {},
): Promise<DocumentMarkdown> {
  const { data } = await getClient().get<DocumentMarkdown>(
    `/v1/mineru_rag/documents/${encodeURIComponent(documentId)}/markdown`,
    { signal: opts.signal },
  )
  return data
}
