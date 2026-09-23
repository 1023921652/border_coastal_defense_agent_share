// 知识库域 API 客户端：/v1/mineru_rag/* endpoints（workspace 子模块 = 已入库资源 CRUD，
// document 子模块 = 不入库解析预览；兄弟共享端点统一在父模块本文件，按注释分组）
// 复用 getClient()（自动注入 Bearer）；blob 用 responseType: 'blob'

import { getClient } from '@/core/http/client'
import type {
  BatchMoveBody,
  BatchResult,
  CreateCategoryBody,
  CreateFolderBody,
  DeleteResult,
  DocumentRawPreviewResponse,
  ExportResult,
  MarkdownResult,
  MineruCategory,
  MineruDocument,
  MineruFolder,
  MoveDocumentBody,
  MoveFolderBody,
  MoveFolderResult,
  MoveResult,
  PreferenceProfile,
  TaskStatus,
  TokenUsageOut,
  EnterpriseTokenUsageOut,
  Granularity,
  UpdateCategoryBody,
  UpdateFolderBody,
  UploadOptions,
} from './types'

// ==========================================
// Categories
// ==========================================
export async function listCategories(): Promise<MineruCategory[]> {
  const { data } = await getClient().get('/v1/mineru_rag/categories')
  return data
}

export async function createCategory(body: CreateCategoryBody): Promise<MineruCategory> {
  const { data } = await getClient().post('/v1/mineru_rag/categories', body)
  return data
}

export async function getCategory(id: number): Promise<MineruCategory> {
  const { data } = await getClient().get(`/v1/mineru_rag/categories/${id}`)
  return data
}

export async function updateCategory(id: number, body: UpdateCategoryBody): Promise<MineruCategory> {
  const { data } = await getClient().patch(`/v1/mineru_rag/categories/${id}`, body)
  return data
}

export async function deleteCategory(id: number): Promise<DeleteResult> {
  const { data } = await getClient().delete(`/v1/mineru_rag/categories/${id}`)
  return data
}

export async function seedDefaultCategories(): Promise<{ created: Array<{ id: number; code: string; name: string }>; skipped: string[] }> {
  const { data } = await getClient().post('/v1/mineru_rag/categories/seed-defaults')
  return data
}

// ==========================================
// Folders
// ==========================================
export async function listFolders(categoryId: number, parentFolderId?: number | null): Promise<MineruFolder[]> {
  const params: Record<string, unknown> = { category_id: categoryId }
  if (parentFolderId !== undefined && parentFolderId !== null) {
    params.parent_folder_id = parentFolderId
  }
  const { data } = await getClient().get('/v1/mineru_rag/folders', { params })
  return data
}

export async function createFolder(body: CreateFolderBody): Promise<MineruFolder> {
  const { data } = await getClient().post('/v1/mineru_rag/folders', body)
  return data
}

export async function getFolder(id: number): Promise<MineruFolder> {
  const { data } = await getClient().get(`/v1/mineru_rag/folders/${id}`)
  return data
}

export async function updateFolder(id: number, body: UpdateFolderBody): Promise<MineruFolder> {
  const { data } = await getClient().patch(`/v1/mineru_rag/folders/${id}`, body)
  return data
}

export async function deleteFolder(id: number): Promise<DeleteResult> {
  const { data } = await getClient().delete(`/v1/mineru_rag/folders/${id}`)
  return data
}

export async function moveFolder(folderId: number, body: MoveFolderBody): Promise<MoveFolderResult> {
  const { data } = await getClient().patch(
    `/v1/mineru_rag/folders/${folderId}/category`,
    body,
  )
  return data
}

// ==========================================
// Documents
// ==========================================
export async function listDocuments(
  categoryId?: number | null,
  folderId?: number | null,
  uncategorized = false,
): Promise<MineruDocument[]> {
  const params: Record<string, unknown> = {}
  if (uncategorized) {
    // 虚拟「未分类」条目入口：与 category_id 互斥，后端以 uncategorized 优先
    params.uncategorized = true
  } else if (categoryId !== undefined && categoryId !== null) {
    params.category_id = categoryId
  }
  if (folderId !== undefined && folderId !== null) params.folder_id = folderId
  const { data } = await getClient().get('/v1/mineru_rag/documents', { params })
  return data
}

export async function deleteDocuments(documentIds: number[]): Promise<unknown> {
  const { data } = await getClient().delete('/v1/mineru_rag/documents', {
    data: { document_ids: documentIds },
  })
  return data
}

export async function moveDocument(documentId: number, body: MoveDocumentBody): Promise<MoveResult> {
  const { data } = await getClient().patch(
    `/v1/mineru_rag/documents/${documentId}/folder`,
    body,
  )
  return data
}

export async function batchMoveDocuments(body: BatchMoveBody): Promise<BatchResult> {
  const { data } = await getClient().post('/v1/mineru_rag/documents/batch-folder', body)
  return data
}

// ==========================================
// 上传（multipart + 进度 + 可中断）
// ==========================================
export async function uploadDocumentAsync(file: File, opts: UploadOptions = {}): Promise<{ task_id: string }> {
  const form = new FormData()
  form.append('file', file)
  if (opts.categoryId) form.append('category_id', String(opts.categoryId))
  if (opts.folderId) form.append('folder_id', String(opts.folderId))
  if (opts.visibility) form.append('visibility', opts.visibility)

  const { data } = await getClient().post('/v1/mineru_rag/documents/async', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    onUploadProgress: (e) => {
      if (!opts.onUploadProgress) return
      const total = e.total || 0
      const loaded = e.loaded || 0
      opts.onUploadProgress(total > 0 ? Math.round((loaded / total) * 100) : 0)
    },
    signal: opts.signal,
  })
  return data
}

