// Chat History v2 + 资产 API 客户端
// 所有方法返 Promise；错误已由 client.ts 响应拦截器标准化为 ApiError
import { getClient } from '@/core/http/client'
import type {
  AssetDeleteResult,
  AssetUploadResponse,
  ImportReq,
  ImportResult,
  MessageCursorPage,
  MessageListPage,
  SearchResultPage,
  SessionDetail,
  SessionListPage,
} from '@/modules/chat/types'

// ============ Sessions ============
export async function listSessions(params: {
  keyword?: string
  pinnedOnly?: boolean
  includeArchived?: boolean
  page?: number
  pageSize?: number
} = {}): Promise<SessionListPage> {
  const { data } = await getClient().get('/v1/chat/sessions', {
    params: {
      keyword: params.keyword || undefined,
      pinned_only: params.pinnedOnly || undefined,
      include_archived: params.includeArchived || undefined,
      page: params.page ?? 1,
      page_size: params.pageSize ?? 20,
    },
  })
  return data
}

export async function getSession(threadId: string): Promise<SessionDetail> {
  const { data } = await getClient().get(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}`,
  )
  return data
}

export async function updateSession(
  threadId: string,
  fields: {
    title?: string
    tags?: string[]
    pinned?: boolean
    archived?: boolean
  },
): Promise<SessionDetail> {
  const { data } = await getClient().patch(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}`,
    fields,
  )
  return data
}

export async function deleteSession(threadId: string): Promise<{
  deleted: boolean
  thread_id: string
  message_count: number
}> {
  const { data } = await getClient().delete(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}`,
  )
  return data
}

// ============ Messages ============
export async function listMessages(
  threadId: string,
  opts: {
    page?: number
    pageSize?: number
  } = {},
): Promise<MessageListPage> {
  const { data } = await getClient().get(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/messages`,
    { params: { page: opts.page ?? 1, page_size: opts.pageSize ?? 50 } },
  )
  return data
}

export async function listMessagesCursor(
  threadId: string,
  opts: {
    before?: string | null
    pageSize?: number
  } = {},
): Promise<MessageCursorPage> {
  const params: Record<string, unknown> = {
    page_size: opts.pageSize ?? 30,
  }
  if (opts.before) params.before = opts.before
  const { data } = await getClient().get(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/messages`,
    { params },
  )
  return data
}

// ============ Assets ============
export interface UploadProgress {
  loaded: number
  total: number
  pct: number                 // 0..1
}

export async function uploadAsset(
  threadId: string,
  blob: Blob,
  opts: {
    sha256?: string
    onProgress?: (p: UploadProgress) => void
    signal?: AbortSignal
  } = {},
): Promise<AssetUploadResponse> {
  const form = new FormData()
  form.append('file', blob, 'image.bin')
  const headers: Record<string, string> = {
    'Content-Type': 'multipart/form-data',
  }
  if (opts.sha256) headers['X-Asset-Sha256'] = opts.sha256

  const { data } = await getClient().post(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/assets`,
    form,
    {
      headers,
      signal: opts.signal,
      onUploadProgress: (e) => {
        if (opts.onProgress && e.total) {
          opts.onProgress({
            loaded: e.loaded,
            total: e.total,
            pct: e.loaded / e.total,
          })
        }
      },
    },
  )
  return data
}

export async function downloadAsset(
  threadId: string,
  assetId: string,
  opts: {
    signal?: AbortSignal
    rangeHeader?: string
  } = {},
): Promise<Blob> {
  const headers: Record<string, string> = {}
  if (opts.rangeHeader) headers['Range'] = opts.rangeHeader
  const { data } = await getClient().get(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/assets/${encodeURIComponent(assetId)}`,
    {
      responseType: 'blob',
      signal: opts.signal,
      headers,
    },
  )
  return data
}

export async function deleteAsset(
  threadId: string,
  assetId: string,
): Promise<AssetDeleteResult> {
  const { data } = await getClient().delete(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/assets/${encodeURIComponent(assetId)}`,
  )
  return data
}

// ============ Import（迁移）============
export async function importSessions(
  payload: ImportReq,
): Promise<ImportResult> {
  const { data } = await getClient().post(
    '/v1/chat/sessions/import',
    payload,
  )
  return data
}

// ============ Delete messages（多选删除）============
/**
 * DELETE /v1/chat/sessions/{thread_id}/messages
 * - message_ids 为后端 MySQL id（number）；本地 local-* 消息不发请求
 * - 幂等：不存在 / 非本人会话的 id 静默跳过，返回实际删除数
 */
export async function deleteMessages(
  threadId: string,
  messageIds: number[],
): Promise<{ deleted: number }> {
  const { data } = await getClient().delete(
    `/v1/chat/sessions/${encodeURIComponent(threadId)}/messages`,
    { data: { message_ids: messageIds } },
  )
  return data
}

// ============ Search（跨/单会话全文检索）============
/**
 * POST /v1/chat/messages/search
 * - keyword 必填（min_length=1, max_length=64）
 * - thread_id 限定单会话搜索（不传则跨会话）
 * - 后端 30/min 限流；429 响应带 Retry-After header
 * - 响应 snippet 已注入 <mark>keyword</mark>
 */
export async function searchMessages(
  keyword: string,
  threadId: string,
  opts: {
    page?: number
    pageSize?: number
    signal?: AbortSignal
  } = {},
): Promise<SearchResultPage> {
  const { data } = await getClient().post<SearchResultPage>(
    '/v1/chat/messages/search',
    {
      keyword,
      thread_id: threadId,
      page: opts.page ?? 1,
      page_size: opts.pageSize ?? 50,
    },
    { signal: opts.signal },
  )
  return data
}