export async function getTaskStatus(taskId: string): Promise<TaskStatus> {
  const { data } = await getClient().get(`/v1/mineru_rag/tasks/${taskId}`)
  return data
}

// 轮询任务直到进入终态（ready / failed）或超时
// 解析大 PDF 可能 30-60s，给 5min 上限；间隔 1s 起步，逐次 +0.5s 至 3s
export async function pollTaskUntilDone(
  taskId: string,
  opts: { timeoutMs?: number; intervalMs?: number; maxIntervalMs?: number } = {},
): Promise<TaskStatus> {
  const timeoutMs = opts.timeoutMs ?? 5 * 60 * 1000
  const startInterval = opts.intervalMs ?? 1000
  const maxInterval = opts.maxIntervalMs ?? 3000
  const deadline = Date.now() + timeoutMs
  let interval = startInterval
  while (Date.now() < deadline) {
    const status = await getTaskStatus(taskId)
    if (status.state === 'ready' || status.state === 'failed') return status
    await new Promise((r) => setTimeout(r, interval))
    interval = Math.min(interval + 500, maxInterval)
  }
  throw new Error('task poll timeout')
}

// ==========================================
// 导出 zip（blob + 文件名解析）
// ==========================================
async function _downloadZip(url: string): Promise<ExportResult> {
  const res = await getClient().get(url, { responseType: 'blob' })
  const blob = res.data as Blob
  const disposition = res.headers['content-disposition'] as string | undefined
  // filename 优先从 header；fallback 用 timestamp
  let filename = 'export.zip'
  const fromHeader = parseDispositionFilename(disposition)
  if (fromHeader) filename = fromHeader
  const docCount = parseInt((res.headers['x-export-document-count'] as string) || '0', 10) || 0
  return { blob, filename, documentCount: docCount }
}

function parseDispositionFilename(disposition: string | undefined): string | null {
  if (!disposition) return null
  const star = /filename\*=([^;]+)/i.exec(disposition)
  if (star) {
    const raw = star[1].trim().replace(/^UTF-8''/i, '')
    try {
      return decodeURIComponent(raw)
    } catch {
      return raw
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition)
  return plain ? plain[1].trim() : null
}

export function exportCategory(categoryId: number): Promise<ExportResult> {
  return _downloadZip(`/v1/mineru_rag/categories/${categoryId}/export`)
}

export function exportFolder(folderId: number): Promise<ExportResult> {
  return _downloadZip(`/v1/mineru_rag/folders/${folderId}/export`)
}

export function downloadDocumentRaw(documentId: number): Promise<ExportResult> {
  return _downloadZip(`/v1/mineru_rag/documents/${documentId}/raw`)
}

// ==========================================
// Markdown 预览
// ==========================================
export async function getDocumentMarkdown(documentId: number): Promise<MarkdownResult> {
  const { data } = await getClient().get(`/v1/mineru_rag/documents/${documentId}/markdown`)
  return data
}

// ==========================================
// 文档解析预览（document 子模块：不入库）
// ==========================================
export async function parseDocumentRaw(
  file: File,
): Promise<DocumentRawPreviewResponse> {
  const form = new FormData()
  form.append('file', file)
  const { data } = await getClient().post<DocumentRawPreviewResponse>(
    '/v1/mineru_rag/parse/raw',
    form,
    {
      headers: { 'Content-Type': 'multipart/form-data' },
      // 大文件解析慢（MinerU 调用 + 图片 base64 编码），5 分钟兜底
      timeout: 5 * 60 * 1000,
    },
  )
  return data
}

// ==========================================
// 模型 token 用量（models tab；端点属 auth 域，但消费方在 knowledge 域，
// 按兄弟共享端点上移父模块规则放此处）
// ==========================================
export async function getTokenUsage(granularity: Granularity): Promise<TokenUsageOut> {
  const { data } = await getClient().get('/v1/auth/me/token-usage', {
    params: { granularity },
  })
  return data
}

// 企业级汇总（管理员「企业」视图；403 = 无 usage:enterprise scope）
export async function getEnterpriseTokenUsage(
  enterpriseId: number,
  granularity: Granularity,
): Promise<EnterpriseTokenUsageOut> {
  const { data } = await getClient().get(
    `/v1/auth/enterprises/${enterpriseId}/token-usage`,
    { params: { granularity } },
  )
  return data
}

// ==========================================
// 用户偏好档案（preferences tab；与后端 app/api/v1/user_preferences.py 对应）
// ==========================================

/** 拉取当前用户偏好画像。网络失败返 null（组件走 error 态重试，不静默兜底）。 */
export async function getPreferenceProfile(): Promise<PreferenceProfile | null> {
  try {
    const { data } = await getClient().get('/v1/user-preferences')
    return data
  } catch {
    return null
  }
}

/** 手动编辑应用（全量覆写；失败抛 ApiError 由组件 catch → notify）。 */
export async function putPreferenceProfile(content: string): Promise<PreferenceProfile> {
  const { data } = await getClient().put('/v1/user-preferences', { content })
  return data
}
